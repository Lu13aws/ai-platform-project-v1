#!/usr/bin/env python3
"""
Let GitHub Actions deploy Lambda code without stored AWS keys (OIDC).

GitHub gets a short-lived token per workflow run (about 1 hour) and exchanges it for
temporary credentials of the role below. No access key is kept in GitHub or anywhere else.

Usage:
    uv run python scripts/setup_github_oidc.py --dry-run   # print what would be created
    uv run python scripts/setup_github_oidc.py             # create or update
    ... --website-repo OWNER/REPO    # also create the role that deploys the portfolio website
    ... --nat-role                   # only the role that replaces the NAT instance
    ... --deactivate-ci-keys         # switch off the old CI access keys (nothing else)

Needs only Python and boto3, so it also runs in AWS CloudShell with an admin login.

Re-running is safe: existing provider and role are updated, not duplicated.

What this creates:
  - IAM OIDC provider : token.actions.githubusercontent.com
  - IAM role          : ai-platform-github-deploy
      trust  : only workflows of Lu13aws/ai-platform-project-v1 running on branch main
      rights : push to the ECR repo ai-platform-rag-demo, update code of and invoke the
               ai-platform-* pipeline functions (not ai-platform-corp-api), read their logs.
               No IAM, no Secrets Manager, no function configuration changes.
               S3 only for the platform UI: write the bucket platform.bridging-data.com and
               invalidate its CloudFront distribution.
  - with --website-repo, IAM role : bridging-data-website-deploy
      trust  : only workflows of that repository running on branch main
      rights : write the website bucket, invalidate its CloudFront distribution

  - with --nat-role, IAM role : ai-platform-nat-maintenance (nothing else is touched)
      trust  : only workflows of Lu13aws/ai-platform-project-v1 running on branch main
      rights : start a t4g.nano from an Amazon image in the public subnet, manage and terminate
               instances named ai-platform-nat-instance only, change the private route table,
               set the alarm of the instance, invoke ai-platform-rag-demo for the test.
               No IAM: it cannot give the instance any AWS rights.

--deactivate-ci-keys sets the access keys of the IAM user github-actions-portfolio to Inactive.
Run it once both UI workflows have deployed with their role. Undo:
    aws iam update-access-key --user-name github-actions-portfolio --access-key-id <ID> --status Active

Used by .github/workflows/deploy-lambda.yml, deploy-platform-ui.yml and check-lambda-env.yml
(role ARN as repository secret AWS_DEPLOY_ROLE_ARN).

Undo:
    aws iam delete-role-policy --role-name ai-platform-github-deploy --policy-name deploy-lambda-code
    aws iam delete-role-policy --role-name ai-platform-github-deploy --policy-name deploy-platform-ui
    aws iam delete-role --role-name ai-platform-github-deploy
    aws iam delete-role-policy --role-name ai-platform-nat-maintenance --policy-name replace-nat-instance
    aws iam delete-role --role-name ai-platform-nat-maintenance
    (the OIDC provider can stay; without a role that trusts it, it grants nothing)
"""

import argparse
import json

import boto3
import setup_nat_instance as nat

REGION = "eu-central-1"
GITHUB_REPO = "Lu13aws/ai-platform-project-v1"
BRANCH = "main"

PROVIDER_HOST = "token.actions.githubusercontent.com"
# AWS validates GitHub's certificate itself today; the API still accepts a thumbprint list.
PROVIDER_THUMBPRINT = "6938fd4d98bab03faadb97b34396831e3780aea1"

ROLE_NAME = "ai-platform-github-deploy"
POLICY_NAME = "deploy-lambda-code"
ECR_REPO = "ai-platform-rag-demo"

UI_POLICY_NAME = "deploy-platform-ui"
UI_DOMAIN = "platform.bridging-data.com"
WEBSITE_ROLE_NAME = "bridging-data-website-deploy"
WEBSITE_POLICY_NAME = "deploy-website"
WEBSITE_DOMAIN = "bridging-data.com"
NAT_ROLE_NAME = "ai-platform-nat-maintenance"
NAT_POLICY_NAME = "replace-nat-instance"
CI_USER = "github-actions-portfolio"  # IAM user whose stored keys the roles replace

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


def trust_policy(account_id: str, repo: str = GITHUB_REPO) -> dict:
    return {
        "Version": "2012-10-17",
        "Statement": [{
            "Effect": "Allow",
            "Principal": {"Federated": f"arn:aws:iam::{account_id}:oidc-provider/{PROVIDER_HOST}"},
            "Action": "sts:AssumeRoleWithWebIdentity",
            "Condition": {
                "StringEquals": {
                    f"{PROVIDER_HOST}:aud": "sts.amazonaws.com",
                    f"{PROVIDER_HOST}:sub": f"repo:{repo}:ref:refs/heads/{BRANCH}",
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


def nat_policy(account_id: str, route_table_id: str, subnet_id: str, sg_id: str) -> dict:
    """What scripts/setup_nat_instance.py --check and --refresh need."""
    ec2 = f"arn:aws:ec2:{REGION}:{account_id}"
    nat_only = {"StringEquals": {"aws:ResourceTag/Name": nat.NAT_NAME}}
    return {
        "Version": "2012-10-17",
        "Statement": [
            {
                # AWS does not scope these read-only calls to single resources.
                "Sid": "Discover",
                "Effect": "Allow",
                "Action": [
                    "ec2:DescribeInstances",
                    "ec2:DescribeNatGateways",
                    "ec2:DescribeRouteTables",
                    "ec2:DescribeSecurityGroups",
                    "ec2:DescribeSubnets",
                    "ec2:DescribeVpcs",
                    "sns:ListTopics",
                ],
                "Resource": "*",
            },
            {
                "Sid": "NewestImage",
                "Effect": "Allow",
                "Action": "ssm:GetParameter",
                "Resource": f"arn:aws:ssm:{REGION}::parameter{nat.AMI_PARAMETER}",
            },
            {
                "Sid": "LaunchOnlyNatInstances",
                "Effect": "Allow",
                "Action": "ec2:RunInstances",
                "Resource": f"{ec2}:instance/*",
                "Condition": {
                    "StringEquals": {"ec2:InstanceType": nat.INSTANCE_TYPE, "aws:RequestTag/Name": nat.NAT_NAME},
                },
            },
            {
                "Sid": "LaunchFromAmazonImage",
                "Effect": "Allow",
                "Action": "ec2:RunInstances",
                "Resource": f"arn:aws:ec2:{REGION}::image/*",
                "Condition": {"StringEquals": {"ec2:Owner": "amazon"}},
            },
            {
                "Sid": "LaunchIntoOurSubnet",
                "Effect": "Allow",
                "Action": "ec2:RunInstances",
                "Resource": [
                    f"{ec2}:subnet/{subnet_id}",
                    f"{ec2}:security-group/{sg_id}",
                    f"{ec2}:network-interface/*",
                    f"{ec2}:volume/*",
                ],
            },
            {
                "Sid": "TagAtLaunch",
                "Effect": "Allow",
                "Action": "ec2:CreateTags",
                "Resource": [f"{ec2}:instance/*", f"{ec2}:volume/*"],
                "Condition": {"StringEquals": {"ec2:CreateAction": "RunInstances"}},
            },
            {
                "Sid": "ManageNatInstances",
                "Effect": "Allow",
                "Action": [
                    "ec2:GetConsoleOutput",
                    "ec2:ModifyInstanceAttribute",
                    "ec2:RebootInstances",
                    "ec2:TerminateInstances",
                ],
                "Resource": f"{ec2}:instance/*",
                "Condition": nat_only,
            },
            {
                "Sid": "MoveTheRoute",
                "Effect": "Allow",
                "Action": "ec2:ReplaceRoute",
                "Resource": f"{ec2}:route-table/{route_table_id}",
            },
            {
                "Sid": "WatchTheNewInstance",
                "Effect": "Allow",
                "Action": "cloudwatch:PutMetricAlarm",
                "Resource": f"arn:aws:cloudwatch:{REGION}:{account_id}:alarm:{nat.ALARM_NAME}",
            },
            {
                "Sid": "TestThroughTheFunction",
                "Effect": "Allow",
                "Action": "lambda:InvokeFunction",
                "Resource": f"arn:aws:lambda:{REGION}:{account_id}:function:{nat.TEST_FUNCTION}",
            },
        ],
    }


def nat_role(account_id: str) -> tuple[str, dict, str, dict[str, dict]]:
    state = nat.discover(boto3.client("ec2", region_name=REGION))
    if not nat.uses_instance(state):
        raise SystemExit("ERROR: traffic does not use a NAT instance. Nothing changed.")
    policy = nat_policy(
        account_id,
        state["route_table"]["RouteTableId"],
        state["subnet_id"],
        nat.instance_group(state["instance"]),
    )
    return (
        NAT_ROLE_NAME,
        trust_policy(account_id),
        f"Replaces the NAT instance from {GITHUB_REPO}@{BRANCH} (OIDC, no stored keys)",
        {NAT_POLICY_NAME: policy},
    )


def static_site_policy(account_id: str, bucket: str, distribution_id: str) -> dict:
    """What `aws s3 sync --delete` plus a CloudFront invalidation need, for one site."""
    return {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Sid": "ListBucket",
                "Effect": "Allow",
                "Action": "s3:ListBucket",
                "Resource": f"arn:aws:s3:::{bucket}",
            },
            {
                "Sid": "WriteObjects",
                "Effect": "Allow",
                "Action": ["s3:PutObject", "s3:DeleteObject"],
                "Resource": f"arn:aws:s3:::{bucket}/*",
            },
            {
                "Sid": "InvalidateCache",
                "Effect": "Allow",
                "Action": "cloudfront:CreateInvalidation",
                "Resource": f"arn:aws:cloudfront::{account_id}:distribution/{distribution_id}",
            },
        ],
    }


def find_site(cloudfront, domain: str) -> tuple[str, str]:
    """(bucket, distribution id) of the CloudFront distribution serving `domain` from S3."""
    for page in cloudfront.get_paginator("list_distributions").paginate():
        for dist in page["DistributionList"].get("Items", []):
            if domain not in dist["Aliases"].get("Items", []):
                continue
            buckets = [
                o["DomainName"].split(".s3.")[0]
                for o in dist["Origins"]["Items"]
                if ".s3." in o["DomainName"] and o["DomainName"].endswith(".amazonaws.com")
            ]
            if len(buckets) != 1:
                raise SystemExit(f"ERROR: expected one S3 origin for {domain}, found {len(buckets)}")
            return buckets[0], dist["Id"]
    raise SystemExit(f"ERROR: no CloudFront distribution with the alias {domain}")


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


def ensure_role(iam, role_name: str, trust: dict, description: str, policies: dict[str, dict]) -> str:
    try:
        role = iam.get_role(RoleName=role_name)["Role"]
        iam.update_assume_role_policy(RoleName=role_name, PolicyDocument=json.dumps(trust))
        print(f"  [ok] role '{role_name}' exists, trust policy updated")
    except iam.exceptions.NoSuchEntityException:
        role = iam.create_role(
            RoleName=role_name,
            AssumeRolePolicyDocument=json.dumps(trust),
            Description=description,
            MaxSessionDuration=3600,
        )["Role"]
        print(f"  [ok] role '{role_name}' created")
    for name, document in policies.items():
        iam.put_role_policy(RoleName=role_name, PolicyName=name, PolicyDocument=json.dumps(document))
        print(f"  [ok] inline policy '{name}' set")
    return role["Arn"]


def deactivate_ci_keys(iam) -> None:
    keys = iam.list_access_keys(UserName=CI_USER)["AccessKeyMetadata"]
    if not keys:
        print(f"  [ok] '{CI_USER}' has no access keys")
    for key in keys:
        key_id = key["AccessKeyId"]
        used = iam.get_access_key_last_used(AccessKeyId=key_id)["AccessKeyLastUsed"]
        print(f"  key ...{key_id[-4:]}: last used {used.get('LastUsedDate', 'never')} ({used.get('ServiceName')})")
        if key["Status"] == "Active":
            iam.update_access_key(UserName=CI_USER, AccessKeyId=key_id, Status="Inactive")
        print(f"  [ok] key ...{key_id[-4:]} is inactive")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dry-run", action="store_true", help="print the policies, change nothing")
    parser.add_argument("--website-repo", metavar="OWNER/REPO", help="also set up the website deploy role")
    parser.add_argument("--nat-role", action="store_true", help=f"only set up {NAT_ROLE_NAME}")
    parser.add_argument("--deactivate-ci-keys", action="store_true", help=f"only deactivate the keys of {CI_USER}")
    args = parser.parse_args()

    iam = boto3.client("iam", region_name=REGION)
    if args.deactivate_ci_keys:
        if args.dry_run or args.website_repo or args.nat_role:
            parser.error("--deactivate-ci-keys cannot be combined with other options")
        deactivate_ci_keys(iam)
        return

    if args.nat_role and args.website_repo:
        parser.error("--nat-role cannot be combined with --website-repo")

    account_id = boto3.client("sts").get_caller_identity()["Account"]
    roles = [nat_role(account_id)] if args.nat_role else deploy_roles(account_id, args.website_repo)

    if args.dry_run:
        for name, trust, _, policies in roles:
            print(f"\nRole {name}, trust policy:\n" + json.dumps(trust, indent=2))
            for policy_name, document in policies.items():
                print(f"\nPolicy {policy_name}:\n" + json.dumps(document, indent=2))
        print("\n[dry run] nothing changed")
        return

    print("\n=== Step 1: OIDC provider ===")
    ensure_provider(iam, account_id)
    print("\n=== Step 2: Roles ===")
    arns = [ensure_role(iam, *role) for role in roles]

    print("\n=== Done ===")
    for arn in arns:
        print(f"  Role ARN : {arn}")
    if args.nat_role:
        print("\n.github/workflows/nat-instance.yml finds this role by its name, nothing to store in GitHub.")
        return
    print(f"""
{GITHUB_REPO} reads its role ARN from the repository secret AWS_DEPLOY_ROLE_ARN
(GitHub > Settings > Secrets and variables > Actions).
""")


def deploy_roles(account_id: str, website_repo: str | None) -> list[tuple[str, dict, str, dict[str, dict]]]:
    cloudfront = boto3.client("cloudfront")
    roles = [(
        ROLE_NAME,
        trust_policy(account_id),
        f"GitHub Actions deploy from {GITHUB_REPO}@{BRANCH} (OIDC, no stored keys)",
        {
            POLICY_NAME: permissions_policy(account_id),
            UI_POLICY_NAME: static_site_policy(account_id, *find_site(cloudfront, UI_DOMAIN)),
        },
    )]
    if website_repo:
        roles.append((
            WEBSITE_ROLE_NAME,
            trust_policy(account_id, website_repo),
            f"GitHub Actions deploy of {WEBSITE_DOMAIN} (OIDC, no stored keys)",
            {WEBSITE_POLICY_NAME: static_site_policy(account_id, *find_site(cloudfront, WEBSITE_DOMAIN))},
        ))
    return roles


if __name__ == "__main__":
    main()
