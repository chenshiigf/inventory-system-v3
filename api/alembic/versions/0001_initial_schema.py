"""Initial v3 schema (6 tables).

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-04
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0001_initial_schema"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "warehouses",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("sort_order", sa.Integer(), server_default="0", nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("sort_order >= 0", name="ck_warehouses_sort_order_nonnegative"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "uq_warehouses_name_nocase",
        "warehouses",
        [sa.text("name COLLATE NOCASE")],
        unique=True,
    )

    op.create_table(
        "categories",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("parent_id", sa.Integer(), nullable=True),
        sa.Column("sort_order", sa.Integer(), server_default="0", nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("sort_order >= 0", name="ck_categories_sort_order_nonnegative"),
        sa.ForeignKeyConstraint(
            ["parent_id"],
            ["categories.id"],
            name="fk_categories_parent_id_categories",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_categories_parent_id", "categories", ["parent_id"], unique=False)
    op.create_index(
        "uq_categories_root_name_nocase",
        "categories",
        [sa.text("name COLLATE NOCASE")],
        unique=True,
        sqlite_where=sa.text("parent_id IS NULL"),
    )
    op.create_index(
        "uq_categories_child_name_nocase",
        "categories",
        ["parent_id", sa.text("name COLLATE NOCASE")],
        unique=True,
        sqlite_where=sa.text("parent_id IS NOT NULL"),
    )

    op.create_table(
        "product_code_months",
        sa.Column("period_ym", sa.String(length=6), nullable=False),
        sa.Column("next_sequence", sa.Integer(), nullable=False),
        sa.CheckConstraint(
            "length(period_ym) = 6 AND period_ym NOT GLOB '*[^0-9]*' "
            "AND substr(period_ym, 5, 2) BETWEEN '01' AND '12'",
            name="ck_product_code_months_period",
        ),
        sa.CheckConstraint("next_sequence >= 1", name="ck_product_code_months_sequence"),
        sa.PrimaryKeyConstraint("period_ym"),
    )

    op.create_table(
        "products",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("category_id", sa.Integer(), nullable=True),
        sa.Column("warehouse_id", sa.Integer(), nullable=True),
        sa.Column("product_code", sa.String(length=64), nullable=True),
        sa.Column("original_product_code", sa.String(length=100), nullable=True),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("1"), nullable=False),
        sa.Column("image_path", sa.String(length=500), nullable=True),
        sa.Column("size", sa.String(length=200), nullable=False),
        sa.Column("unit", sa.String(length=3), nullable=True),
        sa.Column("price", sa.Numeric(precision=12, scale=2), nullable=True),
        sa.Column("remark", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("unit IS NULL OR unit IN ('pcs', 'set')", name="ck_products_unit_valid"),
        sa.CheckConstraint("price IS NULL OR price >= 0", name="ck_products_price_nonnegative"),
        sa.ForeignKeyConstraint(
            ["category_id"],
            ["categories.id"],
            name="fk_products_category_id_categories",
        ),
        sa.ForeignKeyConstraint(
            ["warehouse_id"],
            ["warehouses.id"],
            name="fk_products_warehouse_id_warehouses",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_products_category_id", "products", ["category_id"], unique=False)
    op.create_index("ix_products_warehouse_id", "products", ["warehouse_id"], unique=False)
    op.create_index(
        "uq_products_product_code",
        "products",
        ["product_code"],
        unique=True,
        sqlite_where=sa.text("product_code IS NOT NULL"),
    )

    op.create_table(
        "product_packagings",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("product_id", sa.Integer(), nullable=False),
        sa.Column("packing_qty", sa.Integer(), nullable=True),
        sa.Column("carton_count", sa.Integer(), nullable=False),
        sa.Column("sort_order", sa.Integer(), server_default="0", nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "packing_qty IS NULL OR packing_qty > 0",
            name="ck_product_packagings_packing_qty_positive",
        ),
        sa.CheckConstraint(
            "carton_count >= 0",
            name="ck_product_packagings_carton_count_nonnegative",
        ),
        sa.CheckConstraint(
            "sort_order >= 0",
            name="ck_product_packagings_sort_order_nonnegative",
        ),
        sa.ForeignKeyConstraint(
            ["product_id"],
            ["products.id"],
            name="fk_product_packagings_product_id_products",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("product_id", "packing_qty", name="uq_product_packagings_product_packing_qty"),
        sqlite_autoincrement=True,
    )
    op.create_index(
        "ix_product_packagings_product_id",
        "product_packagings",
        ["product_id"],
        unique=False,
    )

    op.create_table(
        "inventory_movements",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("product_id", sa.Integer(), nullable=False),
        sa.Column("product_packaging_id", sa.Integer(), nullable=True),
        sa.Column("warehouse_id", sa.Integer(), nullable=True),
        sa.Column("movement_type", sa.String(length=6), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("before_carton_count", sa.Integer(), nullable=False),
        sa.Column("after_carton_count", sa.Integer(), nullable=False),
        sa.Column("packing_qty_snapshot", sa.Integer(), nullable=True),
        sa.Column("unit_snapshot", sa.String(length=3), nullable=True),
        sa.Column("remark", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "movement_type IN ('IN', 'OUT', 'ADJUST')",
            name="ck_inventory_movements_type_valid",
        ),
        sa.CheckConstraint("quantity > 0", name="ck_inventory_movements_quantity_positive"),
        sa.CheckConstraint(
            "before_carton_count >= 0",
            name="ck_inventory_movements_before_nonnegative",
        ),
        sa.CheckConstraint(
            "after_carton_count >= 0",
            name="ck_inventory_movements_after_nonnegative",
        ),
        sa.ForeignKeyConstraint(
            ["product_id"],
            ["products.id"],
            name="fk_inventory_movements_product_id_products",
        ),
        sa.ForeignKeyConstraint(
            ["product_packaging_id"],
            ["product_packagings.id"],
            name="fk_inventory_movements_product_packaging_id_product_packagings",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["warehouse_id"],
            ["warehouses.id"],
            name="fk_inventory_movements_warehouse_id_warehouses",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_inventory_movements_created_at",
        "inventory_movements",
        ["created_at"],
        unique=False,
    )
    op.create_index(
        "ix_inventory_movements_product_id",
        "inventory_movements",
        ["product_id"],
        unique=False,
    )
    op.create_index(
        "ix_inventory_movements_product_packaging_id",
        "inventory_movements",
        ["product_packaging_id"],
        unique=False,
    )
    op.create_index(
        "ix_inventory_movements_warehouse_id",
        "inventory_movements",
        ["warehouse_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_table("inventory_movements")
    op.drop_table("product_packagings")
    op.drop_table("products")
    op.drop_table("product_code_months")
    op.drop_table("categories")
    op.drop_table("warehouses")
