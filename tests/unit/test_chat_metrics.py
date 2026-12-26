"""Chat measurements: what is saved, what never is, and that saving cannot break an answer."""

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from aiplatform import chat_metrics
from aiplatform.chat_metrics import AI_CHAT, ChatMetrics, count_cited_sources, measure_chat_request
from aiplatform.llm.base import LLMProvider, LLMProviderName, LLMResponse
from aiplatform.retrieval.vector_store import SearchResult
from aiplatform.storage.usage_models import ChatRequestMetric
from apps.knowledge_platform.services import chat_service
from apps.knowledge_platform.services.chat_service import ChatService
from apps.rag_demo.api.schemas import QueryRequest

NEWEST = datetime(2026, 12, 21, tzinfo=UTC)
SECRET = "geheime Frage"


class _Sessions:
    """Stands in for AsyncSessionLocal and collects the saved rows."""

    def __init__(self, fail: bool = False) -> None:
        self.rows: list[ChatRequestMetric] = []
        self.fail = fail

    def __call__(self):
        session = MagicMock()
        session.__aenter__ = AsyncMock(return_value=session)
        session.__aexit__ = AsyncMock(return_value=False)
        session.begin.return_value.__aenter__ = AsyncMock(side_effect=OSError("db down") if self.fail else None)
        session.begin.return_value.__aexit__ = AsyncMock(return_value=False)
        session.add = self.rows.append
        return session


@pytest.fixture
def sessions(monkeypatch):
    fake = _Sessions()
    monkeypatch.setattr(chat_metrics, "AsyncSessionLocal", fake)
    return fake


def _hit(score=None, dated_at=None) -> SearchResult:
    return SearchResult(uuid4(), uuid4(), "content", score, "https://example.com", {}, dated_at=dated_at)


async def _ask(replies, facts=(), hits=()):
    provider = MagicMock(spec=LLMProvider)
    provider.default_chat_model = "gpt-test"
    provider.complete = AsyncMock(side_effect=[
        r if isinstance(r, Exception)
        else LLMResponse(content=r, model="gpt-test", input_tokens=10, output_tokens=5, provider=LLMProviderName.OPENAI)
        for r in replies
    ])
    with patch.object(chat_service, "chat_provider", return_value=provider), \
         patch.object(chat_service, "load_facts", AsyncMock(return_value=list(facts))), \
         patch.object(ChatService, "_search", AsyncMock(return_value=list(hits))):
        async with measure_chat_request(AI_CHAT) as metrics:
            return await ChatService(MagicMock(), metrics=metrics).query(QueryRequest(question=SECRET))


@pytest.mark.parametrize(("answer", "expected"), [
    ("A [1] and B [2], again [1].", 2), ("Both [1, 2].", 2), ("Invented [7].", 0), ("No label.", 0), ("[0] [x]", 0),
])
def test_only_existing_sources_count_as_cited(answer, expected):
    assert count_cited_sources(answer, 3) == expected


async def test_an_answer_from_the_tables_is_measured(sessions):
    await _ask(['{"source": "news"}', "News [1]."], facts=[_hit(), _hit(dated_at=NEWEST)])
    row = sessions.rows[0]
    assert (row.app, row.status, row.source, row.model) == (AI_CHAT, "answered", "news", "gpt-test")
    assert (row.input_tokens, row.output_tokens) == (20, 10)  # planning and answer
    assert (row.hit_count, row.cited_count, row.top_score, row.newest_source_at) == (2, 1, None, NEWEST)
    assert row.duration_ms >= 0


async def test_an_answer_from_documents_keeps_the_best_score(sessions):
    # Planned as news, but the tables had nothing: the documents answered.
    await _ask(['{"source": "news"}', "Yes [1]."], hits=[_hit(0.6), _hit(0.8)])
    assert (sessions.rows[0].source, sessions.rows[0].top_score) == ("documents", 0.8)


async def test_a_question_without_hits_is_not_an_answer(sessions):
    await _ask(['{"source": "documents"}'])
    row = sessions.rows[0]
    assert (row.status, row.hit_count, row.cited_count, row.input_tokens) == ("no_hits", 0, None, 10)


async def test_an_error_is_saved_with_the_tokens_used_so_far_and_raised(sessions):
    with pytest.raises(RuntimeError):
        await _ask(['{"source": "documents"}', RuntimeError(f"failed on {SECRET}")], hits=[_hit(0.7)])
    row = sessions.rows[0]
    assert (row.status, row.error_type, row.input_tokens, row.hit_count) == ("error", "RuntimeError", 10, 1)


async def test_no_text_of_question_answer_or_error_is_saved(sessions):
    await _ask(['{"source": "documents"}', "vertrauliche Antwort"], hits=[_hit(0.7)])
    with pytest.raises(RuntimeError):
        await _ask([RuntimeError(SECRET)])
    saved = " ".join(str(getattr(row, c.key)) for row in sessions.rows for c in ChatRequestMetric.__table__.columns)
    assert SECRET not in saved and "vertraulich" not in saved and "content" not in saved


async def test_a_failed_save_does_not_break_the_answer(monkeypatch):
    monkeypatch.setattr(chat_metrics, "AsyncSessionLocal", _Sessions(fail=True))
    response = await _ask(['{"source": "documents"}', "Yes [1]."], hits=[_hit(0.7)])
    assert response.answer == "Yes [1]."


def test_the_table_has_a_column_for_every_measured_value():
    assert set(ChatMetrics.__dataclass_fields__) <= set(ChatRequestMetric.__table__.columns.keys())
