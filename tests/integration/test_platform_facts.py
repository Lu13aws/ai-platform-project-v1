"""
Facts for the AI Chat, read from real tables. Requires PostgreSQL (make dev-up + make migrate).
Rows are flushed inside a transaction and rolled back.
"""

from datetime import UTC, date, datetime, timedelta

import pytest
from aiplatform.settings import settings
from aiplatform.storage.competitor_models import (
    CompetitorReport,
    CompetitorSignal,
    CompetitorSource,
)
from aiplatform.storage.radar_models import RadarEntry, RadarReport
from aiplatform.storage.regulatory_models import (
    RegulatoryChange,
    RegulatoryDocument,
    RegulatoryReport,
    RegulatorySource,
)
from aiplatform.storage.token_price_models import TokenPriceSnapshot
from apps.knowledge_platform.services.platform_facts import Plan, load_facts
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

NOW = datetime(2099, 12, 21, 8, tzinfo=UTC)  # after any real row in a developer's database


@pytest.fixture
async def session():
    engine = create_async_engine(settings.database_url)
    async with AsyncSession(engine, expire_on_commit=False) as s:
        yield s
        await s.rollback()
    await engine.dispose()


async def _load(session, source, **plan):
    return [f.content for f in await load_facts(session, Plan(query="q", source=source, **plan))]


async def _add_signals(session, *signals):
    source = CompetitorSource(company_name="Zeta", name="Blog", url="https://zeta.test", source_type="blog")
    session.add(source)
    await session.flush()
    for title, days_ago, impact in signals:
        session.add(CompetitorSignal(
            source_id=source.id, company_name="Zeta", signal_type="product_announcement", title=title,
            summary="100% sure", sentiment="neutral", impact_level=impact,
            signal_date=NOW - timedelta(days=days_ago), expires_at=NOW + timedelta(days=365),
        ))
    await session.flush()


async def test_news_starts_with_the_newest_signal_and_the_latest_report(session):
    await _add_signals(session, ("old", 40, "High"), ("new", 0, "Low"))
    session.add(CompetitorReport(generated_at=NOW, s3_key_json="k", s3_key_html="k", signal_count=69, company_count=6))
    await session.flush()

    facts = await _load(session, "news")
    assert facts[0].startswith("Latest Competitor Radar report: 2099-12-21, 69 signals")
    assert facts[1].startswith("2099-12-21 | Zeta") and "new" in facts[1]


async def test_news_for_a_name_and_a_period(session):
    await _add_signals(session, ("before", 40, "High"), ("within", 5, "Low"))
    facts = await _load(session, "news", subjects=["zeta"], since=date(2099, 12, 1))
    assert len(facts) == 1 and "within" in facts[0]
    assert await _load(session, "news", subjects=["no such vendor"]) == []


async def test_wildcards_in_a_name_are_literal(session):
    await _add_signals(session, ("a", 1, "Low"))
    assert await _load(session, "news", subjects=["100_"]) == []
    assert len(await _load(session, "news", subjects=["100%"])) == 1


async def test_radar_lists_every_technology_of_a_category(session):
    session.add_all([
        RadarEntry(technology_name=f"Zeta {i:02}", vendor="Zeta", category="Adopt", summary="s", trend="up",
                   last_updated_at=NOW)
        for i in range(30)
    ])
    session.add(RadarReport(generated_at=NOW, source_count=7, signal_count=777, entry_count=30))
    await session.flush()

    facts = await _load(session, "radar", category="Adopt", subjects=["Zeta"])
    assert "2099-12-21, 777 signals" in facts[0]
    assert facts[1].startswith("30 technologies on Adopt") and "Zeta 29 (Zeta)" in facts[1]


async def test_prices_show_the_latest_and_the_previous_price(session):
    for days_ago, price in ((100, 15e-6), (10, 5e-6)):
        session.add(TokenPriceSnapshot(
            model_id="zeta-opus-9", provider="zeta", input_cost_per_token=price, output_cost_per_token=price * 5,
            effective_date=NOW - timedelta(days=days_ago),
        ))
    await session.flush()

    (fact,) = await _load(session, "prices", subjects=["Zeta Opus"])
    assert "input 5 USD, output 25 USD per 1M tokens, since 2099-12-11; before: input 15 USD" in fact
    assert await _load(session, "prices", subjects=["Zeta Opus"], since=date(2099, 12, 15)) == []


async def test_regulatory_changes_come_with_source_and_date(session):
    source = RegulatorySource(name="Zeta Act", url="https://act.test", source_type="html", domain="AI")
    session.add(source)
    await session.flush()
    document = RegulatoryDocument(source_id=source.id, content_hash="h", s3_key="k")
    session.add(document)
    await session.flush()
    session.add(RegulatoryChange(source_id=source.id, new_document_id=document.id, diff_summary="New duty",
                                 impact_level="High", category="AI", detected_at=NOW))
    session.add(RegulatoryReport(generated_at=NOW, source_count=6, change_count=3))
    await session.flush()

    facts = await _load(session, "regulatory", subjects=["Zeta Act"])
    assert "2099-12-21, 3 changes in 6" in facts[0]
    assert facts[1].startswith("2099-12-21 | Zeta Act | AI | impact High")
