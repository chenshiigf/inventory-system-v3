"""Add outer carton dimension columns (L/W/H in cm) on product_packagings.

Revision ID: 0005_packaging_carton_dimensions
Revises: 0004_loose_stock_support
Create Date: 2026-12-10
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0005_packaging_carton_dimensions"
down_revision = "0004_loose_stock_support"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "product_packagings",
        sa.Column("carton_length_cm", sa.Numeric(8, 2), nullable=True),
    )
    op.add_column(
        "product_packagings",
        sa.Column("carton_width_cm", sa.Numeric(8, 2), nullable=True),
    )
    op.add_column(
        "product_packagings",
        sa.Column("carton_height_cm", sa.Numeric(8, 2), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("product_packagings", "carton_height_cm")
    op.drop_column("product_packagings", "carton_width_cm")
    op.drop_column("product_packagings", "carton_length_cm")
