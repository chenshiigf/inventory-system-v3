"""Add batch_outbound_commits table for batch outbound idempotency.

Revision ID: 0002_batch_outbound_idempotency
Revises: 0001_initial_schema
Create Date: 2026-12-06
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0002_batch_outbound_idempotency"
down_revision = "0001_initial_schema"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "batch_outbound_commits",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("payload_hash", sa.String(length=64), nullable=False),
        sa.Column("movement_count", sa.Integer(), nullable=False),
        sa.Column("total_cartons", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "movement_count >= 1",
            name="ck_batch_outbound_commits_movement_count_positive",
        ),
        sa.CheckConstraint(
            "total_cartons >= 1",
            name="ck_batch_outbound_commits_total_cartons_positive",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("idempotency_key", name="uq_batch_outbound_commits_idempotency_key"),
    )
    op.create_index(
        "ix_batch_outbound_commits_created_at",
        "batch_outbound_commits",
        ["created_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_batch_outbound_commits_created_at", table_name="batch_outbound_commits")
    op.drop_table("batch_outbound_commits")
