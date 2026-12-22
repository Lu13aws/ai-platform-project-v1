"""Characterization test for build_report_payload's per-model price-change percentages."""

from datetime import UTC, datetime, timedelta

from aiplatform.agents.token_price_reporter import build_report_payload, last_commit_per_day

_NOW = datetime(2026, 9, 26, tzinfo=UTC)


def _snap(days_ago: int, input_per_1m: float) -> dict:
    return {
        "effective_date": _NOW - timedelta(days=days_ago),
        "input_cost_per_token": input_per_1m / 1e6,
        "output_cost_per_token": input_per_1m * 4 / 1e6,
        "context_window": 1000,
        "source_commit_sha": "abc",
    }


def test_change_pct_is_computed_per_model_from_its_own_history():
    snapshots = {
        "model-a": [_snap(400, 10.0), _snap(100, 8.0), _snap(10, 5.0)],
        "model-b": [_snap(500, 2.0), _snap(200, 2.0), _snap(5, 3.0)],
        "model-c": [_snap(30, 7.0)],
    }

    models = {m["model_id"]: m for m in build_report_payload(snapshots, _NOW)["models"]}

    assert (models["model-a"]["change_pct_90d"], models["model-a"]["change_pct_1y"]) == (-37.5, -50.0)
    assert (models["model-b"]["change_pct_90d"], models["model-b"]["change_pct_1y"]) == (50.0, 50.0)
    assert (models["model-c"]["change_pct_90d"], models["model-c"]["change_pct_1y"]) == (None, None)


def test_report_flags_models_dropped_from_litellm_and_lists_candidates():
    snapshots = {"claude-3-opus-20240229": [_snap(400, 15.0)], "gpt-5.5": [_snap(30, 5.0)]}
    catalog = {
        "gpt-5.5": {"mode": "chat", "deprecation_date": "2027-06-01"},
        "gpt-5.7": {"mode": "chat"},
        "gpt-5.7-2026-12-01": {"mode": "chat"},
        "claude-opus-6": {"mode": "chat"},
        "gemini/gemini-embedding-9": {"mode": "embedding"},
        "us.anthropic.claude-opus-6": {"mode": "chat"},
    }

    report = build_report_payload(snapshots, _NOW, catalog)
    models = {m["model_id"]: m for m in report["models"]}

    assert models["claude-3-opus-20240229"]["listed"] is False
    assert (models["gpt-5.5"]["listed"], models["gpt-5.5"]["deprecation_date"]) == (True, "2027-06-01")
    assert report["untracked_candidates"] == ["claude-opus-6", "gpt-5.7"]


def test_last_commit_per_day_keeps_latest_commit_of_each_day():
    def c(sha, date):
        return {"sha": sha, "commit": {"committer": {"date": date}}}

    commits = [c("a", "2026-12-01T08:00:00Z"), c("b", "2026-12-01T20:00:00Z"), c("c", "2026-12-02T09:00:00Z")]

    assert [x["sha"] for x in last_commit_per_day(commits)] == ["b", "c"]
