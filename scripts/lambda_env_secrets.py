#!/usr/bin/env python3
"""
Find secrets stored in cleartext in Lambda environments, and remove them.

The functions read DATABASE_URL and the LLM keys from the Secrets Manager secret
ai-platform/app-secrets at cold start (aiplatform/secrets.py). A copy left in the function
environment is readable by anyone with lambda:GetFunctionConfiguration, and it wins over the
secret, so a rotated key would not take effect.

Usage:
    uv run python scripts/lambda_env_secrets.py         # check only, exit code 1 if any found
    uv run python scripts/lambda_env_secrets.py --fix   # remove them, needs an admin login

--fix removes a variable only if the secret holds a value for it, then runs the smoke test and
puts the old environment back if that fails. Prints variable names, never values. Needs only
Python and boto3, so it also runs in AWS CloudShell. ai-platform-corp-api is not covered.
"""

import argparse
import json
import re
import sys
from pathlib import Path

import boto3

sys.path.insert(0, str(Path(__file__).resolve().parent))

from setup_github_oidc import DEPLOYABLE_FUNCTIONS, REGION  # noqa: E402

APP_SECRET_NAME = "ai-platform/app-secrets"

_SECRET_NAME = re.compile(r"(KEY|SECRET|TOKEN|PASSWORD|PASSWD|CREDENTIALS?|DATABASE_URL)$", re.IGNORECASE)
# user:password@ in a URL, OpenAI/Anthropic keys, AWS access key IDs
_SECRET_VALUE = re.compile(r"://[^/\s:@]*:[^/\s@]+@|\bsk-[A-Za-z0-9_-]{16,}|\b(AKIA|ASIA)[A-Z0-9]{16}\b")


def cleartext_secrets(env: dict[str, str]) -> list[str]:
    """Names of variables that look like a secret, by name or by value. Empty values do not count."""
    return sorted(k for k, v in env.items() if v and (_SECRET_NAME.search(k) or _SECRET_VALUE.search(v)))


def smoke_ok(lmb, function: str) -> bool:
    resp = lmb.invoke(FunctionName=function, Payload=json.dumps({"action": "smoke_test"}).encode())
    result = json.loads(resp["Payload"].read())
    return "FunctionError" not in resp and result.get("status") == "ok"


def set_env(lmb, function: str, env: dict[str, str]) -> None:
    lmb.update_function_configuration(FunctionName=function, Environment={"Variables": env})
    lmb.get_waiter("function_updated_v2").wait(FunctionName=function)


def fix(lmb, function: str, env: dict[str, str], found: list[str], stored: dict[str, str]) -> bool:
    missing = [name for name in found if not stored.get(name)]
    if missing:
        print(f"  [skip] {function}: not in {APP_SECRET_NAME}: {', '.join(missing)}")
        return False
    set_env(lmb, function, {k: v for k, v in env.items() if k not in found})
    try:
        healthy = smoke_ok(lmb, function)
    except Exception as exc:
        print(f"  [warn] {function}: smoke test raised {type(exc).__name__}")
        healthy = False
    if not healthy:
        set_env(lmb, function, env)
        print(f"  [error] {function}: smoke test failed, old environment restored")
        return False
    print(f"  [ok] {function}: removed {', '.join(found)}, smoke test ok")
    return True


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--fix", action="store_true", help="remove the variables found")
    args = parser.parse_args()

    lmb = boto3.client("lambda", region_name=REGION)
    stored: dict[str, str] | None = None
    clean = True
    for function in DEPLOYABLE_FUNCTIONS:
        config = lmb.get_function_configuration(FunctionName=function)
        env = config.get("Environment", {}).get("Variables", {})
        found = cleartext_secrets(env)
        if not found:
            print(f"  [ok] {function}: no secrets in the environment")
        elif not args.fix:
            print(f"  [found] {function}: {', '.join(found)}")
            clean = False
        else:
            if stored is None:
                sm = boto3.client("secretsmanager", region_name=REGION)
                stored = json.loads(sm.get_secret_value(SecretId=APP_SECRET_NAME)["SecretString"])
            clean = fix(lmb, function, env, found, stored) and clean
    sys.exit(0 if clean else 1)


if __name__ == "__main__":
    main()
