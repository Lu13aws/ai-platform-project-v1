"""Cleartext secrets in Lambda environments (scripts/lambda_env_secrets.py): detection and removal."""

import io
import json
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

import lambda_env_secrets as les  # noqa: E402

DB_URL = "postgresql+asyncpg://user:pw@db.internal:5432/app"


def _lambda_client(status: str) -> MagicMock:
    lmb = MagicMock()
    lmb.invoke.return_value = {"Payload": io.BytesIO(json.dumps({"status": status}).encode())}
    return lmb


def _env_calls(lmb: MagicMock) -> list[dict]:
    return [c.kwargs["Environment"]["Variables"] for c in lmb.update_function_configuration.call_args_list]


def test_finds_secrets_by_name_and_by_value():
    env = {"DATABASE_URL": DB_URL, "OPENAI_API_KEY": "x", "OTHER": "sk-" + "a" * 20, "DSN": DB_URL}
    assert les.cleartext_secrets(env) == ["DATABASE_URL", "DSN", "OPENAI_API_KEY", "OTHER"]


def test_ignores_the_configuration_the_deploy_scripts_write():
    env = {
        "LINKEDIN_SECRET_NAME": "linkedin/credentials",
        "APP_SECRETS_NAME": "ai-platform/app-secrets",
        "LLM_MAX_TOKENS": "2048",
        "SNS_TOPIC_ARN": "arn:aws:sns:eu-central-1:123456789012:topic",
        "OPENAI_API_KEY": "",
    }
    assert les.cleartext_secrets(env) == []


def test_fix_removes_only_the_secrets():
    lmb = _lambda_client("ok")
    assert les.fix(lmb, "f", {"DATABASE_URL": DB_URL, "APP_ENV": "production"}, ["DATABASE_URL"], {"DATABASE_URL": "s"})
    assert _env_calls(lmb) == [{"APP_ENV": "production"}]


def test_fix_restores_the_environment_when_the_smoke_test_fails():
    env = {"DATABASE_URL": DB_URL, "APP_ENV": "production"}
    lmb = _lambda_client("error")
    assert not les.fix(lmb, "f", env, ["DATABASE_URL"], {"DATABASE_URL": "s"})
    assert _env_calls(lmb) == [{"APP_ENV": "production"}, env]


def test_fix_leaves_a_secret_that_secrets_manager_does_not_hold():
    lmb = _lambda_client("ok")
    assert not les.fix(lmb, "f", {"DATABASE_URL": DB_URL}, ["DATABASE_URL"], {})
    lmb.update_function_configuration.assert_not_called()


@pytest.mark.parametrize("fix", [False, True])
def test_never_prints_values(monkeypatch, capsys, fix):
    lmb = _lambda_client("ok")
    lmb.get_function_configuration.return_value = {"Environment": {"Variables": {"DATABASE_URL": DB_URL}}}
    lmb.invoke.side_effect = lambda **_: {"Payload": io.BytesIO(b'{"status": "ok"}')}
    sm = MagicMock()
    sm.get_secret_value.return_value = {"SecretString": json.dumps({"DATABASE_URL": DB_URL})}
    monkeypatch.setattr(les.boto3, "client", lambda name, **_: {"lambda": lmb, "secretsmanager": sm}[name])
    monkeypatch.setattr(sys, "argv", ["x", "--fix"] if fix else ["x"])
    with pytest.raises(SystemExit) as exc:
        les.main()
    assert exc.value.code == (0 if fix else 1)
    out = capsys.readouterr().out
    assert "DATABASE_URL" in out
    assert "pw@" not in out
