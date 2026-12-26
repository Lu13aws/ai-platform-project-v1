"""One row of technical measurements per chat request: tokens, time, hits and errors.

Never holds the question, the answer, a file name or anything about the visitor.
"""

import asyncio
import logging
import re
import time
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass
from datetime import datetime

from aiplatform.retrieval.vector_store import SearchResult
from aiplatform.storage.database import AsyncSessionLocal
from aiplatform.storage.usage_models import ChatRequestMetric

logger = logging.getLogger(__name__)

DEMO_CHAT = "demo_chat"
AI_CHAT = "ai_chat"

_SAVE_TIMEOUT_SECONDS = 2.0
_CITATION = re.compile(r"\[(\d+(?:\s*,\s*\d+)*)\]")


def count_cited_sources(answer: str, source_count: int) -> int:
    """How many of the numbered sources the answer cites, as [1] or [1, 2]."""
    cited = {int(n) for group in _CITATION.findall(answer) for n in group.split(",")}
    return len(cited & set(range(1, source_count + 1)))


@dataclass
class ChatMetrics:
    """Filled step by step by the query service, so a failed request keeps what it already used."""

    source: str = "documents"
    model: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    hit_count: int | None = None  # None: failed before or during retrieval
    top_score: float | None = None
    newest_source_at: datetime | None = None
    cited_count: int | None = None  # None: no answer was generated

    def record_tokens(self, input_tokens: int, output_tokens: int) -> None:
        self.input_tokens += input_tokens
        self.output_tokens += output_tokens

    def record_hits(self, results: Sequence[SearchResult]) -> None:
        self.hit_count = len(results)
        self.top_score = max((r.score for r in results if r.score is not None), default=None)
        self.newest_source_at = max((r.dated_at for r in results if r.dated_at is not None), default=None)

    def record_answer(self, answer: str, model: str) -> None:
        self.model = model
        self.cited_count = count_cited_sources(answer, self.hit_count or 0)


async def _save(app: str, metrics: ChatMetrics, duration_ms: int, error: Exception | None) -> None:
    """Own transaction, so a rolled-back request is still counted. Never raises."""
    status = "error" if error else "answered" if metrics.hit_count else "no_hits"
    row = ChatRequestMetric(
        app=app,
        status=status,
        error_type=type(error).__name__[:100] if error else None,
        duration_ms=duration_ms,
        **asdict(metrics),
    )
    try:
        async with asyncio.timeout(_SAVE_TIMEOUT_SECONDS), AsyncSessionLocal() as session, session.begin():
            session.add(row)
    except Exception:
        logger.exception("Could not save chat metrics")


@asynccontextmanager
async def measure_chat_request(app: str) -> AsyncIterator[ChatMetrics]:
    """Measure one request and save the row before the response leaves (Lambda freezes afterwards)."""
    metrics = ChatMetrics()
    started = time.perf_counter()

    def elapsed_ms() -> int:
        return round((time.perf_counter() - started) * 1000)

    try:
        yield metrics
    except Exception as exc:
        await _save(app, metrics, elapsed_ms(), exc)
        raise
    await _save(app, metrics, elapsed_ms(), None)
