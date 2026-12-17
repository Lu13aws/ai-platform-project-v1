"""Account-specific values the deploy scripts need but the repo must not contain.

Resolved at runtime (STS, infra/vpc_config.json written by setup_vpc.py) or read from .env
(see .env.example).
"""

import json
import os
from functools import lru_cache
from pathlib import Path

import boto3
from dotenv import load_dotenv

load_dotenv()

# infra/*.json hold account-specific IDs written by setup scripts. Resolved from this file, not from
# the current folder: run from scripts/, a relative "infra/..." was not found and a Lambda was
# deployed without its VPC config (2026-12-17), so it could not reach the database.
REPO_ROOT = Path(__file__).resolve().parent.parent
INFRA_DIR = REPO_ROOT / "infra"


def infra_path(name: str) -> Path:
    """Absolute path of infra/<name>, whatever folder the script was started from."""
    return INFRA_DIR / name


@lru_cache(maxsize=1)
def account_id() -> str:
    return boto3.client("sts").get_caller_identity()["Account"]


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


def require_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise SystemExit(f"Set {name} in .env (see .env.example) before running this script.")
    return value


@lru_cache(maxsize=1)
def vpc_config() -> dict:
    path = infra_path("vpc_config.json")
    if not path.exists():
        raise SystemExit("infra/vpc_config.json not found - run scripts/setup_vpc.py first.")
    return json.loads(path.read_text())
