"""Core ORM models for Inventory System v3."""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal, ROUND_HALF_UP

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


def utc_now() -> datetime:
    """Return current UTC timestamp without tzinfo for SQLite storage."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Warehouse(Base):
    __tablename__ = "warehouses"
    __table_args__ = (
        CheckConstraint("sort_order >= 0", name="ck_warehouses_sort_order_nonnegative"),
        Index("uq_warehouses_name_nocase", text("name COLLATE NOCASE"), unique=True),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    sort_order: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(), nullable=False, default=utc_now, onupdate=utc_now
    )


class Category(Base):
    __tablename__ = "categories"
    __table_args__ = (
        CheckConstraint("sort_order >= 0", name="ck_categories_sort_order_nonnegative"),
        Index(
            "uq_categories_root_name_nocase",
            text("name COLLATE NOCASE"),
            unique=True,
            sqlite_where=text("parent_id IS NULL"),
        ),
        Index(
            "uq_categories_child_name_nocase",
            "parent_id",
            text("name COLLATE NOCASE"),
            unique=True,
            sqlite_where=text("parent_id IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    parent_id: Mapped[int | None] = mapped_column(
        ForeignKey("categories.id", name="fk_categories_parent_id_categories"),
        nullable=True,
        index=True,
    )
    sort_order: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(), nullable=False, default=utc_now, onupdate=utc_now
    )


class ProductCodeMonth(Base):
    __tablename__ = "product_code_months"
    __table_args__ = (
        CheckConstraint(
            "length(period_ym) = 6 AND period_ym NOT GLOB '*[^0-9]*' "
            "AND substr(period_ym, 5, 2) BETWEEN '01' AND '12'",
            name="ck_product_code_months_period",
        ),
        CheckConstraint("next_sequence >= 1", name="ck_product_code_months_sequence"),
    )

    period_ym: Mapped[str] = mapped_column(String(6), primary_key=True)
    next_sequence: Mapped[int] = mapped_column(Integer, nullable=False)


class Product(Base):
    __tablename__ = "products"
    __table_args__ = (
        CheckConstraint("unit IS NULL OR unit IN ('pcs', 'set')", name="ck_products_unit_valid"),
        CheckConstraint("price IS NULL OR price >= 0", name="ck_products_price_nonnegative"),
        Index(
            "uq_products_product_code",
            "product_code",
            unique=True,
            sqlite_where=text("product_code IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    category_id: Mapped[int | None] = mapped_column(
        ForeignKey("categories.id", name="fk_products_category_id_categories"),
        nullable=True,
        index=True,
    )
    warehouse_id: Mapped[int | None] = mapped_column(
        ForeignKey("warehouses.id", name="fk_products_warehouse_id_warehouses"),
        nullable=True,
        index=True,
    )
    product_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    original_product_code: Mapped[str | None] = mapped_column(String(100), nullable=True)
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("1")
    )
    image_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    size: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    unit: Mapped[str | None] = mapped_column(String(3), nullable=True)
    price: Mapped[Decimal | None] = mapped_column(
        Numeric(12, 2, asdecimal=True), nullable=True
    )
    remark: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(), nullable=False, default=utc_now, onupdate=utc_now
    )

    packagings: Mapped[list["ProductPackaging"]] = relationship(
        back_populates="product",
        cascade="all, delete-orphan",
        order_by="(ProductPackaging.sort_order, ProductPackaging.id)",
        lazy="selectin",
    )
    category: Mapped[Category | None] = relationship()
    warehouse: Mapped[Warehouse | None] = relationship()

    @property
    def total_carton_count(self) -> int:
        return sum(
            packaging.carton_count
            for packaging in self.packagings
            if packaging.stock_unit_type == "carton"
        )

    @property
    def loose_qty(self) -> int:
        return sum(
            packaging.carton_count
            for packaging in self.packagings
            if packaging.stock_unit_type == "loose"
        )

    @property
    def category_name(self) -> str | None:
        return self.category.name if self.category is not None else None

    @property
    def warehouse_name(self) -> str | None:
        return self.warehouse.name if self.warehouse is not None else None


class ProductPackaging(Base):
    __tablename__ = "product_packagings"
    __table_args__ = (
        CheckConstraint(
            "stock_unit_type IN ('carton', 'loose')",
            name="ck_product_packagings_stock_unit_type_valid",
        ),
        CheckConstraint(
            "stock_unit_type = 'carton' OR packing_qty IS NULL",
            name="ck_product_packagings_loose_packing_qty_null",
        ),
        CheckConstraint(
            "packing_qty IS NULL OR packing_qty > 0",
            name="ck_product_packagings_packing_qty_positive",
        ),
        CheckConstraint(
            "sort_order >= 0",
            name="ck_product_packagings_sort_order_nonnegative",
        ),
        CheckConstraint(
            "(carton_length_cm IS NULL OR carton_length_cm > 0) "
            "AND (carton_width_cm IS NULL OR carton_width_cm > 0) "
            "AND (carton_height_cm IS NULL OR carton_height_cm > 0)",
            name="ck_product_packagings_carton_dims_positive",
        ),
        CheckConstraint(
            "(carton_length_cm IS NULL AND carton_width_cm IS NULL AND carton_height_cm IS NULL) "
            "OR (carton_length_cm IS NOT NULL AND carton_width_cm IS NOT NULL AND carton_height_cm IS NOT NULL)",
            name="ck_product_packagings_carton_dims_complete",
        ),
        CheckConstraint(
            "stock_unit_type = 'carton' OR "
            "(carton_length_cm IS NULL AND carton_width_cm IS NULL AND carton_height_cm IS NULL)",
            name="ck_product_packagings_loose_carton_dims_null",
        ),
        UniqueConstraint(
            "product_id",
            "packing_qty",
            name="uq_product_packagings_product_packing_qty",
        ),
        Index(
            "uq_product_packagings_product_loose",
            "product_id",
            unique=True,
            sqlite_where=text("stock_unit_type = 'loose'"),
        ),
        # Deleted packaging IDs must never be reused by future rows.
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    product_id: Mapped[int] = mapped_column(
        ForeignKey(
            "products.id",
            name="fk_product_packagings_product_id_products",
            ondelete="CASCADE",
        ),
        nullable=False,
        index=True,
    )
    stock_unit_type: Mapped[str] = mapped_column(
        String(6), nullable=False, default="carton", server_default="carton"
    )
    packing_qty: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Stores box count when stock_unit_type == 'carton', or loose pcs/set count when 'loose'.
    carton_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    carton_length_cm: Mapped[Decimal | None] = mapped_column(
        Numeric(8, 2, asdecimal=True), nullable=True
    )
    carton_width_cm: Mapped[Decimal | None] = mapped_column(
        Numeric(8, 2, asdecimal=True), nullable=True
    )
    carton_height_cm: Mapped[Decimal | None] = mapped_column(
        Numeric(8, 2, asdecimal=True), nullable=True
    )
    sort_order: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(), nullable=False, default=utc_now, onupdate=utc_now
    )

    product: Mapped[Product] = relationship(back_populates="packagings")

    @property
    def carton_cbm(self) -> Decimal | None:
        if (
            self.carton_length_cm is None
            or self.carton_width_cm is None
            or self.carton_height_cm is None
        ):
            return None
        return (
            self.carton_length_cm
            * self.carton_width_cm
            * self.carton_height_cm
            / Decimal("1000000")
        ).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


class Customer(Base):
    __tablename__ = "customers"
    __table_args__ = (
        Index("uq_customers_name_nocase", text("name COLLATE NOCASE"), unique=True),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    remark: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(), nullable=False, default=utc_now, onupdate=utc_now
    )


class InventoryMovement(Base):
    """Persisted record of one IN, OUT, or ADJUST stock operation."""

    __tablename__ = "inventory_movements"
    __table_args__ = (
        CheckConstraint(
            "movement_type IN ('IN', 'OUT', 'ADJUST')",
            name="ck_inventory_movements_type_valid",
        ),
        CheckConstraint(
            "stock_unit_type_snapshot IN ('carton', 'loose')",
            name="ck_inventory_movements_stock_unit_type_valid",
        ),
        CheckConstraint("quantity > 0", name="ck_inventory_movements_quantity_positive"),
        Index(
            "uq_inventory_movements_idempotency_key",
            "idempotency_key",
            unique=True,
            sqlite_where=text("idempotency_key IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    product_id: Mapped[int] = mapped_column(
        ForeignKey("products.id", name="fk_inventory_movements_product_id_products"),
        nullable=False,
        index=True,
    )
    product_packaging_id: Mapped[int | None] = mapped_column(
        ForeignKey(
            "product_packagings.id",
            name="fk_inventory_movements_product_packaging_id_product_packagings",
            ondelete="SET NULL",
        ),
        nullable=True,
        index=True,
    )
    warehouse_id: Mapped[int | None] = mapped_column(
        ForeignKey("warehouses.id", name="fk_inventory_movements_warehouse_id_warehouses"),
        nullable=True,
        index=True,
    )
    customer_id: Mapped[int | None] = mapped_column(
        ForeignKey(
            "customers.id",
            name="fk_inventory_movements_customer_id_customers",
            ondelete="SET NULL",
        ),
        nullable=True,
        index=True,
    )
    outbound_date: Mapped[date | None] = mapped_column(Date(), nullable=True, index=True)
    movement_type: Mapped[str] = mapped_column(String(6), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    before_carton_count: Mapped[int] = mapped_column(Integer, nullable=False)
    after_carton_count: Mapped[int] = mapped_column(Integer, nullable=False)
    packing_qty_snapshot: Mapped[int | None] = mapped_column(Integer, nullable=True)
    stock_unit_type_snapshot: Mapped[str] = mapped_column(
        String(6), nullable=False, default="carton", server_default="carton"
    )
    unit_snapshot: Mapped[str | None] = mapped_column(String(3), nullable=True)
    remark: Mapped[str | None] = mapped_column(Text, nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    payload_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(), nullable=False, default=utc_now, index=True
    )

    product: Mapped[Product | None] = relationship()
    warehouse: Mapped[Warehouse | None] = relationship()
    customer: Mapped[Customer | None] = relationship()

    @property
    def product_code(self) -> str | None:
        return self.product.product_code if self.product is not None else None

    @property
    def original_product_code(self) -> str | None:
        return self.product.original_product_code if self.product is not None else None

    @property
    def image_path(self) -> str | None:
        return self.product.image_path if self.product is not None else None

    @property
    def warehouse_name(self) -> str | None:
        return self.warehouse.name if self.warehouse is not None else None

    @property
    def customer_name(self) -> str | None:
        return self.customer.name if self.customer is not None else None


class BatchOutboundCommit(Base):
    """Durable idempotency ledger for batch stock-out commits."""

    __tablename__ = "batch_outbound_commits"
    __table_args__ = (
        CheckConstraint(
            "movement_count >= 1",
            name="ck_batch_outbound_commits_movement_count_positive",
        ),
        CheckConstraint(
            "total_cartons >= 0",
            name="ck_batch_outbound_commits_total_cartons_nonnegative",
        ),
        CheckConstraint(
            "total_loose_qty >= 0",
            name="ck_batch_outbound_commits_total_loose_nonnegative",
        ),
        CheckConstraint(
            "total_cartons + total_loose_qty >= 1",
            name="ck_batch_outbound_commits_total_qty_positive",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    movement_count: Mapped[int] = mapped_column(Integer, nullable=False)
    total_cartons: Mapped[int] = mapped_column(Integer, nullable=False)
    total_loose_qty: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(), nullable=False, default=utc_now, index=True
    )
