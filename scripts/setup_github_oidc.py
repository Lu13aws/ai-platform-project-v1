#!/usr/bin/env python3
"""
Let GitHub Actions deploy Lambda code without stored AWS keys (OIDC).

GitHub gets a short-lived token per workflow run (about 1 hour) and exchanges it for
temporary credentials of the role below. No access key is kept in GitHub or anywhere else.

Usage:
    uv run python scripts/setup_github_oidc.py --dry-run   # print what would be created
    uv run python scripts/setup_github_oidc.py             # create or update

Re-running is safe: existing provider and role are updated, not duplicated.

What this creates:
  - IAM OIDC provider : token.actions.githubusercontent.com
  - IAM role          : ai-platform-github-deploy
      trust  : only workflows of Lu13aws/ai-platform-project-v1 running on branch main
      rights : push to the ECR repo ai-platform-rag-demo, update code of and invoke the
               ai-platform-* pipeline functions (not ai-platform-corp-api), read their logs.
               No IAM, no Secrets Manager, no S3, no function configuration changes.

Used by .github/workflows/deploy-lambda.yml (role ARN as repository variable AWS_DEPLOY_ROLE_ARN).

Undo:
    aws iam delete-role-policy --role-name ai-platform-github-deploy --policy-name deploy-lambda-code
    aws iam delete-role --role-name ai-platform-github-deploy
    (the OIDC provider can stay; without a role that trusts it, it grants nothing)
"""

import argparse
import json

import boto3

REGION = "eu-central-1"
GITHUB_REPO = "Lu13aws/ai-platform-project-v1"
BRANCH = "main"

PROVIDER_HOST = "token.actions.githubusercontent.com"
# AWS validates GitHub's certificate itself today; the API still accepts a thumbprint list.
PROVIDER_THUMBPRINT = "6938fd4d98bab03faadb97b34396831e3780aea1"

ROLE_NAME = "ai-platform-github-deploy"
POLICY_NAME = "deploy-lambda-code"
ECR_REPO = "ai-platform-rag-demo"

# Functions the workflow may update. ai-platform-corp-api is left out on purpose: it serves
# the separate corporate stack and is deployed by hand only.
DEPLOYABLE_FUNCTIONS = [
    "ai-platform-rag-demo",
    "ai-platform-radar-pipeline",
    "ai-platform-competitor-pipeline",
    "ai-platform-regulatory-pipeline",
    "ai-platform-token-price-pipeline",
    "ai-platform-content-creator",
    "ai-platform-synthesis-pipeline",
    "ai-platform-cleanup",
]


def trust_policy(account_id: str) -> dict:
    return {
        "Version": "2012-10-17",
        "Statement": [{
            "Effect": "Allow",
            "Principal": {"Federated": f"arn:aws:iam::{account_id}:oidc-provider/{PROVIDER_HOST}"},
            "Action": "sts:AssumeRoleWithWebIdentity",
            "Condition": {
                "StringEquals": {
                    f"{PROVIDER_HOST}:aud": "sts.amazonaws.com",
                    f"{PROVIDER_HOST}:sub": f"repo:{GITHUB_REPO}:ref:refs/heads/{BRANCH}",
                },
            },
        }],
    }


def permissions_policy(account_id: str) -> dict:
    fn_arns = [f"arn:aws:lambda:{REGION}:{account_id}:function:{name}" for name in DEPLOYABLE_FUNCTIONS]
    log_arns = [
        f"arn:aws:logs:{REGION}:{account_id}:log-group:/aws/lambda/{name}:*" for name in DEPLOYABLE_FUNCTIONS
    ]
    return {
        "Version": "2012-10-17",
        "Statement": [
            {"Sid": "EcrLogin", "Effect": "Allow", "Action": "ecr:GetAuthorizationToken", "Resource": "*"},
            {
                "Sid": "EcrPush",
                "Effect": "Allow",
                "Action": [
                    "ecr:BatchCheckLayerAvailability",
                    "ecr:BatchGetImage",
                    "ecr:CompleteLayerUpload",
                    "ecr:DescribeImages",
                    "ecr:GetDownloadUrlForLayer",
                    "ecr:InitiateLayerUpload",
                    "ecr:PutImage",
                    "ecr:UploadLayerPart",
                ],
                "Resource": f"arn:aws:ecr:{REGION}:{account_id}:repository/{ECR_REPO}",
            },
            {
                "Sid": "LambdaCode",
                "Effect": "Allow",
                "Action": [
                    "lambda:GetFunction",
                    "lambda:GetFunctionConfiguration",
                    "lambda:UpdateFunctionCode",
                    "lambda:InvokeFunction",
                ],
                "Resource": fn_arns,
            },
            {
                "Sid": "ReadLogs",
                "Effect": "Allow",
                "Action": ["logs:FilterLogEvents", "logs:GetLogEvents", "logs:DescribeLogStreams"],
                "Resource": log_arns,
            },
        ],
    }


def ensure_provider(iam, account_id: str) -> str:
    arn = f"arn:aws:iam::{account_id}:oidc-provider/{PROVIDER_HOST}"
    try:
        iam.get_open_id_connect_provider(OpenIDConnectProviderArn=arn)
        print(f"  [ok] OIDC provider exists: {arn}")
    except iam.exceptions.NoSuchEntityException:
        iam.create_open_id_connect_provider(
            Url=f"https://{PROVIDER_HOST}",
            ClientIDList=["sts.amazonaws.com"],
            ThumbprintList=[PROVIDER_THUMBPRINT],
        )
        print(f"  [ok] OIDC provider created: {arn}")
    return arn


def ensure_role(iam, account_id: str) -> str:
    trust = json.dumps(trust_policy(account_id))
    try:
        role = iam.get_role(RoleName=ROLE_NAME)["Role"]
        iam.update_assume_role_policy(RoleName=ROLE_NAME, PolicyDocument=trust)
        print(f"  [ok] role '{ROLE_NAME}' exists, trust policy updated")
    except iam.exceptions.NoSuchEntityException:
        role = iam.create_role(
            RoleName=ROLE_NAME,
            AssumeRolePolicyDocument=trust,
            Description=f"GitHub Actions deploy of Lambda code from {GITHUB_REPO}@{BRANCH} (OIDC, no stored keys)",
            MaxSessionDuration=3600,
        )["Role"]
        print(f"  [ok] role '{ROLE_NAME}' created")
    iam.put_role_policy(
        RoleName=ROLE_NAME,
        PolicyName=POLICY_NAME,
        PolicyDocument=json.dumps(permissions_policy(account_id)),
    )
    print(f"  [ok] inline policy '{POLICY_NAME}' set")
    return role["Arn"]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dry-run", action="store_true", help="print the policies, change nothing")
    args = parser.parse_args()

    account_id = boto3.client("sts").get_caller_identity()["Account"]

    if args.dry_run:
        print("Trust policy:\n" + json.dumps(trust_policy(account_id), indent=2))
        print("\nPermissions policy:\n" + json.dumps(permissions_policy(account_id), indent=2))
        print("\n[dry run] nothing changed")
        return

    iam = boto3.client("iam", region_name=REGION)
    print("\n=== Step 1: OIDC provider ===")
    ensure_provider(iam, account_id)
    print("\n=== Step 2: Deploy role ===")
    role_arn = ensure_role(iam, account_id)

    print(f"""
=== Done ===
  Role ARN : {role_arn}

Next: store the ARN as a repository *variable* (not a secret, it is not confidential):
  GitHub > {GITHUB_REPO} > Settings > Secrets and variables > Actions > Variables
  Name: AWS_DEPLOY_ROLE_ARN   Value: {role_arn}
""")


if __name__ == "__main__":
    main()
