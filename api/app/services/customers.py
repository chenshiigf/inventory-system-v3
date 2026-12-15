"""Customer management, order aggregation, and customer merge business logic."""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime
from typing import Any

from sqlalchemy import String, case, cast, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from app.database import begin_write_transaction
from app.errors import DomainError
from app.models import Customer, InventoryMovement, utc_now
from app.schemas import (
    CustomerCreate,
    CustomerDetailRead,
    CustomerMergeResult,
    CustomerOrderItemRead,
    CustomerOrderRead,
    CustomerProductSummaryRead,
    CustomerSummaryRead,
    CustomerUpdate,
)


def _movement_total_pieces(movement: InventoryMovement) -> int | None:
    if movement.stock_unit_type_snapshot == "loose":
        return movement.quantity
    if movement.packing_qty_snapshot is not None:
        return movement.quantity * movement.packing_qty_snapshot
    return None


def resolve_or_create_customer(
    db: Session,
    *,
    customer_id: int | None = None,
    customer_name: str | None = None,
) -> Customer | None:
    """Resolve an existing customer or case-insensitively get/create one inside a write transaction."""
    if customer_id is not None:
        customer = db.get(Customer, customer_id)
        if customer is None:
            raise DomainError("客户不存在。", status_code=404)
        return customer

    if customer_name is None:
        return None
    trimmed = customer_name.strip()
    if not trimmed:
        return None

    existing = db.scalar(
        select(Customer).where(func.lower(Customer.name) == trimmed.lower())
    )
    if existing is not None:
        return existing

    customer = Customer(name=trimmed)
    db.add(customer)
    db.flush()
    return customer


def list_customers(db: Session, *, search: str | None = None) -> list[CustomerSummaryRead]:
    """List customers with aggregated OUT order/product/quantity summaries."""
    join_cond = (InventoryMovement.customer_id == Customer.id) & (
        InventoryMovement.movement_type == "OUT"
    )
    order_key = case(
        (
            InventoryMovement.id.isnot(None),
            func.coalesce(cast(InventoryMovement.outbound_date, String), "__UNSET__"),
        ),
        else_=None,
    )
    statement = (
        select(
            Customer.id,
            Customer.name,
            Customer.remark,
            func.count(func.distinct(order_key)).label("order_count"),
            func.count(func.distinct(InventoryMovement.product_id)).label("product_count"),
            func.coalesce(
                func.sum(
                    case(
                        (
                            InventoryMovement.stock_unit_type_snapshot == "carton",
                            InventoryMovement.quantity,
                        ),
                        else_=0,
                    )
                ),
                0,
            ).label("total_cartons"),
            func.coalesce(
                func.sum(
                    case(
                        (
                            InventoryMovement.stock_unit_type_snapshot == "loose",
                            InventoryMovement.quantity,
                        ),
                        else_=0,
                    )
                ),
                0,
            ).label("total_loose_qty"),
            func.coalesce(
                func.sum(
                    case(
                        (
                            InventoryMovement.stock_unit_type_snapshot == "loose",
                            InventoryMovement.quantity,
                        ),
                        (
                            InventoryMovement.packing_qty_snapshot.isnot(None),
                            InventoryMovement.quantity * InventoryMovement.packing_qty_snapshot,
                        ),
                        else_=0,
                    )
                ),
                0,
            ).label("total_pieces"),
            func.max(InventoryMovement.outbound_date).label("last_outbound_date"),
            func.max(InventoryMovement.created_at).label("last_movement_at"),
        )
        .outerjoin(InventoryMovement, join_cond)
        .group_by(Customer.id, Customer.name, Customer.remark)
    )
    if search is not None and search.strip():
        statement = statement.where(Customer.name.ilike(f"%{search.strip()}%"))

    rows = db.execute(statement).all()
    summaries = [
        CustomerSummaryRead(
            id=row.id,
            name=row.name,
            remark=row.remark,
            order_count=row.order_count,
            product_count=row.product_count,
            total_cartons=row.total_cartons,
            total_loose_qty=row.total_loose_qty,
            total_pieces=row.total_pieces,
            last_outbound_date=row.last_outbound_date,
            last_movement_at=row.last_movement_at,
        )
        for row in rows
    ]

    summaries.sort(
        key=lambda item: (
            item.total_cartons,
            item.total_loose_qty,
            item.total_pieces,
            item.order_count,
            item.id,
        ),
        reverse=True,
    )
    return summaries


def get_customer_detail(db: Session, customer_id: int) -> CustomerDetailRead:
    """Return customer summary, orders grouped by outbound_date, and product summary."""
    customer = db.get(Customer, customer_id)
    if customer is None:
        raise DomainError("客户不存在。", status_code=404)

    movements = list(
        db.scalars(
            select(InventoryMovement)
            .options(
                joinedload(InventoryMovement.product),
                joinedload(InventoryMovement.warehouse),
            )
            .where(
                InventoryMovement.customer_id == customer.id,
                InventoryMovement.movement_type == "OUT",
            )
            .order_by(
                InventoryMovement.outbound_date.desc().nulls_last(),
                InventoryMovement.created_at.desc(),
                InventoryMovement.id.desc(),
            )
        ).all()
    )

    orders_map: dict[date | None, list[InventoryMovement]] = defaultdict(list)
    products_map: dict[int, list[InventoryMovement]] = defaultdict(list)

    total_cartons = 0
    total_loose_qty = 0
    total_pieces = 0
    last_outbound_date: date | None = None
    last_movement_at: datetime | None = None

    for movement in movements:
        orders_map[movement.outbound_date].append(movement)
        products_map[movement.product_id].append(movement)
        if movement.stock_unit_type_snapshot == "loose":
            total_loose_qty += movement.quantity
        else:
            total_cartons += movement.quantity
        pieces = _movement_total_pieces(movement)
        if pieces is not None:
            total_pieces += pieces
        if movement.outbound_date is not None and (
            last_outbound_date is None or movement.outbound_date > last_outbound_date
        ):
            last_outbound_date = movement.outbound_date
        if last_movement_at is None or movement.created_at > last_movement_at:
            last_movement_at = movement.created_at

    sorted_order_keys = sorted(
        orders_map.keys(),
        key=lambda dt: (dt is not None, dt or date.min),
        reverse=True,
    )
    orders: list[CustomerOrderRead] = []
    for order_date in sorted_order_keys:
        group = orders_map[order_date]
        order_cartons = 0
        order_loose = 0
        order_pieces = 0
        order_products: set[int] = set()
        order_items: list[CustomerOrderItemRead] = []
        for movement in group:
            order_products.add(movement.product_id)
            if movement.stock_unit_type_snapshot == "loose":
                order_loose += movement.quantity
            else:
                order_cartons += movement.quantity
            pieces = _movement_total_pieces(movement)
            if pieces is not None:
                order_pieces += pieces
            order_items.append(
                CustomerOrderItemRead(
                    movement_id=movement.id,
                    product_id=movement.product_id,
                    product_code=movement.product_code,
                    original_product_code=movement.original_product_code,
                    image_path=movement.image_path,
                    size=movement.product.size if movement.product is not None else "",
                    warehouse_name=movement.warehouse_name,
                    stock_unit_type_snapshot=movement.stock_unit_type_snapshot,
                    packing_qty_snapshot=movement.packing_qty_snapshot,
                    unit_snapshot=movement.unit_snapshot,
                    quantity=movement.quantity,
                    total_pieces=pieces,
                    remark=movement.remark,
                    created_at=movement.created_at,
                )
            )
        orders.append(
            CustomerOrderRead(
                outbound_date=order_date,
                product_count=len(order_products),
                item_count=len(order_items),
                total_cartons=order_cartons,
                total_loose_qty=order_loose,
                total_pieces=order_pieces,
                latest_created_at=max(m.created_at for m in group),
                items=order_items,
            )
        )

    product_summaries: list[CustomerProductSummaryRead] = []
    for product_id, group in products_map.items():
        latest_mv = max(group, key=lambda m: (m.created_at, m.id))
        product = latest_mv.product
        prod_cartons = 0
        prod_loose = 0
        prod_pieces = 0
        prod_order_dates: set[date | None] = set()
        prod_last_date: date | None = None
        for movement in group:
            prod_order_dates.add(movement.outbound_date)
            if movement.stock_unit_type_snapshot == "loose":
                prod_loose += movement.quantity
            else:
                prod_cartons += movement.quantity
            pieces = _movement_total_pieces(movement)
            if pieces is not None:
                prod_pieces += pieces
            if movement.outbound_date is not None and (
                prod_last_date is None or movement.outbound_date > prod_last_date
            ):
                prod_last_date = movement.outbound_date

        product_summaries.append(
            CustomerProductSummaryRead(
                product_id=product_id,
                product_code=product.product_code if product is not None else None,
                original_product_code=product.original_product_code if product is not None else None,
                image_path=product.image_path if product is not None else None,
                size=product.size if product is not None else "",
                unit=product.unit if product is not None else latest_mv.unit_snapshot,
                order_count=len(prod_order_dates),
                movement_count=len(group),
                total_cartons=prod_cartons,
                total_loose_qty=prod_loose,
                total_pieces=prod_pieces,
                last_outbound_date=prod_last_date,
                last_movement_at=latest_mv.created_at,
            )
        )

    product_summaries.sort(
        key=lambda p: (
            p.last_outbound_date or date.min,
            p.last_movement_at,
            p.product_id,
        ),
        reverse=True,
    )

    summary = CustomerSummaryRead(
        id=customer.id,
        name=customer.name,
        remark=customer.remark,
        order_count=len(orders),
        product_count=len(products_map),
        total_cartons=total_cartons,
        total_loose_qty=total_loose_qty,
        total_pieces=total_pieces,
        last_outbound_date=last_outbound_date,
        last_movement_at=last_movement_at,
    )
    return CustomerDetailRead(customer=summary, orders=orders, products=product_summaries)


def create_customer(db: Session, payload: CustomerCreate) -> Customer:
    begin_write_transaction(db)
    try:
        _ensure_name_available(db, payload.name)
        customer = Customer(name=payload.name, remark=payload.remark)
        db.add(customer)
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise DomainError("客户名称已存在。", status_code=409) from error
    except Exception:
        db.rollback()
        raise
    db.refresh(customer)
    return customer


def update_customer(db: Session, customer_id: int, payload: CustomerUpdate) -> Customer:
    begin_write_transaction(db)
    try:
        customer = db.get(Customer, customer_id)
        if customer is None:
            raise DomainError("客户不存在。", status_code=404)
        if "name" in payload.model_fields_set and payload.name is not None:
            _ensure_name_available(db, payload.name, exclude_customer_id=customer.id)
            customer.name = payload.name
        if "remark" in payload.model_fields_set:
            customer.remark = payload.remark
        customer.updated_at = utc_now()
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise DomainError("客户名称已存在。", status_code=409) from error
    except Exception:
        db.rollback()
        raise
    db.refresh(customer)
    return customer


def delete_customer(db: Session, customer_id: int) -> None:
    begin_write_transaction(db)
    try:
        customer = db.get(Customer, customer_id)
        if customer is None:
            raise DomainError("客户不存在。", status_code=404)
        movement_exists = db.scalar(
            select(InventoryMovement.id)
            .where(InventoryMovement.customer_id == customer.id)
            .limit(1)
        )
        if movement_exists is not None:
            raise DomainError(
                "该客户已有出库流水，无法删除；可将其合并到其他客户。",
                status_code=409,
            )
        db.delete(customer)
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise DomainError("该客户仍有关联流水，无法删除。", status_code=409) from error
    except Exception:
        db.rollback()
        raise


def merge_customer(
    db: Session,
    *,
    target_customer_id: int,
    source_customer_id: int,
) -> CustomerMergeResult:
    if target_customer_id == source_customer_id:
        raise DomainError("不能将客户合并到自身。", status_code=422)

    begin_write_transaction(db)
    try:
        target = db.get(Customer, target_customer_id)
        source = db.get(Customer, source_customer_id)
        if target is None or source is None:
            raise DomainError("客户不存在。", status_code=404)

        result: Any = db.execute(
            update(InventoryMovement)
            .where(InventoryMovement.customer_id == source.id)
            .values(customer_id=target.id)
        )
        merged_count = int(result.rowcount or 0)
        # Reassign movements before deleting source so ON DELETE SET NULL never clears them.
        db.flush()

        if not target.remark and source.remark:
            target.remark = source.remark
        target.updated_at = utc_now()

        db.delete(source)
        db.commit()
    except Exception:
        db.rollback()
        raise

    db.refresh(target)
    return CustomerMergeResult(target_customer=target, merged_movement_count=merged_count)


def _ensure_name_available(
    db: Session,
    name: str,
    exclude_customer_id: int | None = None,
) -> None:
    statement = select(Customer.id).where(func.lower(Customer.name) == name.lower())
    if exclude_customer_id is not None:
        statement = statement.where(Customer.id != exclude_customer_id)
    if db.scalar(statement) is not None:
        raise DomainError("客户名称已存在。", status_code=409)
