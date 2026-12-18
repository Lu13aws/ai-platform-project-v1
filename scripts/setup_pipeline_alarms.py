"""
CloudWatch alarms for the scheduled pipelines: one mail per failed run.

The pipeline handlers catch their own exceptions, print "[pipeline] FAILED: ..." (cleanup:
"[cleanup] FAILED: ...") and return status 500. Lambda's Errors metric does not count those, and the
run summary mail is the last pipeline phase, so a run that fails earlier sends nothing. Per pipeline:

  1. a log metric filter turns the FAILED line into the metric AIPlatform/Pipelines <function>-failed
  2. one alarm on FILL(Errors, 0) + FILL(<function>-failed, 0) >= 1 within 5 minutes
     (Errors covers what the handler cannot catch: timeout, out of memory, import errors)

Alarm action: the shared SNS topic from infra/sns_config.json, the same mail as the run summaries.
No code change to the pipelines and no redeploy. The synthesis pipeline is not included: it sends its
own failure mail and has the alarm from deploy_synthesis_pipeline.py.

Cost: 6 alarms; with the synthesis alarm 7, inside CloudWatch's 10 free alarms. Metric filters are free.

Usage (from the repository root):
    uv run python scripts/setup_pipeline_alarms.py --dry-run     # print what would be created
    uv run python scripts/setup_pipeline_alarms.py               # create or update (idempotent)
    uv run python scripts/setup_pipeline_alarms.py --only ai-platform-radar-pipeline
"""

import argparse
import json
import sys

import boto3
from _aws import infra_path

REGION = "eu-central-1"
NAMESPACE = "AIPlatform/Pipelines"
# Matches "[pipeline] FAILED: ..." and "[cleanup] FAILED: ..." only; checked with test-metric-filter
# against phase logs ("[report_indexer] failed: ...", "[notify] sent: ...") that must not match.
FILTER_PATTERN = '"] FAILED: "'
PERIOD = 300  # Errors is reported when the run ends; one run is one data point

PIPELINES = [
    "ai-platform-radar-pipeline",
    "ai-platform-token-price-pipeline",
    "ai-platform-competitor-pipeline",
    "ai-platform-content-creator",
    "ai-platform-cleanup",
    "ai-platform-regulatory-pipeline",
]


def log_group(function_name: str) -> str:
    return f"/aws/lambda/{function_name}"


def failure_metric(function_name: str) -> str:
    return f"{function_name}-failed"


def alarm_name(function_name: str) -> str:
    return f"{function_name}-failed"


def metric_filter_spec(function_name: str) -> dict:
    """Arguments for logs.put_metric_filter."""
    return {
        "logGroupName": log_group(function_name),
        "filterName": failure_metric(function_name),
        "filterPattern": FILTER_PATTERN,
        "metricTransformations": [{
            "metricName": failure_metric(function_name),
            "metricNamespace": NAMESPACE,
            "metricValue": "1",
        }],
    }


def alarm_spec(function_name: str, topic_arn: str) -> dict:
    """Arguments for cloudwatch.put_metric_alarm."""
    return {
        "AlarmName": alarm_name(function_name),
        "AlarmDescription": (
            f"{function_name} failed: a FAILED line in its log (error caught by the handler, the run "
            "summary mail may be missing) or a Lambda error (timeout, out of memory, import error). "
            f"Logs: aws logs tail {log_group(function_name)} --since 2h"
        ),
        "Metrics": [
            {
                "Id": "failed",
                "Expression": "FILL(errors, 0) + FILL(handled, 0)",
                "Label": "failed runs",
                "ReturnData": True,
            },
            {
                "Id": "errors",
                "MetricStat": {
                    "Metric": {
                        "Namespace": "AWS/Lambda",
                        "MetricName": "Errors",
                        "Dimensions": [{"Name": "FunctionName", "Value": function_name}],
                    },
                    "Period": PERIOD,
                    "Stat": "Sum",
                },
                "ReturnData": False,
            },
            {
                "Id": "handled",
                "MetricStat": {
                    "Metric": {"Namespace": NAMESPACE, "MetricName": failure_metric(function_name)},
                    "Period": PERIOD,
                    "Stat": "Sum",
                },
                "ReturnData": False,
            },
        ],
        "EvaluationPeriods": 1,
        "Threshold": 1,
        "ComparisonOperator": "GreaterThanOrEqualToThreshold",
        "TreatMissingData": "notBreaching",  # no run (most of the week) is not an error
        "AlarmActions": [topic_arn],
        "ActionsEnabled": True,
    }


def load_topic_arn() -> str:
    path = infra_path("sns_config.json")
    if not path.exists():
        return ""
    return json.loads(path.read_text()).get("topic_arn", "")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--dry-run", action="store_true", help="print the alarms, change nothing")
    parser.add_argument("--only", choices=PIPELINES, help="one pipeline instead of all")
    args = parser.parse_args()

    topic_arn = load_topic_arn()
    if not topic_arn:
        print("  [error] infra/sns_config.json has no topic_arn - no alarm without a mail target")
        return 1
    functions = [args.only] if args.only else PIPELINES

    if args.dry_run:
        for fn in functions:
            print(f"  [dry-run] filter {failure_metric(fn)} on {log_group(fn)}, alarm {alarm_name(fn)}")
        return 0

    logs = boto3.client("logs", region_name=REGION)
    cw = boto3.client("cloudwatch", region_name=REGION)
    missing = []
    for fn in functions:
        found = logs.describe_log_groups(logGroupNamePrefix=log_group(fn))["logGroups"]
        if not any(g["logGroupName"] == log_group(fn) for g in found):
            print(f"  [skip] {fn}: no log group yet (function never ran)")
            missing.append(fn)
            continue
        logs.put_metric_filter(**metric_filter_spec(fn))
        cw.put_metric_alarm(**alarm_spec(fn, topic_arn))
        print(f"  [ok] {alarm_name(fn)}")
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
