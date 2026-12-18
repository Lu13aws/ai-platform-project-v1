"""
Synthesis Pipeline Lambda handler (Phase 7). Internal outputs only; nothing goes to a public path.

Monthly (EventBridge, 2nd of the month 09:00 UTC) for the previous month:
  1. digest     - per company, both radars' records of the month (no LLM)
                  -> s3://.../synthesis/digest/YYYY/MM/digest_YYYYMM.json + .html
  2. synthesis  - SynthesisAgent: generator + rules + verifier on the other provider (max 2 LLM calls)
                  -> s3://.../synthesis/drafts/YYYY/MM/synthesis_YYYYMM.json  (owner reviews it)

Mail (SNS, same topic as the other pipelines): after every synthesis run, and whenever a run fails.
"notify": false switches it off for a manual test.

Direct invoke:
  {"action": "digest",     "month": "2026-11"}   digest only, no LLM call
  {"action": "synthesize", "month": "2026-11"}   digest + synthesis draft
  "month" defaults to the previous month; "upload": false returns the result without writing to S3.
"""

import asyncio
import json
import traceback
from datetime import UTC, datetime

from aiplatform.agents import synthesis_notifier
from aiplatform.agents.synthesis_agent import run_synthesis
from aiplatform.agents.synthesis_digest import previous_month, run_digest
from aiplatform.smoke import handle_smoke_test
from aiplatform.storage.database import engine, get_async_session


def _summary(digest: dict, report: dict | None) -> dict:
    out = {"month": digest["period"]["month"], "digest": digest["coverage"], "digest_s3": digest.get("s3_keys")}
    if report is not None:
        out["synthesis"] = {
            "insights": len(report["insights"]),
            "withheld": report["withheld_count"],
            "empty_reason": report["empty_reason"],
            "llm_calls": report["run"]["llm_calls"],
            "draft_s3": report.get("s3_key"),
        }
    return out


async def _run(month: str, synthesize: bool, upload: bool, notify: bool) -> dict:
    try:
        async with get_async_session() as session:
            digest = await run_digest(session, month, upload=upload)
        print(f"[synthesis] digest {month}: {json.dumps(digest['coverage'])}")
        report = await run_synthesis(digest, upload=upload) if synthesize else None
        if report is not None:
            print(f"[synthesis] draft {month}: {len(report['insights'])} insights, "
                  f"{report['withheld_count']} withheld, {report['run']['llm_calls']} LLM calls")
            if notify:
                try:
                    synthesis_notifier.notify(*synthesis_notifier.success_message(digest, report))
                except Exception as exc:  # the draft is written; a mail problem is not a failed run
                    print(f"[synthesis] mail not built: {type(exc).__name__}: {exc}")
        return _summary(digest, report)
    finally:
        await engine.dispose()


def handler(event, context):
    smoke = handle_smoke_test(event, "synthesis-pipeline")
    if smoke is not None:
        return smoke
    event = event if isinstance(event, dict) else {}
    action = event.get("action", "synthesize")  # EventBridge events carry no action
    if action not in ("digest", "synthesize"):
        return {"status": "error", "error": f"unknown action {action!r}"}
    month = event.get("month") or previous_month(datetime.now(UTC).date())
    try:
        datetime.strptime(month, "%Y-%m")
    except ValueError:
        return {"status": "error", "error": f"month must be YYYY-MM, got {month!r}"}
    notify = event.get("notify") is not False
    try:
        result = asyncio.run(_run(month, synthesize=action == "synthesize",
                                  upload=event.get("upload") is not False, notify=notify))
        return {"status": "ok", **result}
    except Exception as exc:
        print(f"[synthesis] FAILED: {exc}\n{traceback.format_exc()}")
        if notify:
            synthesis_notifier.notify(*synthesis_notifier.failure_message(
                month, action, f"{type(exc).__name__}: {exc}"))
        return {"status": "error", "error": str(exc)}
