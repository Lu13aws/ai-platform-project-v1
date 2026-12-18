"""Alarm and metric-filter parameters for the scheduled pipelines (scripts/setup_pipeline_alarms.py)."""

import re
import sys
from pathlib import Path

import dotenv

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

# _aws loads .env on import; keep it out of the other tests (see test_scripts_infra_path.py)
_load_dotenv = dotenv.load_dotenv
dotenv.load_dotenv = lambda *args, **kwargs: False
try:
    import setup_pipeline_alarms as alarms  # noqa: E402
finally:
    dotenv.load_dotenv = _load_dotenv

TOPIC = "sns-topic-arn-placeholder"


def _filter_matches(pattern: str, line: str) -> bool:
    """CloudWatch semantics for a quoted term pattern: the exact phrase occurs in the line."""
    assert pattern.startswith('"') and pattern.endswith('"')
    return pattern[1:-1] in line


def test_every_pipeline_handler_prints_a_line_the_filter_matches():
    """The filter only works while every handler still prints its FAILED line."""
    for fn in alarms.PIPELINES:
        app = fn.removeprefix("ai-platform-").replace("-", "_")
        source = (ROOT / "apps" / app / "lambda_handler.py").read_text(encoding="utf-8")
        printed = re.findall(r'print\(f"(\[\w+\] FAILED: )', source)
        assert printed, f"{app}: no FAILED print in the handler"
        assert all(_filter_matches(alarms.FILTER_PATTERN, p + "boom") for p in printed)


def test_filter_ignores_ordinary_phase_logs():
    for line in ("[pipeline] phase 6 — notify", "[report_indexer] failed: timeout", "[notify] sent: ok"):
        assert not _filter_matches(alarms.FILTER_PATTERN, line)


def test_synthesis_is_not_covered_twice():
    assert "ai-platform-synthesis-pipeline" not in alarms.PIPELINES


def test_metric_filter_writes_one_per_failed_run():
    spec = alarms.metric_filter_spec("ai-platform-radar-pipeline")
    assert spec["logGroupName"] == "/aws/lambda/ai-platform-radar-pipeline"
    (transform,) = spec["metricTransformations"]
    assert transform == {
        "metricName": "ai-platform-radar-pipeline-failed",
        "metricNamespace": "AIPlatform/Pipelines",
        "metricValue": "1",
    }


def test_alarm_adds_lambda_errors_and_handled_failures():
    spec = alarms.alarm_spec("ai-platform-cleanup", TOPIC)
    assert spec["AlarmName"] == "ai-platform-cleanup-failed"
    assert spec["AlarmActions"] == [TOPIC]
    assert spec["Threshold"] == 1
    assert spec["ComparisonOperator"] == "GreaterThanOrEqualToThreshold"
    assert spec["TreatMissingData"] == "notBreaching"
    by_id = {m["Id"]: m for m in spec["Metrics"]}
    assert [m["Id"] for m in spec["Metrics"] if m["ReturnData"]] == ["failed"]
    assert by_id["failed"]["Expression"] == "FILL(errors, 0) + FILL(handled, 0)"
    errors = by_id["errors"]["MetricStat"]["Metric"]
    assert (errors["Namespace"], errors["MetricName"]) == ("AWS/Lambda", "Errors")
    assert errors["Dimensions"] == [{"Name": "FunctionName", "Value": "ai-platform-cleanup"}]
    handled = by_id["handled"]["MetricStat"]["Metric"]
    assert handled == {"Namespace": "AIPlatform/Pipelines", "MetricName": "ai-platform-cleanup-failed"}
    # the alarm's filter metric must be the one the metric filter writes
    assert handled["MetricName"] == alarms.metric_filter_spec("ai-platform-cleanup")["metricTransformations"][0]["metricName"]


def test_alarm_names_do_not_collide_with_the_synthesis_alarm():
    names = {alarms.alarm_name(fn) for fn in alarms.PIPELINES}
    assert len(names) == len(alarms.PIPELINES)
    assert "ai-platform-synthesis-pipeline-errors" not in names
