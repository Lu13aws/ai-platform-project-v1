"""OIDC deploy role for GitHub Actions (scripts/setup_github_oidc.py): who may assume it, what it may do."""

import sys
from pathlib import Path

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
