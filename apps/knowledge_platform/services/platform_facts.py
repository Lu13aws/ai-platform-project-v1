"""
Dated facts for the AI Chat, read from the pipeline tables with fixed queries.

The language model only fills in a Plan (source, names, period). It never writes SQL.
"""

from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time
from uuid import UUID, uuid4

from aiplatform.agents.token_price_reporter import DISPLAY_NAMES
from aiplatform.retrieval.vector_store import SearchResult
from aiplatform.storage.competitor_models import CompetitorReport, CompetitorSignal
from aiplatform.storage.radar_models import RadarEntry, RadarReport, RadarSignal
from aiplatform.storage.regulatory_models import (
    RegulatoryChange,
    RegulatoryReport,
    RegulatorySource,
)
from aiplatform.storage.token_price_models import TokenPriceSnapshot
from sqlalchemy import Date, case, cast, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

SOURCES = ("news", "radar", "prices", "regulatory", "documents")
_NEWS_LIMIT = 20
_NEWS_LIMIT_PERIOD = 30


@dataclass
class Plan:
    query: str
    language: str = "en"
    source: str = "documents"
    subjects: list[str] = field(default_factory=list)
    since: date | None = None
    category: str | None = None

    @property
    def since_datetime(self) -> datetime | None:
        return datetime.combine(self.since, time.min, tzinfo=UTC) if self.since else None


def _fact(content: str, source_uri: str, dated_at: datetime | None, row_id: UUID | None = None) -> SearchResult:
    fact_id = row_id or uuid4()
    return SearchResult(
        chunk_id=fact_id,
        document_id=fact_id,
        content=content,
        score=None,
        source_uri=source_uri,
        metadata={},
        dated_at=dated_at,
    )


def _mentions(subjects: list[str], *columns):
    """Any of the names occurs in any of the columns."""
    return or_(*(column.icontains(name, autoescape=True) for name in subjects for column in columns))


async def load_facts(session: AsyncSession, plan: Plan) -> list[SearchResult]:
    """Facts for the planned source; empty if it is 'documents' or the tables have no match."""
    match plan.source:
        case "news":
            return await _news(session, plan)
        case "radar":
            return await _radar(session, plan)
        case "prices":
            return await _prices(session, plan)
        case "regulatory":
            return await _regulatory(session, plan)
        case _:
            return []


async def _news(session: AsyncSession, plan: Plan) -> list[SearchResult]:
    impact = case(
        (CompetitorSignal.impact_level == "High", 0), (CompetitorSignal.impact_level == "Medium", 1), else_=2
    )
    day = cast(CompetitorSignal.signal_date, Date)
    signals = select(CompetitorSignal)
    if plan.subjects:
        signals = signals.where(_mentions(
            plan.subjects, CompetitorSignal.company_name, CompetitorSignal.title, CompetitorSignal.summary
        ))
    if plan.since_datetime:
        # A period can hold hundreds of signals: take the important ones, not just the last week.
        signals = signals.where(CompetitorSignal.signal_date >= plan.since_datetime)
        signals = signals.order_by(impact, day.desc()).limit(_NEWS_LIMIT_PERIOD)
    else:
        signals = signals.order_by(day.desc(), impact).limit(_NEWS_LIMIT)
    dated = [
        (s.signal_date, _fact(
            f"{s.signal_date:%Y-%m-%d} | {s.company_name} | {s.signal_type} | impact {s.impact_level}\n"
            f"{s.title}: {s.summary}",
            s.url or "table://competitor_signals",
            s.signal_date,
            s.id,
        ))
        for s in await session.scalars(signals)
    ]

    if plan.subjects:
        tech = select(RadarSignal).where(
            _mentions(plan.subjects, RadarSignal.technology_name, RadarSignal.vendor)
        )
        if plan.since_datetime:
            tech = tech.where(RadarSignal.signal_date >= plan.since_datetime)
        dated += [
            (s.signal_date, _fact(
                f"{s.signal_date:%Y-%m-%d} | {s.vendor} | {s.technology_name} | Technology Radar signal: "
                f"{s.category}\n{s.signal_text[:500]}",
                "table://radar_signals",
                s.signal_date,
                s.id,
            ))
            for s in await session.scalars(tech.order_by(RadarSignal.signal_date.desc()).limit(10))
        ]
    facts = [fact for _, fact in sorted(dated, key=lambda item: item[0], reverse=True)]

    if facts and not plan.subjects:
        report = await session.scalar(select(CompetitorReport).order_by(CompetitorReport.generated_at.desc()).limit(1))
        if report:
            facts.insert(0, _fact(
                f"Latest Competitor Radar report: {report.generated_at:%Y-%m-%d}, "
                f"{report.signal_count} signals, {report.company_count} companies.",
                f"report://{report.s3_key_json}",
                report.generated_at,
                report.id,
            ))
    return facts


async def _radar(session: AsyncSession, plan: Plan) -> list[SearchResult]:
    entries = select(RadarEntry)
    if plan.category:
        entries = entries.where(RadarEntry.category == plan.category)
    if plan.subjects:
        entries = entries.where(_mentions(plan.subjects, RadarEntry.technology_name, RadarEntry.vendor))
    if plan.since_datetime:
        entries = entries.where(RadarEntry.last_updated_at >= plan.since_datetime)
    rows = list(await session.scalars(entries.order_by(RadarEntry.last_updated_at.desc())))
    if not rows:
        return []

    facts = []
    report = await session.scalar(select(RadarReport).order_by(RadarReport.generated_at.desc()).limit(1))
    if report:
        counts = dict((await session.execute(
            select(RadarEntry.category, func.count()).group_by(RadarEntry.category)
        )).tuples().all())
        facts.append(_fact(
            f"Latest Technology Radar report: {report.generated_at:%Y-%m-%d}, {report.signal_count} signals, "
            f"{sum(counts.values())} technologies: "
            + ", ".join(f"{name} {counts.get(name, 0)}" for name in ("Adopt", "Trial", "Assess", "Hold")),
            "table://radar_entries",
            report.generated_at,
        ))
    if plan.category:
        names = ", ".join(sorted(f"{e.technology_name} ({e.vendor})" for e in rows))
        facts.append(_fact(
            f"{len(rows)} technologies on {plan.category}: {names}", "table://radar_entries", rows[0].last_updated_at
        ))
        details = rows[:5]
    elif plan.subjects:
        details = rows[:20]
    else:
        # "What is in the latest radar": technologies that moved in the last run, then the newest ones.
        moved = [e for e in rows if e.previous_category and e.previous_category != e.category]
        details = moved[:15] + [e for e in rows if e not in moved][:10]
    for e in details:
        move = f", moved from {e.previous_category}" if e.previous_category not in (None, e.category) else ""
        facts.append(_fact(
            f"{e.last_updated_at:%Y-%m-%d} | {e.technology_name} ({e.vendor}): {e.category}{move}, "
            f"trend {e.trend}\n{e.summary[:400]}",
            "table://radar_entries",
            e.last_updated_at,
            e.id,
        ))
    return facts


def _price(snapshot: TokenPriceSnapshot) -> str:
    return (
        f"input {snapshot.input_cost_per_token * 1_000_000:.4g} USD, "
        f"output {snapshot.output_cost_per_token * 1_000_000:.4g} USD per 1M tokens"
    )


async def _prices(session: AsyncSession, plan: Plan) -> list[SearchResult]:
    history: dict[str, list[TokenPriceSnapshot]] = {}
    for snapshot in await session.scalars(
        select(TokenPriceSnapshot).order_by(TokenPriceSnapshot.effective_date.desc())
    ):
        history.setdefault(snapshot.model_id, []).append(snapshot)

    def label(model_id: str) -> str:
        return DISPLAY_NAMES.get(model_id, model_id)

    def wanted(model_id: str, provider: str) -> bool:
        haystack = f"{label(model_id)} {model_id} {provider}".lower()
        return any(all(word in haystack for word in name.lower().split()) for name in plan.subjects)

    selected = {m: s for m, s in history.items() if wanted(m, s[0].provider)} if plan.subjects else history
    if plan.since_datetime:
        selected = {m: s for m, s in selected.items() if s[0].effective_date >= plan.since_datetime}
    if not selected:
        return []

    lines = []
    for model_id, snapshots in sorted(selected.items(), key=lambda i: i[1][0].effective_date, reverse=True):
        line = f"- {label(model_id)} ({snapshots[0].provider}): {_price(snapshots[0])}, "
        line += f"since {snapshots[0].effective_date:%Y-%m-%d}"
        if len(snapshots) > 1:
            line += f"; before: {_price(snapshots[1])}"
        lines.append(line)
    report_date = await session.scalar(select(func.max(TokenPriceSnapshot.created_at)))
    return [_fact(
        f"Token list prices from the Token Price Radar (last new price recorded {report_date:%Y-%m-%d}, "
        "not every model on the market is tracked):\n" + "\n".join(lines),
        "table://token_price_snapshots",
        report_date,
    )]


async def _regulatory(session: AsyncSession, plan: Plan) -> list[SearchResult]:
    changes = select(RegulatoryChange, RegulatorySource.name, RegulatorySource.url).join(
        RegulatorySource, RegulatorySource.id == RegulatoryChange.source_id
    )
    if plan.subjects:
        changes = changes.where(_mentions(plan.subjects, RegulatorySource.name, RegulatoryChange.diff_summary))
    if plan.since_datetime:
        changes = changes.where(RegulatoryChange.detected_at >= plan.since_datetime)
    rows = (await session.execute(changes.order_by(RegulatoryChange.detected_at.desc()).limit(15))).tuples().all()
    if not rows:
        return []
    facts = [
        _fact(
            f"{change.detected_at:%Y-%m-%d} | {name} | {change.category} | impact {change.impact_level}\n"
            f"{change.diff_summary}",
            url,
            change.detected_at,
            change.id,
        )
        for change, name, url in rows
    ]
    report = await session.scalar(select(RegulatoryReport).order_by(RegulatoryReport.generated_at.desc()).limit(1))
    if report:
        facts.insert(0, _fact(
            f"Latest Regulatory Radar report: {report.generated_at:%Y-%m-%d}, "
            f"{report.change_count} changes in {report.source_count} monitored sources.",
            "table://regulatory_reports",
            report.generated_at,
            report.id,
        ))
    return facts
