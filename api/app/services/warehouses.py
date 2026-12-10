"""Warehouse business logic."""

from __future__ import annotations

from sqlalchemy import case, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import begin_write_transaction
from app.errors import DomainError
from app.models import InventoryMovement, Product, ProductPackaging, Warehouse, utc_now
from app.schemas import WarehouseSummaryRead


def list_warehouses(db: Session) -> list[Warehouse]:
    return list(
        db.scalars(select(Warehouse).order_by(Warehouse.sort_order.asc(), Warehouse.id.asc())).all()
    )


def list_warehouse_summaries(db: Session) -> list[WarehouseSummaryRead]:
    statement = (
        select(
            Warehouse.id,
            Warehouse.name,
            Warehouse.sort_order,
            func.count(func.distinct(Product.id)).label("product_count"),
            func.coalesce(
                func.sum(
                    case(
                        (ProductPackaging.stock_unit_type == "carton", ProductPackaging.carton_count),
                        else_=0,
                    )
                ),
                0,
            ).label("carton_count"),
            func.coalesce(
                func.sum(
                    case(
                        (ProductPackaging.stock_unit_type == "loose", ProductPackaging.carton_count),
                        else_=0,
                    )
                ),
                0,
            ).label("loose_qty"),
        )
        .outerjoin(Product, Product.warehouse_id == Warehouse.id)
        .outerjoin(ProductPackaging, ProductPackaging.product_id == Product.id)
        .group_by(Warehouse.id, Warehouse.name, Warehouse.sort_order)
        .order_by(Warehouse.sort_order.asc(), Warehouse.id.asc())
    )
    rows = db.execute(statement).all()
    return [
        WarehouseSummaryRead(
            id=row.id,
            name=row.name,
            sort_order=row.sort_order,
            product_count=row.product_count,
            carton_count=row.carton_count,
            loose_qty=row.loose_qty,
        )
        for row in rows
    ]


def create_warehouse(db: Session, name: str) -> Warehouse:
    begin_write_transaction(db)
    try:
        _ensure_name_available(db, name)
        max_sort_order = db.scalar(select(func.max(Warehouse.sort_order)))
        warehouse = Warehouse(
            name=name,
            sort_order=(max_sort_order if max_sort_order is not None else -10) + 10,
        )
        db.add(warehouse)
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise DomainError("仓库名称已存在。", status_code=409) from error
    except Exception:
        db.rollback()
        raise
    db.refresh(warehouse)
    return warehouse


def update_warehouse(db: Session, warehouse_id: int, name: str) -> Warehouse:
    begin_write_transaction(db)
    try:
        warehouse = db.get(Warehouse, warehouse_id)
        if warehouse is None:
            raise DomainError("仓库不存在。", status_code=404)
        _ensure_name_available(db, name, exclude_warehouse_id=warehouse.id)
        warehouse.name = name
        warehouse.updated_at = utc_now()
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise DomainError("仓库名称已存在。", status_code=409) from error
    except Exception:
        db.rollback()
        raise
    db.refresh(warehouse)
    return warehouse


def delete_warehouse(db: Session, warehouse_id: int) -> None:
    begin_write_transaction(db)
    try:
        warehouse = db.get(Warehouse, warehouse_id)
        if warehouse is None:
            raise DomainError("仓库不存在。", status_code=404)

        product_exists = db.scalar(
            select(Product.id).where(Product.warehouse_id == warehouse.id).limit(1)
        )
        if product_exists is not None:
            raise DomainError("该仓库仍有关联商品，无法删除。", status_code=409)

        movement_exists = db.scalar(
            select(InventoryMovement.id)
            .where(InventoryMovement.warehouse_id == warehouse.id)
            .limit(1)
        )
        if movement_exists is not None:
            raise DomainError("该仓库已有库存流水，无法删除。", status_code=409)

        db.delete(warehouse)
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise DomainError("该仓库仍有关联数据，无法删除。", status_code=409) from error
    except Exception:
        db.rollback()
        raise


def _ensure_name_available(
    db: Session,
    name: str,
    exclude_warehouse_id: int | None = None,
) -> None:
    statement = select(Warehouse.id).where(func.lower(Warehouse.name) == name.lower())
    if exclude_warehouse_id is not None:
        statement = statement.where(Warehouse.id != exclude_warehouse_id)
    if db.scalar(statement) is not None:
        raise DomainError("仓库名称已存在。", status_code=409)
