#!/usr/bin/env python3
"""
Ingest a hand-downloaded regulatory PDF into a LOCAL database (aiplatform/agents/regulatory_manual.py).

Production (database in a private VPC) uses the regulatory Lambda instead:
    aws s3 cp <file>.pdf s3://<bucket>/regulatory/manual-inbox/<file>.pdf
    invoke ai-platform-regulatory-pipeline with
      {"action": "manual_ingest", "s3_key": "regulatory/manual-inbox/<file>.pdf",
       "source_name": "...", "domain": "AI"}                       (dry run)
    and again with "dry_run": false.

Usage:
    uv run python scripts/ingest_regulatory_pdf.py <pdf_path> <source_name> <domain> [--execute]

    domain must be one of: AI | Privacy | Cybersecurity | Compliance
    Without --execute this is a dry run.
"""

import asyncio
import sys
from pathlib import Path

from aiplatform.agents.regulatory_manual import VALID_DOMAINS, ingest_pdf
from aiplatform.storage.database import get_async_session


async def main(pdf_path: Path, source_name: str, domain: str, execute: bool) -> None:
    async with get_async_session() as session:
        result = await ingest_pdf(session, pdf_path.read_bytes(), source_name, domain, dry_run=not execute)
    print(result.as_dict())
    if result.outcome != "unchanged" and execute:
        print("Next: run the pipeline so the analyzer rates it: uv run python -m apps.regulatory_pipeline.lambda_handler")


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if a != "--execute"]
    if len(args) != 3 or args[2] not in VALID_DOMAINS or not args[0].lower().endswith(".pdf"):
        print(__doc__)
        sys.exit(1)
    path = Path(args[0])
    if not path.exists():
        sys.exit(f"Error: file not found: {path}")
    asyncio.run(main(path, args[1], args[2], "--execute" in sys.argv))
