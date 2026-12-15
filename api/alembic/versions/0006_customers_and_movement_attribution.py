"""Add customers table and customer_id / outbound_date columns on inventory_movements.

Revision ID: 0006_customers_and_movement_attribution
Revises: 0005_packaging_carton_dimensions
Create Date: 2026-12-14
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0006_customers_and_movement_attribution"
down_revision = "0005_packaging_carton_dimensions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "customers",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("remark", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "uq_customers_name_nocase",
        "customers",
        [sa.text("name COLLATE NOCASE")],
        unique=True,
    )

    with op.batch_alter_table("inventory_movements", recreate="always") as batch_op:
        batch_op.add_column(sa.Column("customer_id", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("outbound_date", sa.Date(), nullable=True))
        batch_op.create_foreign_key(
            "fk_inventory_movements_customer_id_customers",
            "customers",
            ["customer_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.create_index("ix_inventory_movements_customer_id", ["customer_id"])
        batch_op.create_index("ix_inventory_movements_outbound_date", ["outbound_date"])


def downgrade() -> None:
    with op.batch_alter_table("inventory_movements", recreate="always") as batch_op:
        batch_op.drop_index("ix_inventory_movements_outbound_date")
        batch_op.drop_index("ix_inventory_movements_customer_id")
        batch_op.drop_constraint(
            "fk_inventory_movements_customer_id_customers",
            type_="foreignkey",
        )
        batch_op.drop_column("outbound_date")
        batch_op.drop_column("customer_id")

    op.drop_index("uq_customers_name_nocase", table_name="customers")
    op.drop_table("customers")
