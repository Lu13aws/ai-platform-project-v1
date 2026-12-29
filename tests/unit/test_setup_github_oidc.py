"""OIDC deploy role for GitHub Actions (scripts/setup_github_oidc.py): who may assume it, what it may do."""

import sys
from pathlib import Path
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

import setup_github_oidc as oidc  # noqa: E402

ACCOUNT = "123456789012"


def test_trust_is_limited_to_main_of_this_repository():
    stmt = oidc.trust_policy(ACCOUNT)["Statement"][0]
    assert stmt["Action"] == "sts:AssumeRoleWithWebIdentity"
    cond = stmt["Condition"]["StringEquals"]
    assert cond["token.actions.githubusercontent.com:aud"] == "sts.amazonaws.com"
    assert cond["token.actions.githubusercontent.com:sub"] == "repo:Lu13aws/ai-platform-project-v1:ref:refs/heads/main"
    assert "StringLike" not in stmt["Condition"]  # no wildcards on the subject


def test_permissions_cover_only_ecr_push_and_pipeline_code():
    stmts = oidc.permissions_policy(ACCOUNT)["Statement"]
    actions = {a for s in stmts for a in ([s["Action"]] if isinstance(s["Action"], str) else s["Action"])}
    assert not any(a.startswith(("iam:", "secretsmanager:", "s3:", "kms:")) for a in actions)
    assert "lambda:UpdateFunctionConfiguration" not in actions
    resources = [r for s in stmts for r in ([s["Resource"]] if isinstance(s["Resource"], str) else s["Resource"])]
    assert not any("ai-platform-corp-api" in r for r in resources)
    # the only wildcard resource is the ECR login, which AWS does not scope
    assert [s["Action"] for s in stmts if s["Resource"] == "*"] == ["ecr:GetAuthorizationToken"]


def test_workflow_offers_only_deployable_functions():
    wf = (Path(__file__).resolve().parents[2] / ".github/workflows/deploy-lambda.yml").read_text()
    for name in oidc.DEPLOYABLE_FUNCTIONS:
        assert f"- {name}" in wf
    assert "ai-platform-corp-api" not in wf


def test_static_site_policy_covers_one_bucket_and_one_distribution():
    stmts = oidc.static_site_policy(ACCOUNT, "site-bucket", "DIST")["Statement"]
    assert {s["Sid"]: s["Resource"] for s in stmts} == {
        "ListBucket": "arn:aws:s3:::site-bucket",
        "WriteObjects": "arn:aws:s3:::site-bucket/*",
        "InvalidateCache": f"arn:aws:cloudfront::{ACCOUNT}:distribution/DIST",
    }


def test_website_role_trusts_only_main_of_the_given_repository():
    cond = oidc.trust_policy(ACCOUNT, "owner/site")["Statement"][0]["Condition"]
    assert cond["StringEquals"]["token.actions.githubusercontent.com:sub"] == "repo:owner/site:ref:refs/heads/main"


def test_find_site_matches_the_exact_alias():
    def dist(id_, alias, bucket):
        origin = {"DomainName": f"{bucket}.s3.eu-central-1.amazonaws.com"}
        return {"Id": id_, "Aliases": {"Items": [alias]}, "Origins": {"Items": [origin]}}

    cf = MagicMock()
    cf.get_paginator.return_value.paginate.return_value = [
        {"DistributionList": {"Items": [dist("P", "platform.bridging-data.com", "platform.bridging-data.com")]}},
        {"DistributionList": {"Items": [dist("W", "bridging-data.com", "web")]}},
    ]
    assert oidc.find_site(cf, "bridging-data.com") == ("web", "W")
    assert oidc.find_site(cf, "platform.bridging-data.com") == ("platform.bridging-data.com", "P")


def test_deactivate_ci_keys_never_deletes():
    iam = MagicMock()
    iam.list_access_keys.return_value = {"AccessKeyMetadata": [{"AccessKeyId": "AKIAEXAMPLE1", "Status": "Active"}]}
    iam.get_access_key_last_used.return_value = {"AccessKeyLastUsed": {"ServiceName": "s3"}}
    oidc.deactivate_ci_keys(iam)
    iam.update_access_key.assert_called_once_with(
        UserName=oidc.CI_USER, AccessKeyId="AKIAEXAMPLE1", Status="Inactive"
    )
    iam.delete_access_key.assert_not_called()


def test_no_workflow_uses_stored_aws_keys():
    for wf in (Path(__file__).resolve().parents[2] / ".github/workflows").glob("*.yml"):
        assert "AWS_ACCESS_KEY_ID" not in wf.read_text(), wf.name


def test_nat_role_can_only_touch_the_nat_instance():
    stmts = oidc.nat_policy(ACCOUNT, "rtb-1", "subnet-1", "sg-1")["Statement"]
    by_sid = {s["Sid"]: s for s in stmts}
    actions = {a for s in stmts for a in ([s["Action"]] if isinstance(s["Action"], str) else s["Action"])}
    assert not any(a.startswith(("iam:", "secretsmanager:", "s3:", "rds:")) or a.endswith("*") for a in actions)
    # a wildcard resource only for read-only calls
    open_actions = [a for s in stmts if s["Resource"] == "*" for a in s["Action"]]
    assert all(a.startswith("ec2:Describe") or a == "sns:ListTopics" for a in open_actions)
    assert by_sid["ManageNatInstances"]["Condition"]["StringEquals"] == {
        "aws:ResourceTag/Name": "ai-platform-nat-instance"
    }
    assert by_sid["LaunchOnlyNatInstances"]["Condition"]["StringEquals"]["ec2:InstanceType"] == "t4g.nano"
    assert by_sid["MoveTheRoute"]["Resource"].endswith(":route-table/rtb-1")
