"""chat_request_metrics

Revision ID: e8b2d5f7a1c4
Revises: a6c3e9f1b2d4
Create Date: 2026-12-26 09:00:00.000000

One row of technical measurements per chat request (no question, no answer, no visitor data).
Retention: 12 months, enforced by the CleanupAgent.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "e8b2d5f7a1c4"
down_revision: str | None = "a6c3e9f1b2d4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "chat_request_metrics",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("app", sa.String(20), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("error_type", sa.String(100), nullable=True),
        sa.Column("source", sa.String(20), nullable=False),
        sa.Column("model", sa.String(100), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=False),
        sa.Column("input_tokens", sa.Integer(), nullable=False),
        sa.Column("output_tokens", sa.Integer(), nullable=False),
        sa.Column("hit_count", sa.Integer(), nullable=True),
        sa.Column("top_score", sa.Float(), nullable=True),
        sa.Column("newest_source_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cited_count", sa.Integer(), nullable=True),
    )
    op.create_index("ix_chat_request_metrics_created_at", "chat_request_metrics", ["created_at"])


def downgrade() -> None:
    op.drop_table("chat_request_metrics")
