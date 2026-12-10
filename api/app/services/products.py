"""Product CRUD, filtering, batch editing, status changes, and quote lookup."""

from __future__ import annotations

from datetime import timezone
from decimal import Decimal
from pathlib import Path
from typing import Literal

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, joinedload, selectinload

from app.database import begin_write_transaction
from app.errors import DomainError
from app.models import Category, Product, ProductPackaging, Warehouse, utc_now
from app.schemas import (
    ProductBatchCategoryRequest,
    ProductBatchEditRequest,
    ProductCreate,
    ProductListRead,
    ProductPackagingUpdate,
    ProductUpdate,
)
from app.services import product_codes
from app.services.images import delete_unreferenced_image


def build_product_filters(
    db: Session,
    *,
    search: str | None = None,
    category_id: int | None = None,
    warehouse_id: int | None = None,
    product_status: Literal["active", "inactive", "all"] = "active",
    stock_status: Literal["all", "in_stock", "zero"] = "all",
    stock_min: int | None = None,
    stock_max: int | None = None,
) -> list:
    if stock_min is not None and stock_max is not None and stock_min > stock_max:
        raise DomainError("最少箱数不能大于最多箱数", status_code=422)

    filters = []

    normalized_search = search.strip() if search else ""
    if normalized_search:
        pattern = f"%{normalized_search}%"
        filters.append(
            or_(
                Product.product_code.ilike(pattern),
                Product.original_product_code.ilike(pattern),
                Product.size.ilike(pattern),
                Product.remark.ilike(pattern),
            )
        )

    if warehouse_id is not None:
        _validate_warehouse(db, warehouse_id)
        filters.append(Product.warehouse_id == warehouse_id)

    if category_id is not None:
        category = db.get(Category, category_id)
        if category is None:
            raise DomainError("分类不存在。", status_code=404)
        if category.parent_id is None:
            child_ids = db.scalars(
                select(Category.id).where(Category.parent_id == category.id)
            ).all()
            filters.append(Product.category_id.in_([category.id, *child_ids]))
        else:
            filters.append(Product.category_id == category.id)

    if product_status != "all":
        filters.append(Product.is_active.is_(product_status == "active"))

    total_carton_stock = (
        select(func.coalesce(func.sum(ProductPackaging.carton_count), 0))
        .where(
            ProductPackaging.product_id == Product.id,
            ProductPackaging.stock_unit_type == "carton",
        )
        .scalar_subquery()
    )
    total_loose_stock = (
        select(func.coalesce(func.sum(ProductPackaging.carton_count), 0))
        .where(
            ProductPackaging.product_id == Product.id,
            ProductPackaging.stock_unit_type == "loose",
        )
        .scalar_subquery()
    )
    if stock_min is not None or stock_max is not None:
        if stock_min == 0 and stock_max == 0:
            filters.append((total_carton_stock == 0) & (total_loose_stock == 0))
        elif stock_min == 1 and stock_max is None:
            filters.append((total_carton_stock >= 1) | (total_loose_stock >= 1))
        elif stock_min is None and stock_max == -1:
            filters.append((total_carton_stock <= -1) | (total_loose_stock <= -1))
        else:
            if stock_min is not None:
                filters.append(total_carton_stock >= stock_min)
            if stock_max is not None:
                filters.append(total_carton_stock <= stock_max)
    elif stock_status == "in_stock":
        filters.append((total_carton_stock > 0) | (total_loose_stock > 0))
    elif stock_status == "zero":
        filters.append((total_carton_stock == 0) & (total_loose_stock == 0))

    return filters


def list_products(
    db: Session,
    *,
    page: int = 1,
    page_size: int = 20,
    search: str | None = None,
    category_id: int | None = None,
    warehouse_id: int | None = None,
    product_status: Literal["active", "inactive", "all"] = "active",
    stock_status: Literal["all", "in_stock", "zero"] = "all",
    stock_min: int | None = None,
    stock_max: int | None = None,
) -> ProductListRead:
    filters = build_product_filters(
        db,
        search=search,
        category_id=category_id,
        warehouse_id=warehouse_id,
        product_status=product_status,
        stock_status=stock_status,
        stock_min=stock_min,
        stock_max=stock_max,
    )

    statement = select(Product).options(selectinload(Product.packagings))
    count_statement = select(func.count(Product.id))
    if filters:
        statement = statement.where(*filters)
        count_statement = count_statement.where(*filters)

    total = db.scalar(count_statement) or 0
    items = list(
        db.scalars(
            statement.order_by(*product_codes.product_code_ordering())
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all()
    )
    return ProductListRead(items=items, total=total, page=page, page_size=page_size)


def get_product_detail(db: Session, product_id: int) -> Product:
    product = db.scalar(
        select(Product)
        .options(
            selectinload(Product.packagings),
            joinedload(Product.category),
            joinedload(Product.warehouse),
        )
        .where(Product.id == product_id)
    )
    if product is None:
        raise DomainError("商品不存在。", status_code=404)
    return product


def create_product(db: Session, payload: ProductCreate) -> Product:
    begin_write_transaction(db)
    try:
        _validate_second_level_category(db, payload.category_id)
        _validate_warehouse(db, payload.warehouse_id)
        created_at = product_codes.product_creation_time()
        product = Product(
            **payload.model_dump(exclude={"packagings"}),
            created_at=created_at.astimezone(timezone.utc).replace(tzinfo=None),
            packagings=[
                ProductPackaging(
                    stock_unit_type=packaging.stock_unit_type,
                    packing_qty=packaging.packing_qty,
                    carton_count=0,
                    carton_length_cm=(
                        None if packaging.stock_unit_type == "loose" else packaging.carton_length_cm
                    ),
                    carton_width_cm=(
                        None if packaging.stock_unit_type == "loose" else packaging.carton_width_cm
                    ),
                    carton_height_cm=(
                        None if packaging.stock_unit_type == "loose" else packaging.carton_height_cm
                    ),
                    sort_order=sort_order,
                )
                for sort_order, packaging in enumerate(payload.packagings)
            ],
        )
        product.product_code = product_codes.allocate_product_code(db, created_at=created_at)
        db.add(product)
        db.flush()
        product_id = product.id
        db.commit()
    except Exception:
        db.rollback()
        raise

    return _reload_product(db, product_id)


def update_product(
    db: Session,
    product_id: int,
    payload: ProductUpdate,
    *,
    uploads_dir: Path | None = None,
) -> Product:
    begin_write_transaction(db)
    old_image_path: str | None = None
    image_changed = False
    try:
        product = db.scalar(
            select(Product)
            .options(selectinload(Product.packagings))
            .where(Product.id == product_id)
        )
        if product is None:
            raise DomainError("商品不存在。", status_code=404)

        updates = payload.model_dump(exclude_unset=True, exclude={"packagings"})
        if "category_id" in updates:
            _validate_second_level_category(db, updates["category_id"])
        if "warehouse_id" in updates:
            _validate_warehouse(db, updates["warehouse_id"])

        old_image_path = product.image_path
        if "image_path" in updates and updates["image_path"] != old_image_path:
            image_changed = True

        if payload.packagings is not None:
            _update_product_packagings(db, product, payload.packagings)

        for field_name, value in updates.items():
            setattr(product, field_name, value)
        product.updated_at = utc_now()
        db.commit()
    except Exception:
        db.rollback()
        raise

    if image_changed and old_image_path and uploads_dir is not None:
        delete_unreferenced_image(db, uploads_dir, old_image_path)

    return _reload_product(db, product_id)


def set_product_active(db: Session, product_id: int, *, is_active: bool) -> Product:
    begin_write_transaction(db)
    try:
        product = db.scalar(
            select(Product)
            .options(selectinload(Product.packagings))
            .where(Product.id == product_id)
        )
        if product is None:
            raise DomainError("商品不存在。", status_code=404)
        product.is_active = is_active
        product.updated_at = utc_now()
        db.commit()
    except Exception:
        db.rollback()
        raise
    return _reload_product(db, product_id)


def batch_update_category(db: Session, payload: ProductBatchCategoryRequest) -> int:
    begin_write_transaction(db)
    try:
        _validate_second_level_category(db, payload.category_id)
        products = _get_batch_products(db, payload.product_ids)
        updated_at = utc_now()
        for product in products:
            product.category_id = payload.category_id
            product.updated_at = updated_at
        db.commit()
        return len(products)
    except Exception:
        db.rollback()
        raise


def batch_set_active(db: Session, product_ids: list[int], *, is_active: bool) -> int:
    begin_write_transaction(db)
    try:
        products = _get_batch_products(db, product_ids)
        invalid_products = [product for product in products if product.is_active == is_active]
        if invalid_products:
            action = "启用" if is_active else "停用"
            expected = "已停用" if is_active else "在用"
            raise DomainError(
                f"批量{action}要求所选商品全部为{expected}状态",
                status_code=409,
            )
        updated_at = utc_now()
        for product in products:
            product.is_active = is_active
            product.updated_at = updated_at
        db.commit()
        return len(products)
    except Exception:
        db.rollback()
        raise


def batch_edit_products(db: Session, payload: ProductBatchEditRequest) -> int:
    begin_write_transaction(db)
    try:
        edited_ids = [item.product_id for item in payload.items]
        if len(edited_ids) != len(set(edited_ids)):
            raise DomainError("本页修改包含重复的商品 ID。", status_code=422)

        products = {
            product.id: product
            for product in _get_batch_products(db, edited_ids, with_packagings=True)
        }
        product_changes: list[tuple[Product, dict]] = []
        qty_changes: list[tuple[ProductPackaging, int | None]] = []
        dim_changes: list[
            tuple[ProductPackaging, tuple[Decimal | None, Decimal | None, Decimal | None]]
        ] = []
        stocked_products: list[str] = []

        for item in payload.items:
            product = products[item.product_id]
            label = product.product_code or f"ID {product.id}"
            if product.updated_at != item.updated_at:
                raise DomainError(
                    f"商品 {label} 的资料已变更，请刷新商品列表后重试。",
                    status_code=409,
                )

            fields = {
                name: value
                for name, value in item.product_changes().items()
                if getattr(product, name) != value
            }
            packagings = {row.id: row for row in product.packagings}
            carton_packagings = [row for row in product.packagings if row.stock_unit_type == "carton"]
            quantities = {row.id: row.packing_qty for row in carton_packagings}
            seen: set[int] = set()
            changed_qty_packagings: list[tuple[ProductPackaging, int | None]] = []
            changed_dim_packagings: list[
                tuple[ProductPackaging, tuple[Decimal | None, Decimal | None, Decimal | None]]
            ] = []

            for change in item.packagings:
                if change.id in seen:
                    raise DomainError(
                        f"商品 {label} 的包装 ID {change.id} 重复。",
                        status_code=422,
                    )
                seen.add(change.id)
                row = packagings.get(change.id)
                if row is None:
                    raise DomainError(
                        f"商品 {label} 的包装 ID {change.id} 已变更，请刷新商品列表后重试。",
                        status_code=409,
                    )
                if row.stock_unit_type == "loose":
                    raise DomainError(
                        f"商品 {label} 的散件库存不支持设置装箱数或外箱尺寸。",
                        status_code=422,
                    )

                if change.has_qty_edit:
                    if row.packing_qty != change.previous_packing_qty:
                        raise DomainError(
                            f"商品 {label} 的包装 ID {change.id} 或原装箱数已变更，请刷新商品列表后重试。",
                            status_code=409,
                        )
                    if row.packing_qty != change.packing_qty:
                        if change.packing_qty is None and len(carton_packagings) > 1:
                            raise DomainError(
                                f"商品 {label} 有多个包装，包装 ID {change.id} 的装箱数不能为空。",
                                status_code=422,
                            )
                        quantities[row.id] = change.packing_qty
                        changed_qty_packagings.append((row, change.packing_qty))

                if change.has_dim_edit:
                    next_dims = (
                        change.carton_length_cm,
                        change.carton_width_cm,
                        change.carton_height_cm,
                    )
                    cur_dims = (
                        row.carton_length_cm,
                        row.carton_width_cm,
                        row.carton_height_cm,
                    )
                    if next_dims != cur_dims:
                        changed_dim_packagings.append((row, next_dims))

            if changed_qty_packagings:
                filled_quantities = [qty for qty in quantities.values() if qty is not None]
                if len(filled_quantities) != len(set(filled_quantities)):
                    raise DomainError(f"商品 {label} 的装箱数不能重复。", status_code=422)
                if any(row.carton_count != 0 for row, _ in changed_qty_packagings):
                    stocked_products.append(label)

            if fields or changed_qty_packagings or changed_dim_packagings:
                product_changes.append((product, fields))
                qty_changes.extend(changed_qty_packagings)
                dim_changes.extend(changed_dim_packagings)

        if stocked_products and not payload.confirm_stocked_packing:
            raise DomainError(
                {
                    "code": "confirm_stocked_packing",
                    "message": f"商品 {', '.join(stocked_products)} 的包装有库存，请确认装箱数纠错后提交。",
                },
                status_code=409,
            )

        # Clear changed packing_qty values together so swapping two packagings cannot hit UNIQUE.
        if qty_changes:
            for row, _ in qty_changes:
                row.packing_qty = None
            db.flush()
            for row, quantity in qty_changes:
                row.packing_qty = quantity

        for row, (length_cm, width_cm, height_cm) in dim_changes:
            row.carton_length_cm = length_cm
            row.carton_width_cm = width_cm
            row.carton_height_cm = height_cm

        updated_at = utc_now()
        for product, fields in product_changes:
            for name, value in fields.items():
                setattr(product, name, value)
            product.updated_at = updated_at

        db.commit()
        return len(product_changes)
    except Exception:
        db.rollback()
        raise


def get_products_for_quote(db: Session, product_ids: list[int]) -> list[Product]:
    return _get_batch_products(db, product_ids, with_packagings=True, in_list_order=True)


def _reload_product(db: Session, product_id: int) -> Product:
    refreshed = db.scalar(
        select(Product)
        .options(selectinload(Product.packagings))
        .where(Product.id == product_id)
    )
    assert refreshed is not None
    return refreshed


def _get_batch_products(
    db: Session,
    product_ids: list[int],
    *,
    with_packagings: bool = False,
    in_list_order: bool = False,
) -> list[Product]:
    unique_ids = list(dict.fromkeys(product_ids))
    statement = select(Product).where(Product.id.in_(unique_ids))
    if with_packagings:
        statement = statement.options(selectinload(Product.packagings))
    if in_list_order:
        statement = statement.order_by(*product_codes.product_code_ordering())
    products = list(db.scalars(statement).all())
    by_id = {product.id: product for product in products}
    missing = [pid for pid in unique_ids if pid not in by_id]
    if missing:
        missing_str = ", ".join(str(pid) for pid in missing)
        raise DomainError(f"商品不存在：{missing_str}", status_code=404)
    return products if in_list_order else [by_id[pid] for pid in unique_ids]


def _update_product_packagings(
    db: Session,
    product: Product,
    packagings: list[ProductPackagingUpdate],
) -> None:
    existing_by_id = {packaging.id: packaging for packaging in product.packagings}
    incoming_ids = {packaging.id for packaging in packagings if packaging.id is not None}

    if incoming_ids - existing_by_id.keys():
        raise DomainError("packaging id does not belong to this product", status_code=422)
    if len(incoming_ids) != sum(packaging.id is not None for packaging in packagings):
        raise DomainError("packagings cannot contain duplicate ids", status_code=422)

    removed_with_stock = next(
        (
            packaging
            for packaging in product.packagings
            if packaging.id not in incoming_ids and packaging.carton_count != 0
        ),
        None,
    )
    if removed_with_stock is not None:
        raise DomainError("包装规格当前库存不为 0，请先盘点调整为 0 后再删除", status_code=409)

    for incoming in packagings:
        if incoming.id is not None:
            existing = existing_by_id[incoming.id]
            if existing.stock_unit_type != incoming.stock_unit_type and existing.carton_count != 0:
                raise DomainError("包装规格当前库存不为 0，不能切换箱装与散件方式。", status_code=409)

    for packaging in existing_by_id.values():
        if packaging.id not in incoming_ids:
            db.delete(packaging)
    for incoming in packagings:
        if incoming.id is not None:
            existing = existing_by_id[incoming.id]
            if existing.stock_unit_type == "loose" and incoming.stock_unit_type == "carton":
                existing.stock_unit_type = "carton"
            if existing.packing_qty != incoming.packing_qty:
                existing.packing_qty = None
    db.flush()

    updated_packagings: list[ProductPackaging] = []
    for sort_order, incoming in enumerate(packagings):
        is_loose = incoming.stock_unit_type == "loose"
        length_cm = None if is_loose else incoming.carton_length_cm
        width_cm = None if is_loose else incoming.carton_width_cm
        height_cm = None if is_loose else incoming.carton_height_cm
        if incoming.id is not None:
            packaging = existing_by_id[incoming.id]
            packaging.stock_unit_type = incoming.stock_unit_type
            packaging.packing_qty = None if is_loose else incoming.packing_qty
            packaging.carton_length_cm = length_cm
            packaging.carton_width_cm = width_cm
            packaging.carton_height_cm = height_cm
            packaging.sort_order = sort_order
        else:
            packaging = ProductPackaging(
                stock_unit_type=incoming.stock_unit_type,
                packing_qty=None if is_loose else incoming.packing_qty,
                carton_count=0,
                carton_length_cm=length_cm,
                carton_width_cm=width_cm,
                carton_height_cm=height_cm,
                sort_order=sort_order,
            )
        updated_packagings.append(packaging)
    product.packagings = updated_packagings


def _validate_second_level_category(db: Session, category_id: int | None) -> None:
    if category_id is None:
        return
    category = db.get(Category, category_id)
    if category is None:
        raise DomainError("所选分类不存在。", status_code=422)
    if category.parent_id is None:
        raise DomainError("商品必须关联到二级分类。", status_code=422)


def _validate_warehouse(db: Session, warehouse_id: int | None) -> None:
    if warehouse_id is None:
        return
    if db.get(Warehouse, warehouse_id) is None:
        raise DomainError("所选仓库不存在。", status_code=422)
