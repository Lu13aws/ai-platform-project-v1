"""
Unit tests for the multilingual handling in QueryService: the question is rewritten into an
English search query before retrieval, and the answer follows the question's language.
No DB, no API: provider, embedder and vector store are mocked.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiplatform.llm.base import EmbeddingResponse, LLMProvider, LLMProviderName, LLMResponse
from apps.rag_demo.api.schemas import QueryRequest
from apps.rag_demo.services import query_service
from apps.rag_demo.services.query_service import QueryService


def _response(content: str, tokens: int = 10) -> LLMResponse:
    return LLMResponse(content=content, model="gpt-4o-mini", input_tokens=tokens,
                       output_tokens=tokens, provider=LLMProviderName.OPENAI)


def _provider(*contents: str) -> MagicMock:
    provider = MagicMock(spec=LLMProvider)
    provider.default_chat_model = "gpt-4o-mini"
    provider.complete = AsyncMock(side_effect=[_response(c) for c in contents])
    return provider


def _hit():
    return SimpleNamespace(chunk_id="c1", source_uri="test://nist", score=0.8, dated_at=None,
                           content="NIST is the National Institute of Standards and Technology.")


async def _run(provider, results, question="Was ist NIST?"):
    embedder = MagicMock()
    embedder.embed_query = AsyncMock(return_value=MagicMock(spec=EmbeddingResponse, vector=[0.1]))
    store = MagicMock()
    store.search = AsyncMock(return_value=results)
    with patch.object(query_service, "get_llm_provider", return_value=provider), \
         patch.object(query_service, "Embedder", return_value=embedder), \
         patch.object(query_service, "VectorStore", return_value=store):
        result = await QueryService(MagicMock()).query(QueryRequest(question=question, top_k=3))
    return result, embedder


@pytest.mark.asyncio
async def test_german_question_is_searched_in_english_and_answered_in_german():
    provider = _provider('{"query": "What is NIST?", "language": "de"}', "NIST ist ein US-Institut [1].")
    result, embedder = await _run(provider, [_hit()])

    embedder.embed_query.assert_awaited_once_with("What is NIST?")
    answer_call = provider.complete.await_args_list[1]
    assert "Question: Was ist NIST?" in answer_call.args[0][0].content
    assert "language of the question" in answer_call.kwargs["system_prompt"]
    assert result.answer == "NIST ist ein US-Institut [1]."
    assert result.input_tokens == 20 and result.output_tokens == 20


@pytest.mark.asyncio
async def test_not_found_message_follows_question_language():
    provider = _provider('{"query": "What is XYZ?", "language": "de"}')
    result, _ = await _run(provider, [], question="Was ist XYZ?")

    assert result.answer.startswith("Dazu habe ich")
    assert result.sources == []
    assert provider.complete.await_count == 1


@pytest.mark.asyncio
async def test_unknown_language_falls_back_to_english_message():
    provider = _provider('{"query": "What is XYZ?", "language": "es"}')
    result, _ = await _run(provider, [], question="¿Qué es XYZ?")

    assert result.answer.startswith("I could not find")


@pytest.mark.asyncio
async def test_invalid_rewrite_falls_back_to_original_question():
    provider = _provider("not json", "Answer [1].")
    result, embedder = await _run(provider, [_hit()], question="What is NIST?")

    embedder.embed_query.assert_awaited_once_with("What is NIST?")
    assert result.answer == "Answer [1]."
    assert result.input_tokens == 10


@pytest.mark.asyncio
async def test_custom_system_prompt_keeps_language_rule():
    provider = _provider('{"query": "What is NIST?", "language": "fr"}', "Réponse [1].")
    embedder = MagicMock()
    embedder.embed_query = AsyncMock(return_value=MagicMock(vector=[0.1]))
    store = MagicMock()
    store.search = AsyncMock(return_value=[_hit()])
    with patch.object(query_service, "get_llm_provider", return_value=provider), \
         patch.object(query_service, "Embedder", return_value=embedder), \
         patch.object(query_service, "VectorStore", return_value=store):
        await QueryService(MagicMock(), system_prompt="Custom prompt.").query(
            QueryRequest(question="Qu'est-ce que NIST ?", top_k=3))

    prompt = provider.complete.await_args_list[1].kwargs["system_prompt"]
    assert prompt.startswith("Custom prompt.") and "language of the question" in prompt
