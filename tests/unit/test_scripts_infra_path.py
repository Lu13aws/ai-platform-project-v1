"""Deploy scripts find infra/*.json from any working folder.

Regression: on 2026-12-17 deploy_synthesis_pipeline.py was started from scripts/, the relative path
"infra/vpc_config.json" was not found, and the Lambda was created without its VPC config.
"""

import re
import sys
from pathlib import Path

import dotenv

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
sys.path.insert(0, str(SCRIPTS))

# _aws loads .env into os.environ on import; that would leak the real DATABASE_URL / APP_ENV into
# every later test (test_settings failed that way). Import it with load_dotenv switched off.
_load_dotenv = dotenv.load_dotenv
dotenv.load_dotenv = lambda *args, **kwargs: False
try:
    import _aws  # noqa: E402
finally:
    dotenv.load_dotenv = _load_dotenv


def test_infra_path_does_not_depend_on_the_working_folder(monkeypatch, tmp_path):
    expected = SCRIPTS.parent / "infra" / "vpc_config.json"
    for folder in (tmp_path, SCRIPTS, SCRIPTS.parent):
        monkeypatch.chdir(folder)
        assert _aws.infra_path("vpc_config.json") == expected
        assert _aws.infra_path("vpc_config.json").is_absolute()


def test_vpc_config_is_read_from_the_repo_infra_folder(monkeypatch, tmp_path):
    infra = tmp_path / "infra"
    infra.mkdir()
    (infra / "vpc_config.json").write_text('{"vpc_id": "vpc-test"}')
    monkeypatch.setattr(_aws, "INFRA_DIR", infra)
    monkeypatch.chdir(SCRIPTS)  # the folder that broke it
    _aws.vpc_config.cache_clear()
    try:
        assert _aws.vpc_config() == {"vpc_id": "vpc-test"}
    finally:
        _aws.vpc_config.cache_clear()


def test_no_script_uses_a_relative_infra_path():
    offenders = [p.name for p in SCRIPTS.glob("*.py")
                 if re.search(r"""Path\(\s*["']infra/""", p.read_text(encoding="utf-8"))]
    assert offenders == []
