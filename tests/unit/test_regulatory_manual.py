"""Regulatory Radar: manual sources, rating of new manual documents, counters, and the AI category."""

import asyncio
import importlib
import sys
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiplatform.agents import regulatory_analyzer, regulatory_collector, regulatory_manual
from aiplatform.agents.regulatory_notifier import manual_source_reminder
from pydantic import SecretStr

# --- category parsing --------------------------------------------------------------------------


def test_ai_category_is_kept():
    # "AI".title() == "Ai" used to turn every AI change into Compliance
    data = regulatory_analyzer._parse_and_validate('{"diff_summary": "x", "impact_level": "high", "category": "AI"}')
    assert data["category"] == "AI"
    assert data["impact_level"] == "High"
    assert regulatory_analyzer._parse_and_validate('{"category": "privacy"}')["category"] == "Privacy"
    assert regulatory_analyzer._parse_and_validate('{"category": "Banking"}')["category"] == "Compliance"


# --- live counters -----------------------------------------------------------------------------

_OWASP_NOV = "OWASP Top 10\nGitHub Stars\n6422\nDownloads\n12,345\nA01 Broken Access Control"
_OWASP_DEC = "OWASP Top 10\nGitHub Stars\n6634\nDownloads\n12,901\nA01 Broken Access Control"


def test_counter_change_alone_is_not_a_change():
    norm = regulatory_collector._normalize_for_hash
    assert norm(_OWASP_NOV) == norm(_OWASP_DEC)
    # a real text change still is
    assert norm(_OWASP_NOV) != norm(_OWASP_DEC.replace("Broken Access Control", "Access Control Failures"))


def _fetched(text, ext="html"):
    return regulatory_collector._FetchedDocument(
        source=None, raw_bytes=b"", text_content=text, content_hash="new", extension=ext)


def test_stored_version_with_old_hash_is_compared_after_normalizing():
    html = f"<html><body>{'<br>'.join(_OWASP_NOV.splitlines())}</body></html>".replace("<br>", "\n")
    s3 = SimpleNamespace(download=AsyncMock(return_value=html.encode()))
    latest = SimpleNamespace(s3_key="regulatory/raw/2026/11/owasp-top-10/x.html")
    new_text = regulatory_collector._extract_html_text(html.replace("6422", "6634"))

    assert asyncio.run(regulatory_collector._same_after_normalizing(s3, latest, _fetched(new_text)))
    changed = new_text.replace("Broken Access Control", "Access Control Failures")
    assert not asyncio.run(regulatory_collector._same_after_normalizing(s3, latest, _fetched(changed)))


def test_pdfs_are_left_to_the_hash():
    s3 = SimpleNamespace(download=AsyncMock())
    latest = SimpleNamespace(s3_key="regulatory/raw/2026/06/nist/x.pdf")
    assert not asyncio.run(regulatory_collector._same_after_normalizing(s3, latest, _fetched("x", "pdf")))
    s3.download.assert_not_called()


# --- excerpt of a new manual document ---------------------------------------------------------


def test_excerpt_takes_the_start_and_the_operative_part():
    recitals = "VERORDNUNG (EU) 2026/1744\n" + "(1) Erwägungsgrund.\n" * 800
    text = recitals + "Artikel 1\nÄnderung der Verordnung (EU) 2024/1689\nArtikel 113 erhält folgende Fassung"
    excerpt = regulatory_analyzer._document_excerpt(text)
    assert excerpt.startswith("VERORDNUNG (EU) 2026/1744")
    assert recitals in excerpt  # all recitals: they explain each amendment
    assert "Artikel 1\nÄnderung der Verordnung (EU) 2024/1689" in excerpt


def test_excerpt_caps_very_long_recitals():
    text = "VERORDNUNG\n" + "(1) Erwägungsgrund.\n" * 10_000 + "Artikel 1\nÄnderung"
    excerpt = regulatory_analyzer._document_excerpt(text)
    assert len(excerpt) <= regulatory_analyzer._NEW_DOC_MAX_CHARS + regulatory_analyzer._NEW_DOC_PART_CHARS + 10
    assert excerpt.endswith("Artikel 1\nÄnderung")


def test_excerpt_without_operative_part_is_the_start():
    assert regulatory_analyzer._document_excerpt("short report") == "short report"


class _AnalyzerSession:
    def __init__(self, doc, source):
        self.doc, self.source, self.added = doc, source, []

    async def scalars(self, _stmt):
        return SimpleNamespace(all=lambda: [self.doc])

    async def get(self, _model, _id):
        return self.source

    async def scalar(self, _stmt):
        return None  # no previous version

    def add(self, obj):
        self.added.append(obj)

    async def flush(self):
        pass


@pytest.mark.parametrize(("active", "expected_method"), [(False, "_analyze_new_document"), (True, "_analyze_initial")])
def test_first_capture_of_manual_source_is_rated_collected_source_is_baseline(monkeypatch, active, expected_method):
    doc = SimpleNamespace(id="d1", source_id="s1", s3_key="k.pdf")
    source = SimpleNamespace(name="EU AI Act Omnibus (2026/1744)", domain="AI", active=active)
    agent = regulatory_analyzer.RegulatoryAnalyzerAgent()
    monkeypatch.setattr(regulatory_analyzer, "get_llm_provider", lambda: object())
    monkeypatch.setattr(regulatory_analyzer, "S3Client", lambda: object())
    monkeypatch.setattr(agent, "_load_text", AsyncMock(return_value="text"))
    rated = {"diff_summary": "s", "impact_level": "High", "category": "AI"}
    calls = {}
    for name in ("_analyze_new_document", "_analyze_initial"):
        calls[name] = AsyncMock(return_value=rated)
        monkeypatch.setattr(agent, name, calls[name])

    result = asyncio.run(agent.run(_AnalyzerSession(doc, source)))

    calls[expected_method].assert_awaited_once()
    assert result.documents_analyzed == 1
    assert (result.changes_recorded, result.initial_captures) == ((1, 0) if not active else (0, 1))


# --- mark_checked ------------------------------------------------------------------------------


def _source(name, active=False, checked=None):
    return SimpleNamespace(id=name, name=name, active=active, last_checked_at=checked)


class _ManualSession:
    def __init__(self, sources, latest=None):
        self.sources, self.latest, self.added, self.executed = sources, latest, [], []
        self._scalar_results = []

    async def scalars(self, _stmt):
        return SimpleNamespace(all=lambda: [s for s in self.sources if not s.active])

    async def scalar(self, _stmt):
        return self._scalar_results.pop(0)

    def add(self, obj):
        self.added.append(obj)

    async def flush(self):
        for obj in self.added:
            if getattr(obj, "id", None) is None:
                obj.id = "new-id"

    async def execute(self, stmt):
        self.executed.append(stmt)


def test_mark_checked_dry_run_changes_nothing():
    gdpr = _source("GDPR")
    result = asyncio.run(regulatory_manual.mark_checked(_ManualSession([gdpr, _source("OWASP", active=True)])))
    assert result == {"dry_run": True, "would_check": ["GDPR"]}
    assert gdpr.last_checked_at is None


def test_mark_checked_sets_the_date_only_for_named_manual_sources():
    gdpr, finma = _source("GDPR"), _source("FINMA Risk Monitor 2025")
    result = asyncio.run(regulatory_manual.mark_checked(_ManualSession([gdpr, finma]), ["GDPR"], dry_run=False))
    assert result["checked"] == ["GDPR"]
    assert gdpr.last_checked_at is not None and finma.last_checked_at is None


def test_mark_checked_rejects_unknown_or_collected_sources():
    result = asyncio.run(regulatory_manual.mark_checked(
        _ManualSession([_source("GDPR"), _source("OWASP Top 10", active=True)]), ["OWASP Top 10"], dry_run=False))
    assert "error" in result


# --- ingest_pdf --------------------------------------------------------------------------------


@pytest.fixture
def pdf_text(monkeypatch):
    monkeypatch.setattr(regulatory_manual, "extract_pdf_text", lambda raw: raw.decode())


def _ingest(session, raw=b"Verordnung 2026/1744", name="EU AI Act Omnibus (2026/1744)", dry_run=True, s3=None):
    return asyncio.run(regulatory_manual.ingest_pdf(session, raw, name, "AI", dry_run=dry_run, s3=s3))


def test_new_source_dry_run_uploads_and_stores_nothing(pdf_text):
    session = _ManualSession([])
    session._scalar_results = [None]  # source lookup
    s3 = SimpleNamespace(upload=AsyncMock())
    result = _ingest(session, s3=s3)
    assert result.outcome == "new_source"
    assert result.s3_key.startswith("regulatory/raw/") and "/eu-ai-act-omnibus-2026-1744/" in result.s3_key
    s3.upload.assert_not_called()
    assert session.added == []


def test_new_source_is_stored_as_manual_with_a_latest_document(pdf_text):
    session = _ManualSession([])
    session._scalar_results = [None]
    s3 = SimpleNamespace(upload=AsyncMock())
    result = _ingest(session, dry_run=False, s3=s3)
    s3.upload.assert_awaited_once()
    source, document = session.added
    assert source.active is False and source.url == "manual://eu-ai-act-omnibus-2026-1744" and source.domain == "AI"
    assert document.is_latest is True and document.s3_key == result.s3_key
    assert source.last_checked_at is not None


def test_same_text_again_is_unchanged_and_only_marks_checked(pdf_text):
    import hashlib
    existing = _source("EU AI Act Omnibus (2026/1744)")
    latest = SimpleNamespace(id="doc1", content_hash=hashlib.sha256(b"Verordnung 2026/1744").hexdigest())
    session = _ManualSession([existing])
    session._scalar_results = [existing, latest]
    s3 = SimpleNamespace(upload=AsyncMock())
    result = _ingest(session, dry_run=False, s3=s3)
    assert result.outcome == "unchanged"
    s3.upload.assert_not_called()
    assert existing.last_checked_at is not None


def test_new_version_replaces_the_latest(pdf_text):
    existing = _source("GDPR")
    latest = SimpleNamespace(id="doc1", content_hash="old")
    session = _ManualSession([existing])
    session._scalar_results = [existing, latest]
    result = _ingest(session, name="GDPR", dry_run=False, s3=SimpleNamespace(upload=AsyncMock()))
    assert result.outcome == "new_version"
    assert len(session.executed) == 1  # is_latest=False on the old version
    assert session.added[0].is_latest is True


def test_collected_sources_and_bad_domains_are_rejected(pdf_text):
    session = _ManualSession([])
    session._scalar_results = [_source("OWASP Top 10", active=True)]
    with pytest.raises(ValueError, match="automatically collected"):
        _ingest(session, name="OWASP Top 10")
    with pytest.raises(ValueError, match="domain"):
        asyncio.run(regulatory_manual.ingest_pdf(_ManualSession([]), b"x", "X", "Finance"))


# --- reminder in the monthly mail --------------------------------------------------------------


def test_reminder_marks_never_checked_and_overdue_sources():
    now = datetime(2026, 12, 2, tzinfo=UTC)
    lines = manual_source_reminder(
        [("GDPR", now - timedelta(days=10)), ("EU AI Act", None), ("FINMA Risk Monitor 2025", now - timedelta(days=120))],
        now,
    )
    text = "\n".join(lines)
    assert "  GDPR: last checked 2026-11-22 (10 days ago)" in text
    assert "[DUE] EU AI Act: never checked" in text
    assert "[DUE] FINMA Risk Monitor 2025: last checked" in text
    assert "2 source(s) due" in text


def test_no_due_line_when_everything_is_recent():
    now = datetime(2026, 12, 2, tzinfo=UTC)
    assert not any("due:" in line for line in manual_source_reminder([("GDPR", now)], now))


# --- Lambda actions ----------------------------------------------------------------------------


@pytest.fixture
def reg_handler():
    sys.modules.pop("apps.regulatory_pipeline.lambda_handler", None)
    module = importlib.import_module("apps.regulatory_pipeline.lambda_handler")
    yield module
    sys.modules.pop("apps.regulatory_pipeline.lambda_handler", None)


def test_manual_check_is_a_dry_run_unless_explicitly_false(reg_handler, monkeypatch):
    seen = []

    async def fake(names, dry_run):
        seen.append(dry_run)
        return {"dry_run": dry_run}

    monkeypatch.setattr(reg_handler, "_manual_check", fake)
    reg_handler.handler({"action": "manual_check"}, None)
    reg_handler.handler({"action": "manual_check", "dry_run": "false"}, None)
    reg_handler.handler({"action": "manual_check", "dry_run": False}, None)
    assert seen == [True, True, False]


@pytest.mark.parametrize("s3_key", ["regulatory/raw/2026/06/gdpr/x.pdf", "regulatory/manual-inbox/x.html", "../x.pdf"])
def test_manual_ingest_only_reads_pdfs_from_the_inbox(reg_handler, monkeypatch, s3_key):
    monkeypatch.setattr(reg_handler, "S3Client", lambda: pytest.fail("must not touch S3"))
    result = reg_handler.handler(
        {"action": "manual_ingest", "s3_key": s3_key, "source_name": "X", "domain": "AI"}, None)
    assert result["status"] == "error"


def test_manual_ingest_requires_all_fields(reg_handler):
    result = reg_handler.handler({"action": "manual_ingest", "s3_key": "regulatory/manual-inbox/x.pdf"}, None)
    assert result["status"] == "error" and "source_name" in result["error"]


# --- noise: moved page title, analyzer guard ---------------------------------------------------


def test_page_title_is_not_part_of_the_compared_text():
    # OWASP: the <title> line moved between top and bottom of the extracted text (Oct and Dec 2026)
    head = "<html><head><title>OWASP Top 10 | OWASP Foundation</title></head>"
    a = regulatory_collector._extract_html_text(f"{head}<body>OWASP Top 10\nA01</body></html>")
    b = regulatory_collector._extract_html_text(f"<html><body>OWASP Top 10\nA01</body>{head}</html>")
    assert a == b
    assert "OWASP Foundation" not in a


class _NoiseSession(_AnalyzerSession):
    def __init__(self, doc, source, previous):
        super().__init__(doc, source)
        self.previous = previous

    async def scalar(self, _stmt):
        return self.previous


def test_analyzer_restores_the_previous_version_when_only_noise_changed(monkeypatch):
    doc = SimpleNamespace(id="new", source_id="s1", s3_key="new.html", is_latest=True)
    previous = SimpleNamespace(id="old", source_id="s1", s3_key="old.html", is_latest=False)
    source = SimpleNamespace(name="OWASP Top 10", domain="Cybersecurity", active=True)
    agent = regulatory_analyzer.RegulatoryAnalyzerAgent()
    monkeypatch.setattr(regulatory_analyzer, "get_llm_provider", lambda: object())
    monkeypatch.setattr(regulatory_analyzer, "S3Client", lambda: object())
    texts = {"new.html": _OWASP_DEC, "old.html": _OWASP_NOV}
    monkeypatch.setattr(agent, "_load_text", AsyncMock(side_effect=lambda s3, d: texts[d.s3_key]))
    change = AsyncMock()
    monkeypatch.setattr(agent, "_analyze_change", change)
    session = _NoiseSession(doc, source, previous)

    result = asyncio.run(agent.run(session))

    change.assert_not_called()
    assert (doc.is_latest, previous.is_latest) == (False, True)
    assert result.skipped_noise == 1 and result.llm_calls == 0 and session.added == []


def test_ingest_result_does_not_overwrite_the_handler_status():
    result = regulatory_manual.IngestResult(True, "X", "new_source", 1, "h").as_dict()
    assert "status" not in result and result["outcome"] == "new_source"


# --- reanalyze ---------------------------------------------------------------------------------

from aiplatform.agents import regulatory_reanalyze  # noqa: E402


class _ReanalyzeSession:
    def __init__(self, source, doc, change, report):
        self.results = [source, doc, change]
        self.report, self.executed, self.deleted = report, [], []

    async def scalar(self, _stmt):
        return self.results.pop(0)

    async def get(self, _model, _id):
        return self.report

    async def execute(self, stmt):
        self.executed.append(str(stmt))
        return SimpleNamespace(rowcount=1)

    async def delete(self, obj):
        self.deleted.append(obj)

    async def flush(self):
        pass


def _reanalyze_fixture():
    source = SimpleNamespace(id="s1", name="EU AI Act Omnibus (2026/1744)", active=False)
    doc = SimpleNamespace(id="d1")
    change = SimpleNamespace(diff_summary="wrong", impact_level="High", category="AI",
                             report_id="r1", previous_document_id=None)
    report = SimpleNamespace(id="r1", s3_key_json="regulatory/reports/2026/12/regulatory_x.json")
    return _ReanalyzeSession(source, doc, change, report), change, report


APPROVED = {"diff_summary": "Relaxes the AI literacy duty and postpones high-risk deadlines.",
            "impact_level": "High", "category": "AI"}


def test_apply_stores_the_approved_text_and_withdraws_the_report():
    session, change, report = _reanalyze_fixture()
    result = asyncio.run(regulatory_reanalyze.apply(session, "EU AI Act Omnibus (2026/1744)", APPROVED))
    assert change.diff_summary == APPROVED["diff_summary"]
    assert session.deleted == [report]
    assert any("UPDATE regulatory_changes" in s for s in session.executed)  # unlink the report's changes
    assert any("DELETE FROM documents" in s for s in session.executed)      # its AI-chat index entry
    assert result["withdrawn_report"]["report"] == report.s3_key_json


@pytest.mark.parametrize("approved", [{}, {**APPROVED, "impact_level": "Critical"}, {**APPROVED, "diff_summary": " "}])
def test_apply_rejects_incomplete_or_invalid_approval(approved):
    session, change, _ = _reanalyze_fixture()
    with pytest.raises(ValueError):
        asyncio.run(regulatory_reanalyze.apply(session, "EU AI Act Omnibus (2026/1744)", approved))
    assert change.diff_summary == "wrong"


def test_reanalyze_real_run_needs_an_approval(reg_handler, monkeypatch):
    monkeypatch.setattr(reg_handler, "_reanalyze", lambda *a: pytest.fail("must not run"))
    result = reg_handler.handler({"action": "reanalyze", "source_name": "X", "dry_run": False}, None)
    assert result["status"] == "error" and "approved" in result["error"]


def test_reanalyze_defaults_to_a_proposal(reg_handler, monkeypatch):
    seen = []

    async def fake(name, approved, dry_run):
        seen.append(dry_run)
        return {"dry_run": dry_run}

    monkeypatch.setattr(reg_handler, "_reanalyze", fake)
    reg_handler.handler({"action": "reanalyze", "source_name": "X"}, None)
    assert seen == [True]


def test_new_manual_documents_use_the_stronger_model(monkeypatch):
    monkeypatch.setattr(regulatory_analyzer.settings, "llm_provider", "openai")
    monkeypatch.setattr(regulatory_analyzer.settings, "regulatory_new_document_model", "gpt-6.1-terra")
    # CI has no OPENAI_API_KEY; the client refuses to build without one
    monkeypatch.setattr(regulatory_analyzer.settings, "openai_api_key", SecretStr("sk-test-openai"))
    default = object()
    provider = regulatory_analyzer._new_document_provider(default)
    assert provider is not default and provider.default_chat_model == "gpt-6.1-terra"
    monkeypatch.setattr(regulatory_analyzer.settings, "regulatory_new_document_model", "")
    assert regulatory_analyzer._new_document_provider(default) is default


def test_ingest_with_an_approved_rating_stores_the_change_record(pdf_text):
    session = _ManualSession([])
    session._scalar_results = [None]
    asyncio.run(regulatory_manual.ingest_pdf(
        session, b"Risikomonitor 2026", "FINMA Risk Monitor 2026", "Compliance",
        dry_run=False, s3=SimpleNamespace(upload=AsyncMock()), approved=APPROVED))
    source, document, change = session.added
    assert change.new_document_id == document.id and change.previous_document_id is None
    assert (change.diff_summary, change.impact_level, change.category) == (
        APPROVED["diff_summary"], "High", "AI")


def test_ingest_rejects_an_invalid_approval_before_touching_anything(pdf_text):
    session = _ManualSession([])
    with pytest.raises(ValueError):
        asyncio.run(regulatory_manual.ingest_pdf(session, b"x", "X", "AI", dry_run=False, approved={"impact_level": "High"}))
    assert session.added == []
