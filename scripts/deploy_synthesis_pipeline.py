#!/usr/bin/env python3
"""
Deploy the Synthesis Pipeline (Phase 7) as an AWS Lambda function + monthly EventBridge schedule.

Same ECR image and shared role as the radar pipeline (see deploy_radar_pipeline.py); only the handler
differs. The role already reads ai-platform/app-secrets and writes to the documents bucket.
Unlike the other deploy scripts this one does NOT push the local .env keys into Secrets Manager,
so a real ANTHROPIC_API_KEY stored there is never overwritten by a local placeholder.

Usage:
    uv run python scripts/deploy_synthesis_pipeline.py            # function + schedule
    uv run python scripts/deploy_synthesis_pipeline.py --no-schedule
    uv run python scripts/deploy_synthesis_pipeline.py --alarm-only   # only the CloudWatch alarm

What this creates or updates:
  - Lambda function  : ai-platform-synthesis-pipeline (timeout 300 s, 512 MB, private VPC)
  - EventBridge rule : ai-platform-synthesis-monthly (2nd of the month 09:00 UTC)
  - CloudWatch alarm : ai-platform-synthesis-pipeline-errors -> SNS mail when the function itself fails
                       (timeout, out of memory, uncaught error). Errors the handler catches already send
                       their own mail and do not count as Lambda errors, so nothing is reported twice.
Cost: one run a month, at most 2 LLM calls (well under 0.10 USD); Lambda time is in the free tier.
"""

import argparse
import contextlib
import sys

import boto3
from aiplatform.settings import settings
from deploy_radar_pipeline import (
    ACCOUNT_ID,
    ECR_IMAGE,
    REGION,
    build_vpc_config,
    ensure_role,
    load_sns_config,
    load_vpc_config,
)

FUNCTION_NAME = "ai-platform-synthesis-pipeline"
HANDLER_CMD = ["apps.synthesis_pipeline.lambda_handler.handler"]
EVENTBRIDGE_RULE_NAME = "ai-platform-synthesis-monthly"
EVENTBRIDGE_SCHEDULE = "cron(0 9 2 * ? *)"  # 2nd of the month 09:00 UTC, after the last weekly runs
ALARM_NAME = "ai-platform-synthesis-pipeline-errors"


def build_env_vars() -> dict[str, str]:
    return {
        "APP_ENV": "production",
        "LLM_PROVIDER": settings.llm_provider,
        "OPENAI_CHAT_MODEL": settings.openai_chat_model,
        "ANTHROPIC_CHAT_MODEL": settings.anthropic_chat_model,
        "OPENAI_EMBEDDING_MODEL": settings.openai_embedding_model,
        "OPENAI_EMBEDDING_DIMENSIONS": str(settings.openai_embedding_dimensions),
        "S3_BUCKET_NAME": settings.s3_bucket_name,
        "SNS_TOPIC_ARN": load_sns_config(),  # run mail; the shared role may already publish to it
    }


def deploy_lambda(lmb, role_arn: str, vpc: dict | None) -> str:
    config: dict = {
        "Environment": {"Variables": build_env_vars()},
        "Timeout": 300,
        "MemorySize": 512,
        "ImageConfig": {"Command": HANDLER_CMD},
    }
    if vpc:
        config["VpcConfig"] = build_vpc_config(vpc)
    try:
        lmb.get_function(FunctionName=FUNCTION_NAME)
        lmb.update_function_code(FunctionName=FUNCTION_NAME, ImageUri=ECR_IMAGE)
        lmb.get_waiter("function_updated_v2").wait(FunctionName=FUNCTION_NAME)
        lmb.update_function_configuration(FunctionName=FUNCTION_NAME, **config)
        print(f"  [ok] function '{FUNCTION_NAME}' updated")
    except lmb.exceptions.ResourceNotFoundException:
        lmb.create_function(FunctionName=FUNCTION_NAME, PackageType="Image", Code={"ImageUri": ECR_IMAGE},
                            Role=role_arn, **config)
        print(f"  [ok] function '{FUNCTION_NAME}' created")
    lmb.get_waiter("function_active_v2").wait(FunctionName=FUNCTION_NAME)
    return lmb.get_function(FunctionName=FUNCTION_NAME)["Configuration"]["FunctionArn"]


def deploy_schedule(events, lmb, fn_arn: str) -> None:
    rule_arn = events.put_rule(
        Name=EVENTBRIDGE_RULE_NAME, ScheduleExpression=EVENTBRIDGE_SCHEDULE, State="ENABLED",
        Description="Phase 7: monthly signal digest + synthesis draft for the previous month",
    )["RuleArn"]
    events.put_targets(Rule=EVENTBRIDGE_RULE_NAME, Targets=[{"Id": "synthesis-pipeline-target", "Arn": fn_arn}])
    with contextlib.suppress(lmb.exceptions.ResourceConflictException):  # permission exists already
        lmb.add_permission(FunctionName=FUNCTION_NAME, StatementId="eventbridge-synthesis-monthly",
                           Action="lambda:InvokeFunction", Principal="events.amazonaws.com", SourceArn=rule_arn)
    print(f"  [ok] EventBridge rule '{EVENTBRIDGE_RULE_NAME}': {EVENTBRIDGE_SCHEDULE}")


def deploy_alarm(cw, topic_arn: str) -> None:
    """Mail when the function fails outside the handler's own error path. Idempotent."""
    if not topic_arn:
        print("  [skip] no SNS topic - alarm not created")
        return
    cw.put_metric_alarm(
        AlarmName=ALARM_NAME,
        AlarmDescription=(
            "Synthesis Lambda failed without its own failure mail (timeout, out of memory or uncaught "
            "error). Logs: aws logs tail /aws/lambda/ai-platform-synthesis-pipeline --since 2h"
        ),
        Namespace="AWS/Lambda",
        MetricName="Errors",
        Dimensions=[{"Name": "FunctionName", "Value": FUNCTION_NAME}],
        Statistic="Sum",
        Period=300,                   # one run lasts at most 300 s (function timeout)
        EvaluationPeriods=1,
        Threshold=1,
        ComparisonOperator="GreaterThanOrEqualToThreshold",
        TreatMissingData="notBreaching",  # no run (29 days a month) is not an error
        AlarmActions=[topic_arn],
        ActionsEnabled=True,
    )
    print(f"  [ok] CloudWatch alarm '{ALARM_NAME}' -> SNS")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--no-schedule", action="store_true", help="deploy the function without the monthly rule")
    parser.add_argument("--alarm-only", action="store_true", help="only create or update the CloudWatch alarm")
    args = parser.parse_args()

    iam = boto3.client("iam", region_name=REGION)
    lmb = boto3.client("lambda", region_name=REGION)
    events = boto3.client("events", region_name=REGION)
    cw = boto3.client("cloudwatch", region_name=REGION)
    if args.alarm_only:
        deploy_alarm(cw, load_sns_config())
        return
    print(f"account {ACCOUNT_ID[:4]}…, region {REGION}")

    vpc = load_vpc_config()
    try:
        role_arn = ensure_role(iam)
        fn_arn = deploy_lambda(lmb, role_arn, vpc)
    except Exception as exc:
        print(f"  [error] {type(exc).__name__}: {exc}", file=sys.stderr)
        sys.exit(1)
    if not args.no_schedule:
        deploy_schedule(events, lmb, fn_arn)
    deploy_alarm(cw, build_env_vars()["SNS_TOPIC_ARN"])
    print("\nTry it (no LLM):  aws lambda invoke --function-name ai-platform-synthesis-pipeline "
          "--cli-binary-format raw-in-base64-out --payload '{\"action\":\"digest\",\"month\":\"2026-11\"}' out.json")


if __name__ == "__main__":
    main()
