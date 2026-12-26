"""Usage of the AI endpoints: daily counters and one row of measurements per chat request or model call.

Retention: usage_counters has one row per day (~365/year), no pruning needed.
chat_request_metrics is deleted after 12 months by the CleanupAgent.
"""

import uuid
from datetime import UTC, date, datetime

from sqlalchemy import Date, DateTime, Float, Integer, String
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from aiplatform.storage.models import Base


class UsageCounter(Base):
    __tablename__ = "usage_counters"

    scope: Mapped[str] = mapped_column(String(50), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class ChatRequestMetric(Base):
    """Technical values only. Do not add the question, the answer or anything about the visitor:
    the privacy policy on bridging-data.com promises that none of it is stored."""

    __tablename__ = "chat_request_metrics"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True, default=lambda: datetime.now(UTC)
    )
    app: Mapped[str] = mapped_column(String(20), nullable=False)  # demo_chat | ai_chat | consulting
    status: Mapped[str] = mapped_column(String(20), nullable=False)  # answered | no_hits | error
    error_type: Mapped[str | None] = mapped_column(String(100))  # exception class, never its message
    source: Mapped[str] = mapped_column(String(20), nullable=False)  # documents, a pipeline table or (consulting) the step
    model: Mapped[str | None] = mapped_column(String(100))  # model that answered, or was asked to
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    # Chat model only. The query embedding (a few tokens) is not counted.
    input_tokens: Mapped[int] = mapped_column(Integer, nullable=False)
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False)
    hit_count: Mapped[int | None] = mapped_column(Integer)
    top_score: Mapped[float | None] = mapped_column(Float)  # None for facts read from a table
    newest_source_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # dated facts only
    cited_count: Mapped[int | None] = mapped_column(Integer)
