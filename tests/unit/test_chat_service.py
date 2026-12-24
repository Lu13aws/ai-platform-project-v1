"""AI Chat: planning, choice of source, backup model. No DB, no API."""

from datetime import date
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from aiplatform.llm.base import LLMProvider, LLMProviderName, LLMResponse
from aiplatform.retrieval.vector_store import SearchResult
from apps.knowledge_platform.services import chat_service
from apps.knowledge_platform.services.chat_service import ChatService, _FallbackProvider, parse_plan
from apps.rag_demo.api.schemas import QueryRequest


def _provider(*contents) -> MagicMock:
    provider = MagicMock(spec=LLMProvider)
    provider.default_chat_model = "gpt-test"
    provider.complete = AsyncMock(side_effect=[
        c if isinstance(c, Exception)
        else LLMResponse(content=c, model="gpt-test", input_tokens=10, output_tokens=5, provider=LLMProviderName.OPENAI)
        for c in contents
    ])
    return provider


def _result(score) -> SearchResult:
    return SearchResult(uuid4(), uuid4(), "2026-12-21 | Anthropic | news", score, "https://example.com", {})


def test_plan_is_read_from_the_models_json():
    plan = parse_plan(
        '```json\n{"query": "What changed at Anthropic?", "language": "de", "source": "news", '
        '"subjects": ["Anthropic"], "since": "2026-10-01", "category": null}\n```',
        "Was hat sich geändert?",
    )
    assert (plan.source, plan.subjects, plan.since) == ("news", ["Anthropic"], date(2026, 10, 1))
    assert (plan.language, plan.category) == ("de", None)


@pytest.mark.parametrize("text", [
    "no json", "[1]", "{}", '{"source": "users; DROP TABLE", "subjects": "x", "since": "soon", "category": "all"}',
])
def test_unusable_plan_becomes_a_document_search(text):
    plan = parse_plan(text, "Frage?")
    assert (plan.query, plan.source, plan.subjects, plan.since, plan.category) == ("Frage?", "documents", [], None, None)


async def _ask(provider, facts, hits):
    store = MagicMock()
    store.search = AsyncMock(return_value=hits)
    embedder = MagicMock()
    embedder.embed_query = AsyncMock(return_value=MagicMock(vector=[0.1]))
    with patch.object(chat_service, "chat_provider", return_value=provider), \
         patch.object(chat_service, "load_facts", AsyncMock(return_value=facts)), \
         patch("apps.rag_demo.services.query_service.Embedder", return_value=embedder), \
         patch("apps.rag_demo.services.query_service.VectorStore", return_value=store):
        answer = await ChatService(MagicMock()).query(QueryRequest(question="Was gibt es Neues?"))
    return answer, store


@pytest.mark.asyncio
async def test_table_facts_are_used_instead_of_similarity_search():
    provider = _provider('{"source": "news", "language": "de"}', "Neues [1].")
    answer, store = await _ask(provider, [_result(None)], [])

    store.search.assert_not_awaited()
    assert answer.sources[0].score is None
    assert answer.input_tokens == 20
    prompt = provider.complete.await_args_list[1].kwargs["system_prompt"]
    assert "Today is 20" in prompt and "language of the question" in prompt


@pytest.mark.asyncio
async def test_without_facts_the_documents_are_searched():
    answer, store = await _ask(_provider('{"source": "news"}', "Answer [1]."), [], [_result(0.8)])
    store.search.assert_awaited_once()
    assert answer.sources[0].score == 0.8


@pytest.mark.asyncio
@pytest.mark.parametrize("primary", [RuntimeError("model gone"), "  "])
async def test_backup_model_answers_when_the_chat_model_does_not(primary):
    provider = _FallbackProvider(_provider(primary), _provider("from backup"))
    assert (await provider.complete([])).content == "from backup"
