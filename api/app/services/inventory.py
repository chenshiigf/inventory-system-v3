"""Transactional stock movement, adjustment, batch outbound, and movement query rules."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
import hashlib
import json
from typing import Literal

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload, selectinload

from app.database import begin_write_transaction
from app.errors import DomainError
from app.models import BatchOutboundCommit, InventoryMovement, Product, ProductPackaging, utc_now
from app.schemas import (
    BatchMovementAttributionUpdate,
    BatchStockOutCommitRead,
    BatchStockOutCommitRequest,
    BatchStockOutPackagingRead,
    BatchStockOutPreviewRead,
    BatchStockOutProductRead,
    InventoryMovementAttributionUpdate,
    InventoryMovementListRead,
    StockAdjustmentCreate,
    StockMovementCreate,
)
from app.services.customers import resolve_or_create_customer
from app.services.product_codes import BEIJING


MovementDirection = Literal["IN", "OUT"]


def _hash_json(obj: dict) -> str:
    encoded = json.dumps(obj, separators=(",", ":"), ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _stock_unit_label(packaging: ProductPackaging, product: Product) -> str:
    return (product.unit or "pcs") if packaging.stock_unit_type == "loose" else "箱"


def _check_expected_cartons(
    product: Product,
    packaging: ProductPackaging,
    expected: int | None,
) -> None:
    if expected is not None and packaging.carton_count != expected:
        unit_label = _stock_unit_label(packaging, product)
        raise DomainError(
            f"商品 {product.product_code or product.id} 当前库存已变为 {packaging.carton_count} {unit_label}（预期 {expected} {unit_label}），请刷新核对后重试。",
            status_code=409,
        )


def _find_existing_movement(
    db: Session,
    *,
    dedup_key: str,
    payload_hash: str,
) -> int | None:
    existing = db.scalar(
        select(InventoryMovement).where(InventoryMovement.idempotency_key == dedup_key)
    )
    if existing is None:
        return None
    db.rollback()
    if existing.payload_hash == payload_hash:
        return existing.id
    raise DomainError(
        "该库存请求已提交过，但本次参数与原记录不一致，请先核查库存流水。",
        status_code=409,
    )


def create_stock_movement(
    db: Session,
    *,
    product_id: int,
    direction: MovementDirection,
    payload: StockMovementCreate,
) -> InventoryMovement:
    """Apply one IN or OUT stock movement atomically and persist the movement log."""
    if direction == "IN" and (
        payload.customer_id is not None
        or payload.customer_name is not None
        or payload.outbound_date is not None
    ):
        raise DomainError("入库操作不能指定客户或出库日期。", status_code=422)

    dedup_key = f"mv:{payload.idempotency_key}" if payload.idempotency_key else None
    payload_hash = None
    if dedup_key is not None:
        hash_payload: dict = {
            "movement_type": direction,
            "product_id": product_id,
            "product_packaging_id": payload.product_packaging_id,
            "stock_unit_type": payload.stock_unit_type,
            "packing_qty": payload.packing_qty,
            "quantity": payload.quantity,
            "remark": payload.remark,
        }
        if payload.customer_id is not None:
            hash_payload["customer_id"] = payload.customer_id
        if payload.customer_name is not None:
            hash_payload["customer_name"] = payload.customer_name
        if payload.outbound_date is not None:
            hash_payload["outbound_date"] = payload.outbound_date.isoformat()
        payload_hash = _hash_json(hash_payload)

    begin_write_transaction(db)
    try:
        if dedup_key is not None and payload_hash is not None:
            replayed_id = _find_existing_movement(
                db, dedup_key=dedup_key, payload_hash=payload_hash
            )
            if replayed_id is not None:
                return _reload_movement(db, replayed_id)

        product = db.scalar(
            select(Product)
            .options(selectinload(Product.packagings))
            .where(Product.id == product_id)
        )
        if product is None:
            raise DomainError("商品不存在。", status_code=404)
        if not product.is_active:
            raise DomainError("已停用商品不能进行入库或出库。", status_code=409)
        packaging = _resolve_packaging(db, product, direction, payload)
        _check_expected_cartons(product, packaging, payload.expected_carton_count)
        customer = (
            resolve_or_create_customer(
                db,
                customer_id=payload.customer_id,
                customer_name=payload.customer_name,
            )
            if direction == "OUT"
            else None
        )
        movement = _apply_packaging_movement(
            db,
            product=product,
            packaging=packaging,
            direction=direction,
            quantity=payload.quantity,
            customer_id=customer.id if customer is not None else None,
            outbound_date=payload.outbound_date if direction == "OUT" else None,
            remark=payload.remark,
            idempotency_key=dedup_key,
            payload_hash=payload_hash,
        )
        movement_id = movement.id
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise DomainError("库存操作未能保存，请重试。", status_code=409) from error
    except Exception:
        db.rollback()
        raise

    return _reload_movement(db, movement_id)


def create_stock_adjustment(
    db: Session,
    *,
    product_id: int,
    payload: StockAdjustmentCreate,
) -> InventoryMovement:
    """Set one packaging to the counted stock and record the delta."""
    dedup_key = f"mv:{payload.idempotency_key}" if payload.idempotency_key else None
    payload_hash = (
        _hash_json(
            {
                "movement_type": "ADJUST",
                "product_id": product_id,
                "product_packaging_id": payload.product_packaging_id,
                "actual_carton_count": payload.actual_carton_count,
                "remark": payload.remark,
            }
        )
        if dedup_key is not None
        else None
    )

    begin_write_transaction(db)
    try:
        if dedup_key is not None and payload_hash is not None:
            replayed_id = _find_existing_movement(
                db, dedup_key=dedup_key, payload_hash=payload_hash
            )
            if replayed_id is not None:
                return _reload_movement(db, replayed_id)

        product = db.scalar(
            select(Product)
            .options(selectinload(Product.packagings))
            .where(Product.id == product_id)
        )
        if product is None:
            raise DomainError("商品不存在。", status_code=404)

        packaging = next(
            (row for row in product.packagings if row.id == payload.product_packaging_id),
            None,
        )
        if packaging is None:
            raise DomainError("product_packaging_id 不属于该商品。", status_code=422)

        _check_expected_cartons(product, packaging, payload.expected_carton_count)
        before = packaging.carton_count
        after = payload.actual_carton_count
        if before == after:
            raise DomainError("实际库存与当前库存一致，无需调整。", status_code=409)

        packaging.carton_count = after
        movement = InventoryMovement(
            product_id=product.id,
            product_packaging_id=packaging.id,
            warehouse_id=product.warehouse_id,
            movement_type="ADJUST",
            quantity=abs(after - before),
            before_carton_count=before,
            after_carton_count=after,
            packing_qty_snapshot=packaging.packing_qty,
            stock_unit_type_snapshot=packaging.stock_unit_type,
            unit_snapshot=product.unit,
            remark=payload.remark,
            idempotency_key=dedup_key,
            payload_hash=payload_hash,
        )
        db.add(movement)
        db.flush()
        movement_id = movement.id
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise DomainError("库存操作未能保存，请重试。", status_code=409) from error
    except Exception:
        db.rollback()
        raise

    return _reload_movement(db, movement_id)


def get_batch_stock_out_preview(
    db: Session,
    *,
    product_ids: list[int],
) -> BatchStockOutPreviewRead:
    products = db.scalars(
        select(Product)
        .options(
            selectinload(Product.packagings),
            selectinload(Product.warehouse),
        )
        .where(Product.id.in_(product_ids))
    ).all()
    products_by_id = {product.id: product for product in products}
    missing = [pid for pid in product_ids if pid not in products_by_id]
    if missing:
        raise DomainError("所选商品已不存在，请返回商品库存后重新选择。", status_code=404)

    return BatchStockOutPreviewRead(
        products=[
            BatchStockOutProductRead(
                product_id=product.id,
                product_code=product.product_code,
                is_active=product.is_active,
                image_path=product.image_path,
                size=product.size,
                unit=product.unit,
                warehouse_id=product.warehouse_id,
                warehouse_name=product.warehouse_name,
                packagings=[
                    BatchStockOutPackagingRead(
                        id=packaging.id,
                        stock_unit_type=packaging.stock_unit_type,
                        packing_qty=packaging.packing_qty,
                        carton_count=packaging.carton_count,
                        carton_length_cm=packaging.carton_length_cm,
                        carton_width_cm=packaging.carton_width_cm,
                        carton_height_cm=packaging.carton_height_cm,
                        sort_order=packaging.sort_order,
                    )
                    for packaging in product.packagings
                ],
            )
            for product in (products_by_id[pid] for pid in product_ids)
        ]
    )


def _resolve_batch_dedup_key(payload: BatchStockOutCommitRequest) -> str | None:
    if payload.outbound_task_id:
        return f"task:{payload.outbound_task_id}"
    if payload.idempotency_key:
        return f"req:{payload.idempotency_key}"
    return None


def _batch_commit_item_hash_dict(item) -> dict:
    row = {
        "product_id": item.product_id,
        "product_packaging_id": item.product_packaging_id,
        "quantity": item.quantity,
    }
    if item.carton_length_cm is not None:
        row["carton_dims"] = [
            str(item.carton_length_cm),
            str(item.carton_width_cm),
            str(item.carton_height_cm),
        ]
    return row


def _batch_commit_payload_hash(payload: BatchStockOutCommitRequest) -> str:
    canonical: dict = {
        "items": sorted(
            (_batch_commit_item_hash_dict(item) for item in payload.items),
            key=lambda row: (row["product_id"], row["product_packaging_id"]),
        ),
        "remark": payload.remark,
    }
    if payload.customer_id is not None:
        canonical["customer_id"] = payload.customer_id
    if payload.customer_name is not None:
        canonical["customer_name"] = payload.customer_name
    if payload.outbound_date is not None:
        canonical["outbound_date"] = payload.outbound_date.isoformat()
    return _hash_json(canonical)


def commit_batch_stock_out(
    db: Session,
    *,
    payload: BatchStockOutCommitRequest,
) -> BatchStockOutCommitRead:
    """Apply every batch outbound line under one database write transaction."""
    dedup_key = _resolve_batch_dedup_key(payload)
    payload_hash = _batch_commit_payload_hash(payload) if dedup_key is not None else ""

    begin_write_transaction(db)
    try:
        if dedup_key is not None:
            existing = db.scalar(
                select(BatchOutboundCommit).where(BatchOutboundCommit.idempotency_key == dedup_key)
            )
            if existing is not None:
                db.rollback()
                if existing.payload_hash == payload_hash:
                    return BatchStockOutCommitRead(
                        movement_count=existing.movement_count,
                        total_cartons=existing.total_cartons,
                        total_loose_qty=existing.total_loose_qty,
                    )
                raise DomainError(
                    "该出库任务或请求已提交过出库，但本次提交的明细或备注与原记录不一致，请先核查库存流水后再操作。",
                    status_code=409,
                )

        product_ids = list(dict.fromkeys(item.product_id for item in payload.items))
        products = db.scalars(
            select(Product)
            .options(selectinload(Product.packagings))
            .where(Product.id.in_(product_ids))
        ).all()
        products_by_id = {product.id: product for product in products}
        missing = [pid for pid in product_ids if pid not in products_by_id]
        if missing:
            raise DomainError("所选商品已不存在，请返回商品库存后重新选择。", status_code=404)

        customer = resolve_or_create_customer(
            db,
            customer_id=payload.customer_id,
            customer_name=payload.customer_name,
        )
        customer_id = customer.id if customer is not None else None

        movements: list[InventoryMovement] = []
        for item in payload.items:
            product = products_by_id[item.product_id]
            packaging = next(
                (row for row in product.packagings if row.id == item.product_packaging_id),
                None,
            )
            if packaging is None:
                raise DomainError("包装规格已变化，请刷新工作台后重试。", status_code=409)
            _check_expected_cartons(product, packaging, item.expected_carton_count)
            if item.carton_length_cm is not None:
                if packaging.stock_unit_type == "loose":
                    raise DomainError("散件库存不能填写外箱尺寸。", status_code=422)
                packaging.carton_length_cm = item.carton_length_cm
                packaging.carton_width_cm = item.carton_width_cm
                packaging.carton_height_cm = item.carton_height_cm
                product.updated_at = utc_now()
            movements.append(
                _apply_packaging_movement(
                    db,
                    product=product,
                    packaging=packaging,
                    direction="OUT",
                    quantity=item.quantity,
                    customer_id=customer_id,
                    outbound_date=payload.outbound_date,
                    remark=payload.remark,
                )
            )
        movement_count = len(movements)
        total_cartons = sum(
            movement.quantity
            for movement in movements
            if movement.stock_unit_type_snapshot == "carton"
        )
        total_loose_qty = sum(
            movement.quantity
            for movement in movements
            if movement.stock_unit_type_snapshot == "loose"
        )
        if dedup_key is not None:
            db.add(
                BatchOutboundCommit(
                    idempotency_key=dedup_key,
                    payload_hash=payload_hash,
                    movement_count=movement_count,
                    total_cartons=total_cartons,
                    total_loose_qty=total_loose_qty,
                )
            )
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise DomainError("库存已发生变化，批量出库未执行，请刷新工作台后重试。", status_code=409) from error
    except Exception:
        db.rollback()
        raise

    return BatchStockOutCommitRead(
        movement_count=movement_count,
        total_cartons=total_cartons,
        total_loose_qty=total_loose_qty,
    )


def list_inventory_movements(
    db: Session,
    *,
    page: int = 1,
    page_size: int = 20,
    product_id: int | None = None,
    product_packaging_id: int | None = None,
    movement_type: Literal["IN", "OUT", "ADJUST"] | None = None,
    search: str | None = None,
    warehouse_id: int | None = None,
    customer_id: int | None = None,
    unattributed_only: bool = False,
    start_date: date | None = None,
    end_date: date | None = None,
) -> InventoryMovementListRead:
    filters = []
    if product_id is not None:
        filters.append(InventoryMovement.product_id == product_id)
    if product_packaging_id is not None:
        filters.append(InventoryMovement.product_packaging_id == product_packaging_id)
    if movement_type is not None:
        filters.append(InventoryMovement.movement_type == movement_type)
    if customer_id is not None:
        filters.append(InventoryMovement.customer_id == customer_id)
    if unattributed_only:
        filters.append(InventoryMovement.movement_type == "OUT")
        filters.append(InventoryMovement.customer_id.is_(None))
    if search is not None and search.strip():
        pattern = f"%{search.strip()}%"
        filters.append(
            InventoryMovement.product.has(
                or_(
                    Product.product_code.ilike(pattern),
                    Product.original_product_code.ilike(pattern),
                )
            )
        )
    if warehouse_id is not None:
        filters.append(InventoryMovement.warehouse_id == warehouse_id)
    if start_date is not None:
        start_utc = (
            datetime.combine(start_date, time.min, tzinfo=BEIJING)
            .astimezone(timezone.utc)
            .replace(tzinfo=None)
        )
        filters.append(InventoryMovement.created_at >= start_utc)
    if end_date is not None:
        end_utc = (
            datetime.combine(end_date + timedelta(days=1), time.min, tzinfo=BEIJING)
            .astimezone(timezone.utc)
            .replace(tzinfo=None)
        )
        filters.append(InventoryMovement.created_at < end_utc)

    statement = select(InventoryMovement).options(
        joinedload(InventoryMovement.product),
        joinedload(InventoryMovement.warehouse),
        joinedload(InventoryMovement.customer),
    )
    count_statement = select(func.count(InventoryMovement.id))
    if filters:
        statement = statement.where(*filters)
        count_statement = count_statement.where(*filters)

    total = db.scalar(count_statement) or 0
    items = list(
        db.scalars(
            statement.order_by(InventoryMovement.created_at.desc(), InventoryMovement.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all()
    )
    return InventoryMovementListRead(items=items, total=total, page=page, page_size=page_size)


def update_movement_attribution(
    db: Session,
    *,
    movement_id: int,
    payload: InventoryMovementAttributionUpdate,
) -> InventoryMovement:
    """Update customer, outbound_date, or remark on an existing OUT movement without touching stock."""
    begin_write_transaction(db)
    try:
        movement = db.get(InventoryMovement, movement_id)
        if movement is None:
            raise DomainError("库存流水不存在。", status_code=404)
        if movement.movement_type != "OUT":
            raise DomainError("仅出库流水支持修改客户归属与出库日期。", status_code=409)

        if {"customer_id", "customer_name"} & payload.model_fields_set:
            if payload.customer_id is None and payload.customer_name is None:
                movement.customer_id = None
            else:
                customer = resolve_or_create_customer(
                    db,
                    customer_id=payload.customer_id,
                    customer_name=payload.customer_name,
                )
                movement.customer_id = customer.id if customer is not None else None

        if "outbound_date" in payload.model_fields_set:
            movement.outbound_date = payload.outbound_date
        if "remark" in payload.model_fields_set:
            movement.remark = payload.remark

        db.commit()
    except Exception:
        db.rollback()
        raise

    return _reload_movement(db, movement_id)


def batch_update_movement_attribution(
    db: Session,
    *,
    payload: BatchMovementAttributionUpdate,
) -> int:
    """Batch-assign customer and/or outbound_date on existing OUT movements without touching stock."""
    movement_ids = list(dict.fromkeys(payload.movement_ids))
    update_customer = bool({"customer_id", "customer_name"} & payload.model_fields_set)
    update_date = "outbound_date" in payload.model_fields_set

    begin_write_transaction(db)
    try:
        movements = list(
            db.scalars(
                select(InventoryMovement).where(InventoryMovement.id.in_(movement_ids))
            ).all()
        )
        if len(movements) != len(movement_ids):
            raise DomainError("部分库存流水不存在，请刷新后重试。", status_code=404)
        if any(m.movement_type != "OUT" for m in movements):
            raise DomainError("仅出库流水支持批量修改客户归属与出库日期。", status_code=409)

        resolved_customer_id: int | None = None
        if update_customer and (payload.customer_id is not None or payload.customer_name is not None):
            customer = resolve_or_create_customer(
                db,
                customer_id=payload.customer_id,
                customer_name=payload.customer_name,
            )
            resolved_customer_id = customer.id if customer is not None else None

        for movement in movements:
            if update_customer:
                movement.customer_id = resolved_customer_id
            if update_date:
                movement.outbound_date = payload.outbound_date

        db.commit()
    except Exception:
        db.rollback()
        raise

    return len(movements)


def _apply_packaging_movement(
    db: Session,
    *,
    product: Product,
    packaging: ProductPackaging,
    direction: MovementDirection,
    quantity: int,
    remark: str | None,
    customer_id: int | None = None,
    outbound_date: date | None = None,
    idempotency_key: str | None = None,
    payload_hash: str | None = None,
) -> InventoryMovement:
    if not product.is_active:
        raise DomainError("已停用商品不能进行入库或出库。", status_code=409)

    before = packaging.carton_count
    after = before + quantity if direction == "IN" else before - quantity

    packaging.carton_count = after
    movement = InventoryMovement(
        product_id=product.id,
        product_packaging_id=packaging.id,
        warehouse_id=product.warehouse_id,
        customer_id=customer_id,
        outbound_date=outbound_date,
        movement_type=direction,
        quantity=quantity,
        before_carton_count=before,
        after_carton_count=after,
        packing_qty_snapshot=packaging.packing_qty,
        stock_unit_type_snapshot=packaging.stock_unit_type,
        unit_snapshot=product.unit,
        remark=remark,
        idempotency_key=idempotency_key,
        payload_hash=payload_hash,
    )
    db.add(movement)
    db.flush()
    return movement


def _resolve_packaging(
    db: Session,
    product: Product,
    direction: MovementDirection,
    payload: StockMovementCreate,
) -> ProductPackaging:
    if payload.product_packaging_id is not None:
        packaging = next(
            (row for row in product.packagings if row.id == payload.product_packaging_id),
            None,
        )
        if packaging is None:
            raise DomainError("product_packaging_id 不属于该商品。", status_code=422)
        if (
            payload.stock_unit_type is not None
            and packaging.stock_unit_type != payload.stock_unit_type
        ):
            raise DomainError("所选包装规格与库存单位类型不匹配。", status_code=422)
        return packaging

    if payload.stock_unit_type == "loose":
        existing_loose = next(
            (row for row in product.packagings if row.stock_unit_type == "loose"),
            None,
        )
        if existing_loose is not None:
            return existing_loose
        if direction == "OUT":
            raise DomainError("该商品尚未建立散件库存，无法按散件出库。", status_code=422)
        packaging = ProductPackaging(
            product_id=product.id,
            stock_unit_type="loose",
            packing_qty=None,
            carton_count=0,
            sort_order=max((row.sort_order for row in product.packagings), default=-1) + 1,
        )
        db.add(packaging)
        db.flush()
        return packaging

    if direction == "OUT":
        raise DomainError("出库必须选择已有包装规格。", status_code=422)
    if payload.packing_qty is None:
        raise DomainError("入库请选择已有包装规格或填写新的装箱数。", status_code=422)

    existing = next(
        (
            row
            for row in product.packagings
            if row.stock_unit_type == "carton" and row.packing_qty == payload.packing_qty
        ),
        None,
    )
    if existing is not None:
        return existing

    packaging = ProductPackaging(
        product_id=product.id,
        stock_unit_type="carton",
        packing_qty=payload.packing_qty,
        carton_count=0,
        sort_order=max((row.sort_order for row in product.packagings), default=-1) + 1,
    )
    db.add(packaging)
    db.flush()
    return packaging


def _reload_movement(db: Session, movement_id: int) -> InventoryMovement:
    refreshed = db.scalar(
        select(InventoryMovement)
        .options(
            joinedload(InventoryMovement.product),
            joinedload(InventoryMovement.warehouse),
            joinedload(InventoryMovement.customer),
        )
        .where(InventoryMovement.id == movement_id)
    )
    assert refreshed is not None
    return refreshed
