"""Add loose-piece (pcs/set) stock bucket support across packagings, movements, and batch outbound.

Revision ID: 0004_loose_stock_support
Revises: 0003_movement_idempotency_key
Create Date: 2026-12-10
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0004_loose_stock_support"
down_revision = "0003_movement_idempotency_key"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "product_packagings",
        sa.Column("stock_unit_type", sa.String(length=6), nullable=False, server_default="carton"),
    )
    op.create_index(
        "uq_product_packagings_product_loose",
        "product_packagings",
        ["product_id"],
        unique=True,
        sqlite_where=sa.text("stock_unit_type = 'loose'"),
    )
    op.add_column(
        "inventory_movements",
        sa.Column(
            "stock_unit_type_snapshot",
            sa.String(length=6),
            nullable=False,
            server_default="carton",
        ),
    )

    with op.batch_alter_table("batch_outbound_commits", recreate="always") as batch_op:
        batch_op.add_column(
            sa.Column("total_loose_qty", sa.Integer(), nullable=False, server_default="0")
        )
        batch_op.drop_constraint(
            "ck_batch_outbound_commits_total_cartons_positive", type_="check"
        )
        batch_op.create_check_constraint(
            "ck_batch_outbound_commits_total_cartons_nonnegative",
            "total_cartons >= 0",
        )
        batch_op.create_check_constraint(
            "ck_batch_outbound_commits_total_loose_nonnegative",
            "total_loose_qty >= 0",
        )
        batch_op.create_check_constraint(
            "ck_batch_outbound_commits_total_qty_positive",
            "total_cartons + total_loose_qty >= 1",
        )


def downgrade() -> None:
    with op.batch_alter_table("batch_outbound_commits", recreate="always") as batch_op:
        batch_op.drop_constraint(
            "ck_batch_outbound_commits_total_qty_positive", type_="check"
        )
        batch_op.drop_constraint(
            "ck_batch_outbound_commits_total_loose_nonnegative", type_="check"
        )
        batch_op.drop_constraint(
            "ck_batch_outbound_commits_total_cartons_nonnegative", type_="check"
        )
        batch_op.create_check_constraint(
            "ck_batch_outbound_commits_total_cartons_positive",
            "total_cartons >= 1",
        )
        batch_op.drop_column("total_loose_qty")

    op.drop_column("inventory_movements", "stock_unit_type_snapshot")
    op.drop_index("uq_product_packagings_product_loose", table_name="product_packagings")
    op.drop_column("product_packagings", "stock_unit_type")
