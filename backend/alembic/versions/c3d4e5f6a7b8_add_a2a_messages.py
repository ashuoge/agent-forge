"""add a2a_messages

Revision ID: c3d4e5f6a7b8
Revises: b2c3d4e5f6a7
Create Date: 2026-12-06 19:30:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "c3d4e5f6a7b8"
down_revision: str | None = "b2c3d4e5f6a7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "a2a_messages",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("session_id", sa.Uuid(), nullable=True),
        sa.Column("trace_id", sa.String(length=64), nullable=False),
        sa.Column("from_agent", sa.String(length=120), nullable=False),
        sa.Column("to_agent", sa.String(length=120), nullable=False),
        sa.Column("intent", sa.String(length=80), nullable=False),
        sa.Column(
            "payload_json",
            sa.JSON().with_variant(postgresql.JSONB, "postgresql"),
            nullable=False,
        ),
        sa.Column(
            "artifacts_json",
            sa.JSON().with_variant(postgresql.JSONB, "postgresql"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_a2a_messages_tenant_id", "a2a_messages", ["tenant_id"])
    op.create_index("ix_a2a_messages_session_id", "a2a_messages", ["session_id"])
    op.create_index("ix_a2a_messages_trace_id", "a2a_messages", ["trace_id"])


def downgrade() -> None:
    op.drop_index("ix_a2a_messages_trace_id", table_name="a2a_messages")
    op.drop_index("ix_a2a_messages_session_id", table_name="a2a_messages")
    op.drop_index("ix_a2a_messages_tenant_id", table_name="a2a_messages")
    op.drop_table("a2a_messages")
