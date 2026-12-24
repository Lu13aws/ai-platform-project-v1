"""NIST CSF 1.1 → 2.0 in the public demo. Needs the Docker DB; download, PDF and LLM are faked."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from aiplatform.settings import settings
from aiplatform.storage.models import Chunk, Document
from apps.rag_demo.services import demo_documents, ingest_service
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

TEXT = "The NIST Cybersecurity\nFramework (CSF) 2.0 has six Functions: GOVERN, IDENTIFY, PROTECT and more."


@pytest.fixture
async def session():
    engine = create_async_engine(settings.database_url)
    async with AsyncSession(engine) as s:
        for name in ("nist_csf_v1.1.pdf", "aws_well_architected.pdf"):
            s.add(Document(source_uri=f"C:\\Users\\x\\{name}", content_hash=str(uuid4()), title=name,
                           mime_type="application/pdf", app_name="rag_demo"))
        await s.flush()
        yield s
        await s.rollback()
    await engine.dispose()


@pytest.fixture
def fakes(monkeypatch, mock_llm_provider):
    client = MagicMock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=None)
    client.get = AsyncMock(return_value=SimpleNamespace(content=b"pdf", raise_for_status=lambda: None))
    monkeypatch.setattr(demo_documents.httpx, "AsyncClient", lambda **_: client)
    monkeypatch.setattr(demo_documents, "_extract_pdf_text", lambda _raw: TEXT)
    monkeypatch.setattr(ingest_service, "get_llm_provider", lambda: mock_llm_provider)


async def _uris(session):
    return set(await session.scalars(select(Document.source_uri).where(Document.app_name == "rag_demo")))


async def test_replaces_only_the_old_framework_and_can_run_again(session, fakes):
    first = await demo_documents.replace_nist_csf(session)
    assert first["chunks_created"] >= 1 and first["old_versions_removed"] == 1
    uris = await _uris(session)
    assert demo_documents.CSF_URL in uris and "C:\\Users\\x\\aws_well_architected.pdf" in uris
    assert not any(u.endswith("nist_csf_v1.1.pdf") for u in uris)

    second = await demo_documents.replace_nist_csf(session)
    assert second == {"chunks_created": 0, "skipped": True, "old_versions_removed": 0}
    assert await session.scalar(select(func.count()).select_from(Chunk).join(Document).where(
        Document.source_uri == demo_documents.CSF_URL)) == first["chunks_created"]


async def test_wrong_download_changes_nothing(session, fakes, monkeypatch):
    monkeypatch.setattr(demo_documents, "_extract_pdf_text", lambda _raw: "Page not found")
    before = await _uris(session)
    with pytest.raises(ValueError, match="nothing was changed"):
        await demo_documents.replace_nist_csf(session)
    assert await _uris(session) == before
