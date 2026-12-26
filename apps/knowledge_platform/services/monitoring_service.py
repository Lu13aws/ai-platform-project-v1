"""Key figures for the monitoring page, computed from chat_request_metrics and the governance register."""

import re
from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, date, datetime, time, timedelta
from statistics import median

from aiplatform.chat_metrics import AI_CHAT, DEMO_CHAT
from aiplatform.storage.usage_models import ChatRequestMetric
from apps.knowledge_platform.api.schemas import (
    ConsultingUsage,
    DailyUsage,
    Kpi,
    KpiStatus,
    ModelStatus,
    ModelUsage,
    MonitoringResponse,
    OpenPointItem,
    StepUsage,
)
from apps.knowledge_platform.services import governance
from apps.knowledge_platform.services.platform_service import get_agent_statuses
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

# Below this many requests a share says little: the value is shown without a traffic light.
MIN_REQUESTS = 20
# OpenAI stops at 10 USD per month for the whole platform; the chats may use half of it.
CHAT_BUDGET_USD_PER_30_DAYS = 5.0
CHATS = (DEMO_CHAT, AI_CHAT)
# Written by the repository ai-consulting-accelerator-project (services/usage.py), one row per model call.
CONSULTING = "consulting"
CONSULTING_STEPS = {  # in the order of the flow
    "analysis": "Clarification: first analysis",
    "questions": "Clarification: open questions",
    "refinement": "Clarification: updated analysis",
    "business_case": "Clarification: business case",
    "backlog": "Backlog",
    "ticket_comparison": "Comparison with open tickets",
    "framework_question": "Method question",
    "other": "Other tools",
}
_DATE_SUFFIX = re.compile(r"-\d{4}-\d{2}-\d{2}$")


def _facts(model: str) -> governance.ModelFacts | None:
    return governance.MODEL_FACTS.get(model) or governance.MODEL_FACTS.get(_DATE_SUFFIX.sub("", model))


def cost_usd(model: str | None, input_tokens: int, output_tokens: int) -> float | None:
    """List price, None if the register has no price. Cheaper cached input is not considered."""
    facts = _facts(model) if model else None
    if facts is None or facts.input_usd_per_million is None or facts.output_usd_per_million is None:
        return None
    return (input_tokens * facts.input_usd_per_million + output_tokens * facts.output_usd_per_million) / 1_000_000


def status_for(value: float | None, good: float, warning: float) -> KpiStatus:
    """Traffic light. good < warning: low values are good; good > warning: high values are good."""
    if value is None:
        return "none"
    if good > warning:
        value, good, warning = -value, -good, -warning
    return "good" if value <= good else "warning" if value <= warning else "critical"


def _percentile_95(values: Sequence[float]) -> float:
    ordered = sorted(values)
    return ordered[max(0, -(-len(ordered) * 95 // 100) - 1)]  # nearest rank


def _chat_kpis(rows: Sequence[ChatRequestMetric], days: int) -> list[Kpi]:
    answered = [r for r in rows if r.status == "answered"]
    searched = [r for r in rows if r.hit_count is not None]
    seconds = [r.duration_ms / 1000 for r in rows]
    ages = [(r.created_at - r.newest_source_at).total_seconds() / 86400 for r in answered if r.newest_source_at]
    costs = [cost_usd(r.model, r.input_tokens, r.output_tokens) for r in rows]
    unpriced = sum(1 for r, c in zip(rows, costs, strict=True) if c is None and r.input_tokens)
    budget = CHAT_BUDGET_USD_PER_30_DAYS * days / 30

    def share(part: int, whole: int) -> float | None:
        return part / whole if whole else None

    def kpi(id_: str, label: str, value, unit, good, warning, target, sample: int, detail: str = "") -> Kpi:
        if sample < MIN_REQUESTS:
            few = f"Too few requests for a rating ({sample} of {MIN_REQUESTS})"
            return Kpi(id=id_, label=label, value=value, unit=unit, status="none", target=target, detail=few)
        return Kpi(
            id=id_, label=label, value=value, unit=unit, status=status_for(value, good, warning),
            target=target, detail=detail,
        )

    cited = share(sum(1 for r in answered if r.cited_count), len(answered))
    no_hits = share(sum(1 for r in searched if r.hit_count == 0), len(searched))
    errors = share(sum(1 for r in rows if r.status == "error"), len(rows))
    return [
        kpi("cited", "Answers with sources", cited, "percent", 0.90, 0.75, "at least 90 %", len(answered)),
        kpi("no_hits", "Questions without a hit", no_hits, "percent", 0.10, 0.25, "at most 10 %", len(searched)),
        kpi("source_age", "Age of the newest source", median(ages) if ages else None, "days", 14, 35,
            "at most 14 days", len(ages), "Median, news and radar questions only"),
        kpi("duration", "Response time", _percentile_95(seconds) if seconds else None, "seconds", 15, 25,
            "at most 15 s", len(rows),
            f"95 % are faster, the median is {median(seconds):.1f} s" if seconds else ""),
        kpi("errors", "Failed requests", errors, "percent", 0.02, 0.05, "at most 2 %", len(rows)),
        # A sum needs no minimum number of requests.
        Kpi(
            id="cost", label="Cost of both chats", value=sum(c for c in costs if c is not None), unit="usd",
            status=status_for(sum(c for c in costs if c is not None), budget, budget * 1.6),
            target=f"at most {budget:.2f} USD in {days} days",
            detail=f"Requests without a known price are missing: {unpriced}" if unpriced else "Estimate from list prices",
        ),
    ]


def _quality_kpi(today: date) -> Kpi:
    check = governance.QUALITY_CHECK
    value = check.usable_answers / check.questions
    status = status_for(value, 0.90, 0.75)
    expired = (today - check.checked_on).days > governance.QUALITY_CHECK_VALID_DAYS
    return Kpi(
        id="quality", label="Usable answers in the test", value=value, unit="percent",
        status="warning" if expired and status == "good" else status, target="at least 90 %",
        detail=f"{check.usable_answers} of {check.questions} fixed questions, {check.scope}, {check.checked_on}"
        + (", check is due again" if expired else ""),
    )


def _model_statuses(today: date) -> list[ModelStatus]:
    statuses = []
    for used in governance.models_in_use():
        facts = _facts(used.model)
        days_left = (facts.shutdown - today).days if facts and facts.shutdown else None
        if facts is None:
            status: KpiStatus = "none"  # nobody has checked this model yet
        elif days_left is None:
            status = "good"
        else:
            status = status_for(days_left, 90, 30)
        statuses.append(ModelStatus(
            component=used.component, model=used.model, shutdown=facts.shutdown if facts else None,
            days_left=days_left, checked=facts is not None, status=status,
        ))
    return statuses


def _model_kpi(models: list[ModelStatus]) -> Kpi:
    order = {"critical": 0, "warning": 1, "none": 2, "good": 3}
    affected = sum(1 for m in models if m.status in ("critical", "warning"))
    return Kpi(
        id="models", label="Models close to shutdown", value=affected, unit="count",
        status=min((m.status for m in models), key=order.__getitem__), target="none within 90 days",
        detail=f"{affected} of {len(models)} components" if affected else "",
    )


def _daily(rows: Sequence[ChatRequestMetric], first: date, today: date) -> list[DailyUsage]:
    usage = {
        first + timedelta(days=i): DailyUsage(day=first + timedelta(days=i))
        for i in range((today - first).days + 1)
    }
    for r in rows:
        day = usage.get(r.created_at.astimezone(UTC).date())
        if day is None:
            continue
        if r.status == "error":
            day.errors += 1
        elif r.status == "no_hits":
            day.no_hits += 1
        else:
            day.answered += 1
        day.tokens += r.input_tokens + r.output_tokens
        day.cost_usd += cost_usd(r.model, r.input_tokens, r.output_tokens) or 0
    return list(usage.values())


def _model_usage(rows: Sequence[ChatRequestMetric]) -> list[ModelUsage]:
    groups: dict[str | None, list[ChatRequestMetric]] = defaultdict(list)
    for r in rows:
        groups[r.model].append(r)
    usage = [
        ModelUsage(
            model=model or "unknown", requests=len(group),
            input_tokens=(tokens_in := sum(r.input_tokens for r in group)),
            output_tokens=(tokens_out := sum(r.output_tokens for r in group)),
            cost_usd=cost_usd(model, tokens_in, tokens_out),
        )
        for model, group in groups.items()
    ]
    return sorted(usage, key=lambda u: u.requests, reverse=True)


def _consulting_steps(rows: Sequence[ChatRequestMetric]) -> list[StepUsage]:
    groups: dict[str, list[ChatRequestMetric]] = defaultdict(list)
    for r in rows:
        groups[r.source].append(r)
    order = list(CONSULTING_STEPS)
    steps = []
    for step in sorted(groups, key=lambda s: order.index(s) if s in order else len(order)):
        group = groups[step]
        # A failed call used no tokens that we know of, so it needs no price.
        costs = [cost_usd(r.model, r.input_tokens, r.output_tokens) for r in group if r.status != "error"]
        steps.append(StepUsage(
            step=CONSULTING_STEPS.get(step, step), calls=len(group),
            errors=sum(1 for r in group if r.status == "error"),
            input_tokens=sum(r.input_tokens for r in group), output_tokens=sum(r.output_tokens for r in group),
            cost_usd=None if None in costs else sum(costs),
            median_seconds=median(r.duration_ms for r in group) / 1000,
        ))
    return steps


async def get_monitoring(session: AsyncSession, days: int) -> MonitoringResponse:
    """The last `days` UTC days including today. At most 150 chat requests a day (public daily limit);
    the Consulting Accelerator has one user."""
    today = datetime.now(UTC).date()
    first = today - timedelta(days=days - 1)
    measured = (await session.scalars(
        select(ChatRequestMetric).where(ChatRequestMetric.created_at >= datetime.combine(first, time.min, tzinfo=UTC))
    )).all()
    # Anything but the chats would distort their traffic lights.
    rows = [r for r in measured if r.app in CHATS]
    consulting = [r for r in measured if r.app == CONSULTING]
    first_measured = dict((await session.execute(
        select(ChatRequestMetric.app, func.min(ChatRequestMetric.created_at)).group_by(ChatRequestMetric.app)
    )).tuples().all())
    models = _model_statuses(today)
    return MonitoringResponse(
        days=days,
        measured_since=min((first_measured[app] for app in CHATS if app in first_measured), default=None),
        requests=len(rows),
        kpis=[_quality_kpi(today), *_chat_kpis(rows, days), _model_kpi(models)],
        daily=_daily(rows, first, today),
        model_usage=_model_usage(rows),
        consulting=ConsultingUsage(
            measured_since=first_measured.get(CONSULTING), calls=len(consulting),
            cost_usd=sum(cost_usd(r.model, r.input_tokens, r.output_tokens) or 0 for r in consulting),
            steps=_consulting_steps(consulting),
        ),
        models=models,
        models_checked_on=governance.MODEL_FACTS_CHECKED_ON,
        open_points=[OpenPointItem(title=p.title, due=p.due, note=p.note) for p in governance.OPEN_POINTS],
        agents=await get_agent_statuses(session),
    )
