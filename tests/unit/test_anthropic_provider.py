"""AnthropicProvider request shape and response parsing.

Regression for the synthesis verifier failing on Claude Sonnet 5.5 (2026-12-17): the provider
sent temperature=0.0, which that model rejects with a 400, and read only the first content
block, which on thinking models can be a thinking block.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiplatform.llm.anthropic_provider import AnthropicProvider
from aiplatform.llm.base import Message


def _provider(blocks: list) -> tuple[AnthropicProvider, AsyncMock]:
    provider = AnthropicProvider(api_key="test", chat_model="claude-sonnet-5-5", temperature=0.2, max_tokens=500)
    create = AsyncMock(return_value=SimpleNamespace(
        content=blocks,
        model="claude-sonnet-5-5",
        usage=SimpleNamespace(input_tokens=10, output_tokens=5),
    ))
    provider._client = SimpleNamespace(messages=SimpleNamespace(create=create))
    return provider, create


def _text(text: str) -> SimpleNamespace:
    return SimpleNamespace(type="text", text=text)


@pytest.mark.asyncio
async def test_never_sends_temperature():
    provider, create = _provider([_text("ok")])
    await provider.complete([Message(role="user", content="hi")], temperature=0.0, max_tokens=100)
    kwargs = create.await_args.kwargs
    assert "temperature" not in kwargs
    assert kwargs["max_tokens"] == 100
    assert kwargs["model"] == "claude-sonnet-5-5"


@pytest.mark.asyncio
async def test_never_sends_constructor_temperature_either():
    provider, create = _provider([_text("ok")])
    await provider.complete([Message(role="user", content="hi")])
    assert "temperature" not in create.await_args.kwargs
    assert create.await_args.kwargs["max_tokens"] == 500


@pytest.mark.asyncio
async def test_reads_text_after_a_thinking_block():
    provider, _ = _provider([SimpleNamespace(type="thinking", thinking=""), _text('{"verdicts": []}')])
    response = await provider.complete([Message(role="user", content="hi")])
    assert response.content == '{"verdicts": []}'


@pytest.mark.asyncio
async def test_joins_several_text_blocks():
    provider, _ = _provider([_text('{"a": '), _text("1}")])
    response = await provider.complete([Message(role="user", content="hi")])
    assert response.content == '{"a": 1}'


@pytest.mark.asyncio
async def test_no_content_gives_empty_text_not_an_index_error():
    provider, _ = _provider([])
    response = await provider.complete([Message(role="user", content="hi")])
    assert response.content == ""
    assert response.output_tokens == 5


@pytest.mark.asyncio
async def test_system_prompt_is_passed_separately():
    provider, create = _provider([_text("ok")])
    await provider.complete([Message(role="user", content="hi")], system_prompt="be strict")
    kwargs = create.await_args.kwargs
    assert kwargs["system"] == "be strict"
    assert kwargs["messages"] == [{"role": "user", "content": "hi"}]
