"""Monitoring page: key figures, traffic lights and the governance register. No DB."""

from datetime import UTC, date, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiplatform.storage.usage_models import ChatRequestMetric
from apps.knowledge_platform.services import governance, monitoring_service
from apps.knowledge_platform.services.monitoring_service import (
    MIN_REQUESTS,
    _model_kpi,
    _model_statuses,
    _percentile_95,
    _quality_kpi,
    cost_usd,
    get_monitoring,
    status_for,
)

NOW = datetime.now(UTC)


def _row(status="answered", **values) -> ChatRequestMetric:
    defaults = {
        "created_at": NOW, "app": "ai_chat", "source": "news", "model": "gpt-6-luna", "duration_ms": 4000,
        "input_tokens": 1000, "output_tokens": 200, "hit_count": 3, "cited_count": 1, "newest_source_at": None,
    }
    return ChatRequestMetric(status=status, **defaults | values)


async def _monitoring(rows, days=30):
    session = MagicMock()
    session.scalars = AsyncMock(return_value=MagicMock(all=lambda: rows))
    since = [(app, NOW) for app in {r.app for r in rows}]
    session.execute = AsyncMock(return_value=MagicMock(tuples=lambda: MagicMock(all=lambda: since)))
    with patch.object(monitoring_service, "get_agent_statuses", AsyncMock(return_value=[])):
        result = await get_monitoring(session, days)
    return result, {k.id: k for k in result.kpis}


@pytest.mark.parametrize(("value", "good", "warning", "expected"), [
    (0.02, 0.02, 0.05, "good"), (0.05, 0.02, 0.05, "warning"), (0.06, 0.02, 0.05, "critical"),
    (0.90, 0.90, 0.75, "good"), (0.75, 0.90, 0.75, "warning"), (0.74, 0.90, 0.75, "critical"),
    (None, 1, 2, "none"),
])
def test_traffic_light_works_in_both_directions(value, good, warning, expected):
    assert status_for(value, good, warning) == expected


def test_cost_uses_list_prices_and_admits_missing_ones():
    assert cost_usd("gpt-6-luna", 1_000_000, 1_000_000) == pytest.approx(0.60)
    assert cost_usd("gpt-6-luna-2026-10-14", 1_000_000, 0) == pytest.approx(0.10)
    assert cost_usd("gpt-9", 1000, 1000) is None and cost_usd(None, 1000, 0) is None


def test_percentile_is_a_measured_value():
    assert _percentile_95(range(1, 101)) == 95
    assert _percentile_95([7.0]) == 7.0


async def test_key_figures_from_a_mixed_month():
    rows = (
        [_row(newest_source_at=NOW - timedelta(days=4)) for _ in range(36)]
        + [_row(cited_count=0) for _ in range(4)]
        + [_row("no_hits", hit_count=0, cited_count=None) for _ in range(10)]
        + [_row("error", hit_count=None, cited_count=None, duration_ms=29_000) for _ in range(5)]
    )
    result, kpis = await _monitoring(rows)
    assert (kpis["cited"].value, kpis["cited"].status) == (0.9, "good")
    assert (kpis["no_hits"].value, kpis["no_hits"].status) == (0.2, "warning")  # errors were not searched
    assert (kpis["errors"].value, kpis["errors"].status) == (pytest.approx(5 / 55), "critical")
    assert (kpis["duration"].value, kpis["duration"].status) == (29, "critical")
    assert (kpis["source_age"].value, kpis["source_age"].status) == (4, "good")
    assert kpis["cost"].value == pytest.approx(55 * 0.0002)
    today = result.daily[-1]
    assert (len(result.daily), today.answered, today.no_hits, today.errors) == (30, 40, 10, 5)
    assert (result.model_usage[0].requests, result.model_usage[0].input_tokens) == (55, 55_000)


async def test_few_requests_show_a_value_but_no_traffic_light():
    _, kpis = await _monitoring([_row("error") for _ in range(MIN_REQUESTS - 1)])
    assert (kpis["errors"].value, kpis["errors"].status) == (1, "none")


async def test_no_requests_at_all():
    result, kpis = await _monitoring([], days=7)
    assert (result.requests, len(result.daily), kpis["duration"].value) == (0, 7, None)
    assert (kpis["errors"].status, kpis["cost"].value) == ("none", 0)


async def test_requests_without_a_price_are_reported():
    _, kpis = await _monitoring([_row(model="gpt-9")])
    assert kpis["cost"].detail == "Requests without a known price are missing: 1"


async def test_the_consulting_accelerator_is_shown_apart_from_the_chats():
    def call(source, status="answered", **values):
        return _row(status, app="consulting", source=source, hit_count=None, cited_count=None, **values)

    calls = [
        call("backlog", input_tokens=1_000_000, output_tokens=0, duration_ms=8000),
        call("backlog", "error", input_tokens=0, output_tokens=0, duration_ms=30_000),
        call("analysis", model="gpt-9"), call("new_step"),
    ]
    result, kpis = await _monitoring([_row() for _ in range(MIN_REQUESTS)] + calls)
    assert (result.requests, kpis["cited"].value, kpis["errors"].value) == (MIN_REQUESTS, 1, 0)
    assert (result.daily[-1].answered, result.model_usage[0].requests) == (MIN_REQUESTS, MIN_REQUESTS)
    assert [s.step for s in result.consulting.steps] == ["Clarification: first analysis", "Backlog", "new_step"]
    analysis, backlog, _ = result.consulting.steps
    assert analysis.cost_usd is None  # no known price is not the same as free
    assert (backlog.calls, backlog.errors, backlog.median_seconds) == (2, 1, 19)
    assert backlog.cost_usd == pytest.approx(0.10)
    assert (result.consulting.calls, result.consulting.measured_since) == (4, NOW)
    assert result.consulting.cost_usd == pytest.approx(0.1002)


async def test_the_consulting_accelerator_before_its_first_call():
    result, _ = await _monitoring([_row()])
    assert (result.consulting.calls, result.consulting.steps, result.consulting.measured_since) == (0, [], None)


@pytest.mark.parametrize(("today", "expected"), [
    (date(2026, 9, 1), "good"), (date(2026, 11, 1), "warning"), (date(2026, 12, 26), "critical"),
    (date(2027, 2, 1), "critical"),
])
def test_an_announced_shutdown_turns_yellow_and_then_red(monkeypatch, today, expected):
    monkeypatch.setattr(governance, "models_in_use", lambda: [governance.ModelInUse("Radars", "gpt-4o-mini")])
    models = _model_statuses(today)
    assert (models[0].status, _model_kpi(models).status) == (expected, expected)


def test_a_model_missing_from_the_register_is_not_green(monkeypatch):
    monkeypatch.setattr(governance, "models_in_use", lambda: [governance.ModelInUse("Chat", "gpt-9")])
    models = _model_statuses(date(2026, 12, 26))
    assert (models[0].checked, _model_kpi(models).status) == (False, "none")


def test_every_model_in_use_is_in_the_register():
    assert all(m.checked for m in _model_statuses(date(2026, 12, 26)))


def test_an_old_quality_check_is_no_longer_green():
    checked = governance.QUALITY_CHECK.checked_on
    assert _quality_kpi(checked + timedelta(days=90)).status == "good"
    assert _quality_kpi(checked + timedelta(days=91)).status == "warning"
