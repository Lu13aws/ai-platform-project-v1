"""
Manual regulatory sources — documents the collector cannot fetch (EUR-Lex blocks automated access,
FINMA publishes a new annual PDF under a new URL).

Two operations, used by the regulatory Lambda (the database sits in a private VPC) and by
scripts/ingest_regulatory_pdf.py:

  mark_checked()  — the owner checked the sources by hand and found no new version:
                    only last_checked_at is set, so the report stops showing "—".
  ingest_pdf()    — a new document or version was downloaded by hand and uploaded to
                    s3://<bucket>/regulatory/manual-inbox/. It is stored like a collected version
                    (regulatory/raw/YYYY/MM/<slug>/<hash>.pdf, RegulatoryDocument is_latest=True)
                    and the analyzer rates it on the next pipeline run.

Both default to a dry run. Manual sources are RegulatorySource rows with active=False.
"""

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from io import BytesIO

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from aiplatform.storage.regulatory_models import (
    RegulatoryChange,
    RegulatoryDocument,
    RegulatorySource,
)
from aiplatform.storage.s3 import S3Client

INBOX_PREFIX = "regulatory/manual-inbox/"
VALID_DOMAINS = {"AI", "Privacy", "Cybersecurity", "Compliance"}


def extract_pdf_text(raw: bytes) -> str:
    import pdfplumber

    pages = []
    with pdfplumber.open(BytesIO(raw)) as pdf:
        for page in pdf.pages:
            text = page.extract_text(x_tolerance=2, y_tolerance=3) or ""
            if text.strip():
                pages.append(text)
    return "\n\n".join(pages)


def slugify(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


async def mark_checked(session: AsyncSession, names: list[str] | None = None, dry_run: bool = True) -> dict:
    """Set last_checked_at on manual sources (all of them, or the ones named)."""
    sources = (await session.scalars(
        select(RegulatorySource).where(RegulatorySource.active.is_(False)).order_by(RegulatorySource.name)
    )).all()
    if names:
        unknown = sorted(set(names) - {s.name for s in sources})
        if unknown:
            return {"dry_run": dry_run, "error": f"not a manual source: {unknown}",
                    "manual_sources": [s.name for s in sources]}
        sources = [s for s in sources if s.name in names]

    if not dry_run:
        now = datetime.now(UTC)
        for s in sources:
            s.last_checked_at = now
    return {"dry_run": dry_run, "checked" if not dry_run else "would_check": [s.name for s in sources]}


@dataclass
class IngestResult:
    dry_run: bool
    source_name: str
    outcome: str           # new_source | new_version | unchanged
    text_chars: int
    content_hash: str
    s3_key: str | None = None

    def as_dict(self) -> dict:
        return self.__dict__.copy()


async def ingest_pdf(
    session: AsyncSession,
    raw: bytes,
    source_name: str,
    domain: str,
    dry_run: bool = True,
    s3: S3Client | None = None,
    approved: dict | None = None,
) -> IngestResult:
    """Store a hand-downloaded PDF as the latest version of a manual source.

    approved: an owner-approved rating {diff_summary, impact_level, category}. It is stored as the
    change record right away, so the analyzer does not rate the document again (the model could
    answer differently from the text the owner approved).
    """
    if domain not in VALID_DOMAINS:
        raise ValueError(f"domain must be one of {sorted(VALID_DOMAINS)}, got {domain!r}")
    rating = _validated_rating(approved) if approved else None
    text = extract_pdf_text(raw)
    if not text.strip():
        raise ValueError("no text extracted - a scanned PDF without OCR?")
    content_hash = hashlib.sha256(text.encode()).hexdigest()
    slug = slugify(source_name)

    source = await session.scalar(select(RegulatorySource).where(RegulatorySource.name == source_name))
    if source is not None and source.active:
        raise ValueError(f"{source_name!r} is an automatically collected source, not a manual one")
    latest = None
    if source is not None:
        latest = await session.scalar(select(RegulatoryDocument).where(
            RegulatoryDocument.source_id == source.id, RegulatoryDocument.is_latest.is_(True)))

    if latest is not None and latest.content_hash == content_hash:
        if not dry_run:
            source.last_checked_at = datetime.now(UTC)
        return IngestResult(dry_run, source_name, "unchanged", len(text), content_hash)

    now = datetime.now(UTC)
    s3_key = f"regulatory/raw/{now.year}/{now.month:02d}/{slug}/{content_hash[:12]}.pdf"
    outcome = "new_source" if source is None else "new_version"
    if dry_run:
        return IngestResult(dry_run, source_name, outcome, len(text), content_hash, s3_key)

    await (s3 or S3Client()).upload(s3_key, raw, "application/pdf")
    if source is None:
        source = RegulatorySource(name=source_name, url=f"manual://{slug}", source_type="pdf",
                                  domain=domain, active=False, created_at=now)
        session.add(source)
        await session.flush()
    if latest is not None:
        await session.execute(update(RegulatoryDocument)
                              .where(RegulatoryDocument.id == latest.id).values(is_latest=False))
    document = RegulatoryDocument(source_id=source.id, content_hash=content_hash, s3_key=s3_key,
                                  text_length=len(text), is_latest=True, fetched_at=now)
    session.add(document)
    if rating:
        await session.flush()  # document.id
        session.add(RegulatoryChange(source_id=source.id, previous_document_id=latest.id if latest else None,
                                     new_document_id=document.id, detected_at=now, **rating))
    source.last_checked_at = now
    return IngestResult(dry_run, source_name, outcome, len(text), content_hash, s3_key)


def _validated_rating(approved: dict) -> dict:
    from aiplatform.agents.regulatory_analyzer import _parse_and_validate
    missing = {"diff_summary", "impact_level", "category"} - set(approved)
    if missing:
        raise ValueError(f"approved needs {sorted(missing)}")
    rating = _parse_and_validate(json.dumps(approved))  # same validation as LLM output
    if rating["impact_level"].lower() != str(approved["impact_level"]).lower() or not rating["diff_summary"].strip():
        raise ValueError(f"invalid approved values: {approved}")
    return rating
