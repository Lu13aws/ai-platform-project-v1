"""
Re-rate a regulatory change with human approval — for when an LLM summary turned out wrong
(2026-12-02: the AI Omnibus summary called a relaxed AI-literacy duty a new obligation).

Two steps, so the owner approves the exact text that gets published:
  propose()  — dry run: rate the source's latest document again (one LLM call) and return the
               proposal next to the stored summary. Writes nothing.
  apply()    — store the APPROVED summary/impact/category on the change (no new LLM call, the model
               could answer differently), then withdraw the report the change was published in:
               unlink that report's changes, delete its row and its AI-chat index entry, so the
               pipeline handler can publish a corrected report. The dated S3 files of the withdrawn
               report stay (audit); latest.* is overwritten by the corrected report.
"""

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from aiplatform.agents.regulatory_analyzer import (
    RegulatoryAnalyzerAgent,
    _compute_diff,
)
from aiplatform.agents.regulatory_manual import _validated_rating
from aiplatform.llm import get_llm_provider
from aiplatform.storage.models import Document
from aiplatform.storage.regulatory_models import (
    RegulatoryChange,
    RegulatoryDocument,
    RegulatoryReport,
    RegulatorySource,
)
from aiplatform.storage.s3 import S3Client


async def _latest_change(session: AsyncSession, source_name: str):
    source = await session.scalar(select(RegulatorySource).where(RegulatorySource.name == source_name))
    if source is None:
        raise ValueError(f"unknown source {source_name!r}")
    doc = await session.scalar(select(RegulatoryDocument).where(
        RegulatoryDocument.source_id == source.id, RegulatoryDocument.is_latest.is_(True)))
    change = doc and await session.scalar(
        select(RegulatoryChange).where(RegulatoryChange.new_document_id == doc.id))
    if change is None:
        raise ValueError(f"{source_name!r}: latest document has no change record to re-rate")
    return source, doc, change


def _as_dict(change: RegulatoryChange) -> dict:
    return {"diff_summary": change.diff_summary, "impact_level": change.impact_level, "category": change.category}


async def propose(session: AsyncSession, source_name: str) -> dict:
    source, doc, change = await _latest_change(session, source_name)
    agent, s3, provider = RegulatoryAnalyzerAgent(), S3Client(), get_llm_provider()
    new_text = await agent._load_text(s3, doc)
    if change.previous_document_id is None:
        proposal = (await agent._analyze_new_document(provider, source, new_text) if not source.active
                    else await agent._analyze_initial(provider, source, new_text))
    else:
        previous = await session.get(RegulatoryDocument, change.previous_document_id)
        diff = _compute_diff(await agent._load_text(s3, previous), new_text)
        proposal = await agent._analyze_change(provider, source, diff)
    return {"dry_run": True, "source_name": source_name, "current": _as_dict(change), "proposal": proposal}


async def apply(session: AsyncSession, source_name: str, approved: dict) -> dict:
    checked = _validated_rating(approved or {})

    _, _, change = await _latest_change(session, source_name)
    change.diff_summary, change.impact_level, change.category = (
        checked["diff_summary"], checked["impact_level"], checked["category"])

    withdrawn = None
    if change.report_id is not None:
        report = await session.get(RegulatoryReport, change.report_id)
        await session.execute(update(RegulatoryChange)
                              .where(RegulatoryChange.report_id == report.id).values(report_id=None))
        index = await session.execute(delete(Document).where(Document.source_uri == f"skill://{report.s3_key_json}"))
        await session.delete(report)
        withdrawn = {"report": report.s3_key_json, "index_entries_deleted": index.rowcount}
    await session.flush()
    return {"dry_run": False, "source_name": source_name, "stored": checked, "withdrawn_report": withdrawn}
