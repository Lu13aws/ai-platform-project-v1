"""
Regulatory Radar Pipeline Lambda handler.

Runs the full Regulatory Radar pipeline in sequence:
  1. RegulatoryCollectorAgent  — download sources, hash-check, save new versions to S3
  2. RegulatoryAnalyzerAgent   — diff previous vs new version, LLM impact analysis
  3. RegulatoryReporterAgent   — generate JSON + HTML report, upload to S3
  4. ReportIndexerAgent        — index report into vector store (AI Chat)
  5. RegulatoryNotifierAgent   — send run summary via SNS email

Each agent runs in its own DB session so failures in later phases
do not roll back earlier committed data.

Triggered by EventBridge monthly schedule (1st of month, 07:00 UTC).

Manual sources (aiplatform/agents/regulatory_manual.py), direct invoke, dry run unless "dry_run": false:
  {"action": "manual_check"[, "sources": [names]]}  — checked by hand, no new version: set last_checked_at
  {"action": "manual_ingest", "s3_key": "regulatory/manual-inbox/<file>.pdf",
   "source_name": "...", "domain": "AI|Privacy|Cybersecurity|Compliance"}
                                                      — store a hand-downloaded PDF as the latest version;
                                                        optional "approved": {...} stores that rating too
  {"action": "reanalyze", "source_name": "..."}        — dry run: propose a new rating (one LLM call)
  {"action": "reanalyze", "source_name": "...", "approved": {diff_summary, impact_level, category},
   "dry_run": false}                                   — store the approved rating, publish a corrected report
"""

import asyncio
import json
import traceback

from aiplatform.agents import regulatory_manual, regulatory_reanalyze
from aiplatform.agents.regulatory_analyzer import RegulatoryAnalyzerAgent
from aiplatform.agents.regulatory_collector import RegulatoryCollectorAgent
from aiplatform.agents.regulatory_notifier import RegulatoryNotifierAgent
from aiplatform.agents.regulatory_reporter import RegulatoryReporterAgent
from aiplatform.agents.report_indexer import ReportIndexerAgent
from aiplatform.smoke import handle_smoke_test
from aiplatform.storage.database import engine, get_async_session
from aiplatform.storage.s3 import S3Client


async def _report_index_notify(results: dict) -> None:
    print("[pipeline] phase 3/3 — reporter")
    report_result = None
    async with get_async_session() as session:
        report_result = await RegulatoryReporterAgent().run(session)
    results["reporter"] = str(report_result)
    print(f"[pipeline] reporter done: {results['reporter']}")

    print("[pipeline] phase 4 — index report")
    index_result = await ReportIndexerAgent().index_report(
        "regulatory", report_result.json_s3_uri if report_result else ""
    )
    results["indexer"] = index_result
    print(f"[pipeline] indexer done: {index_result}")

    print("[pipeline] phase 5 — notify")
    RegulatoryNotifierAgent().run(results, report_result=report_result)


async def _reanalyze(source_name: str, approved: dict | None, dry_run: bool) -> dict:
    try:
        async with get_async_session() as session:
            if dry_run:
                return await regulatory_reanalyze.propose(session, source_name)
            applied = await regulatory_reanalyze.apply(session, source_name, approved or {})
        results: dict = {"reanalyze": applied}
        await _report_index_notify(results)  # publish the corrected report
        return results
    finally:
        await engine.dispose()


async def _run_pipeline() -> dict:
    results: dict[str, str] = {}
    try:
        print("[pipeline] phase 1/3 — collector")
        async with get_async_session() as session:
            collector_result = await RegulatoryCollectorAgent().run(session)
        results["collector"] = str(collector_result)
        print(f"[pipeline] collector done: {results['collector']}")

        print("[pipeline] phase 2/3 — analyzer")
        async with get_async_session() as session:
            analyzer_result = await RegulatoryAnalyzerAgent().run(session)
        results["analyzer"] = str(analyzer_result)
        print(f"[pipeline] analyzer done: {results['analyzer']}")

        await _report_index_notify(results)
        return results
    finally:
        # Dispose inside same event loop — prevents "Future attached to different loop"
        # on warm-container reuse where asyncpg connections are loop-bound.
        await engine.dispose()


async def _manual_check(names: list[str] | None, dry_run: bool) -> dict:
    try:
        async with get_async_session() as session:
            return await regulatory_manual.mark_checked(session, names, dry_run=dry_run)
    finally:
        await engine.dispose()


async def _manual_ingest(s3_key: str, source_name: str, domain: str, dry_run: bool, approved: dict | None = None) -> dict:
    if not s3_key.startswith(regulatory_manual.INBOX_PREFIX) or not s3_key.lower().endswith(".pdf"):
        return {"dry_run": dry_run, "error": f"s3_key must be a .pdf under {regulatory_manual.INBOX_PREFIX}"}
    try:
        s3 = S3Client()
        raw = await s3.download(s3_key)
        async with get_async_session() as session:
            result = await regulatory_manual.ingest_pdf(
                session, raw, source_name, domain, dry_run=dry_run, s3=s3, approved=approved)
        return result.as_dict()
    finally:
        await engine.dispose()


def handler(event, context):
    smoke = handle_smoke_test(event, "regulatory-pipeline")
    if smoke is not None:
        return smoke
    # anything but an explicit false stays a dry run
    dry_run = event.get("dry_run") is not False
    if event.get("action") == "manual_check":
        result = asyncio.run(_manual_check(event.get("sources"), dry_run))
        return {"status": "error" if "error" in result else "ok", **result}
    if event.get("action") == "reanalyze":
        if not event.get("source_name"):
            return {"status": "error", "error": "missing: ['source_name']"}
        if not dry_run and not event.get("approved"):
            return {"status": "error", "error": "a real run needs 'approved' (from the dry run's proposal)"}
        try:
            return {"status": "ok", **asyncio.run(_reanalyze(event["source_name"], event.get("approved"), dry_run))}
        except ValueError as exc:
            return {"status": "error", "error": str(exc)}
    if event.get("action") == "manual_ingest":
        missing = [k for k in ("s3_key", "source_name", "domain") if not event.get(k)]
        if missing:
            return {"status": "error", "error": f"missing: {missing}"}
        try:
            result = asyncio.run(_manual_ingest(
                event["s3_key"], event["source_name"], event["domain"], dry_run, event.get("approved")))
        except ValueError as exc:
            return {"status": "error", "error": str(exc)}
        return {"status": "error" if "error" in result else "ok", **result}
    try:
        results = asyncio.run(_run_pipeline())
        return {
            "statusCode": 200,
            "body": json.dumps({"status": "ok", "results": results}),
        }
    except Exception as exc:
        error_detail = traceback.format_exc()
        print(f"[pipeline] FAILED: {exc}\n{error_detail}")
        return {
            "statusCode": 500,
            "body": json.dumps({"status": "error", "error": str(exc)}),
        }


if __name__ == "__main__":
    # Local trigger: uv run python -m apps.regulatory_pipeline.lambda_handler
    asyncio.run(_run_pipeline())
