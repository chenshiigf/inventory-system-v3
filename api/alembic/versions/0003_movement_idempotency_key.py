"""Add idempotency_key and payload_hash to inventory_movements.

Revision ID: 0003_movement_idempotency_key
Revises: 0002_batch_outbound_idempotency
Create Date: 2026-12-08
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0003_movement_idempotency_key"
down_revision = "0002_batch_outbound_idempotency"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("inventory_movements", sa.Column("idempotency_key", sa.String(length=128), nullable=True))
    op.add_column("inventory_movements", sa.Column("payload_hash", sa.String(length=64), nullable=True))
    op.create_index(
        "uq_inventory_movements_idempotency_key",
        "inventory_movements",
        ["idempotency_key"],
        unique=True,
        sqlite_where=sa.text("idempotency_key IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_inventory_movements_idempotency_key", table_name="inventory_movements")
    op.drop_column("inventory_movements", "payload_hash")
    op.drop_column("inventory_movements", "idempotency_key")
