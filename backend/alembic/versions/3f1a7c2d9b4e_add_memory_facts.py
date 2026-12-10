"""add memory_facts

Revision ID: 3f1a7c2d9b4e
Revises: 09a4d95c6a3c
Create Date: 2026-12-06 15:10:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "3f1a7c2d9b4e"
down_revision: str | None = "09a4d95c6a3c"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "memory_facts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=True),
        sa.Column("session_id", sa.Uuid(), nullable=True),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("source", sa.String(length=60), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["session_id"], ["sessions.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_memory_facts_tenant_id", "memory_facts", ["tenant_id"])
    op.create_index("ix_memory_facts_user_id", "memory_facts", ["user_id"])


def downgrade() -> None:
    op.drop_index("ix_memory_facts_user_id", table_name="memory_facts")
    op.drop_index("ix_memory_facts_tenant_id", table_name="memory_facts")
    op.drop_table("memory_facts")
