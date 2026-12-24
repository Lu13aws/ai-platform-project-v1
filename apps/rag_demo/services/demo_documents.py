"""Keeps the public demo on the current NIST Cybersecurity Framework.

The demo database sits in a private network, so the exchange runs inside the Lambda
({"action": "run"}), not from a laptop. Version 1.1 names five core functions, 2.0 added Govern.
"""

import re

import httpx
from aiplatform.agents.regulatory_collector import _extract_pdf_text
from aiplatform.ingestion.base import LoadedDocument
from aiplatform.storage.models import Document
from apps.rag_demo.services.ingest_service import IngestService
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

CSF_URL = "https://nvlpubs.nist.gov/nistpubs/CSWP/NIST.CSWP.29.pdf"
_APP_NAME = "rag_demo"
_OLD_FILE = "nist_csf_v1.1.pdf"


async def replace_nist_csf(session: AsyncSession) -> dict:
    """Store CSF 2.0, then remove 1.1. The caller owns the transaction."""
    async with httpx.AsyncClient(timeout=20, follow_redirects=True) as client:
        response = await client.get(CSF_URL, headers={"User-Agent": "ai-platform-seed/1.0"})
        response.raise_for_status()

    text = _extract_pdf_text(response.content)
    if "(CSF)2.0" not in re.sub(r"\s", "", text):  # PDF extraction may break lines anywhere
        raise ValueError("The download is not the text of NIST CSF 2.0; nothing was changed")

    stored = await IngestService(session, _APP_NAME).ingest_loaded(
        LoadedDocument(content=text, source_uri=CSF_URL, mime_type="application/pdf", metadata={}),
        source_uri=CSF_URL,
        title="NIST Cybersecurity Framework 2.0",
        metadata={"category": "security", "source": "nist.gov", "year": 2024},
    )
    if await session.scalar(select(Document.id).where(Document.source_uri == CSF_URL)) is None:
        raise ValueError("NIST CSF 2.0 was not stored; version 1.1 stays")
    removed = await session.execute(
        delete(Document).where(
            Document.app_name == _APP_NAME, Document.source_uri.endswith(_OLD_FILE, autoescape=True)
        )
    )
    return {"chunks_created": stored.chunks_created, "skipped": stored.skipped, "old_versions_removed": removed.rowcount}
