"""Visitor questions must not be stored at OpenAI (stated in the website's privacy policy)."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from aiplatform.llm.base import Message
from aiplatform.llm.openai_provider import OpenAIProvider


def _provider(create: AsyncMock) -> OpenAIProvider:
    provider = OpenAIProvider(
        api_key="test",
        chat_model="gpt-4o-mini",
        embedding_model="text-embedding-3-small",
        temperature=0.0,
        max_tokens=10,
    )
    provider._client = SimpleNamespace(  # type: ignore[assignment]
        chat=SimpleNamespace(completions=SimpleNamespace(create=create))
    )
    return provider


def test_complete_disables_storage() -> None:
    create = AsyncMock(
        return_value=SimpleNamespace(
            usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1),
            choices=[SimpleNamespace(message=SimpleNamespace(content="ok"))],
            model="gpt-4o-mini",
        )
    )
    asyncio.run(_provider(create).complete([Message(role="user", content="hi")]))
    assert create.await_args.kwargs["store"] is False


def test_complete_stream_disables_storage() -> None:
    async def chunks():
        yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="ok"))])

    create = AsyncMock(return_value=chunks())

    async def run() -> list[str]:
        stream = _provider(create).complete_stream([Message(role="user", content="hi")])
        return [part async for part in stream]

    assert asyncio.run(run()) == ["ok"]
    assert create.await_args.kwargs["store"] is False
