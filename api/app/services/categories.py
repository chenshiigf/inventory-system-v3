"""Two-level category business logic (no legacy category codes)."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import begin_write_transaction
from app.errors import DomainError
from app.models import Category, Product, Warehouse, utc_now
from app.schemas import CategoryCreate, CategoryTreeNode, CategoryUpdate


def list_categories(db: Session, *, warehouse_id: int | None = None) -> list[CategoryTreeNode]:
    categories = list(
        db.scalars(select(Category).order_by(Category.sort_order.asc(), Category.id.asc())).all()
    )

    if warehouse_id is not None:
        if db.get(Warehouse, warehouse_id) is None:
            raise DomainError("仓库不存在。", status_code=404)

        used_category_ids = set(
            db.scalars(
                select(Product.category_id)
                .where(
                    Product.warehouse_id == warehouse_id,
                    Product.category_id.is_not(None),
                )
                .distinct()
            ).all()
        )
        categories_by_id = {category.id: category for category in categories}
        included_ids = set(used_category_ids)
        for category_id in used_category_ids:
            category = categories_by_id.get(category_id)
            if category is not None and category.parent_id is not None:
                included_ids.add(category.parent_id)
        categories = [category for category in categories if category.id in included_ids]

    nodes = {
        category.id: CategoryTreeNode(
            id=category.id,
            name=category.name,
            parent_id=category.parent_id,
            sort_order=category.sort_order,
            children=[],
        )
        for category in categories
    }
    roots: list[CategoryTreeNode] = []
    for category in categories:
        node = nodes[category.id]
        if category.parent_id is None:
            roots.append(node)
        else:
            parent = nodes.get(category.parent_id)
            if parent is not None:
                parent.children.append(node)
    return roots


def create_category(db: Session, payload: CategoryCreate) -> Category:
    begin_write_transaction(db)
    try:
        _validate_parent(db, payload.parent_id)
        _ensure_name_available(db, payload.name, payload.parent_id)
        category = Category(
            name=payload.name,
            parent_id=payload.parent_id,
            sort_order=payload.sort_order,
        )
        db.add(category)
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise DomainError("同级分类下已存在相同名称。", status_code=409) from error
    except Exception:
        db.rollback()
        raise
    db.refresh(category)
    return category


def update_category(db: Session, category_id: int, payload: CategoryUpdate) -> Category:
    begin_write_transaction(db)
    try:
        category = db.get(Category, category_id)
        if category is None:
            raise DomainError("分类不存在。", status_code=404)
        _ensure_name_available(
            db,
            payload.name,
            category.parent_id,
            exclude_category_id=category.id,
        )
        category.name = payload.name
        category.updated_at = utc_now()
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise DomainError("同级分类下已存在相同名称。", status_code=409) from error
    except Exception:
        db.rollback()
        raise
    db.refresh(category)
    return category


def delete_category(db: Session, category_id: int) -> None:
    begin_write_transaction(db)
    try:
        category = db.get(Category, category_id)
        if category is None:
            raise DomainError("分类不存在。", status_code=404)

        child_exists = db.scalar(
            select(Category.id).where(Category.parent_id == category.id).limit(1)
        )
        if child_exists is not None:
            raise DomainError("该分类下仍有子分类，请先删除子分类。", status_code=409)

        product_exists = db.scalar(
            select(Product.id).where(Product.category_id == category.id).limit(1)
        )
        if product_exists is not None:
            raise DomainError("该分类仍有关联商品，无法删除。", status_code=409)

        db.delete(category)
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise DomainError("该分类仍有关联数据，无法删除。", status_code=409) from error
    except Exception:
        db.rollback()
        raise


def _validate_parent(db: Session, parent_id: int | None) -> None:
    if parent_id is None:
        return
    parent = db.get(Category, parent_id)
    if parent is None:
        raise DomainError("上级分类不存在。", status_code=404)
    if parent.parent_id is not None:
        raise DomainError("仅支持两级分类，一级分类下才能创建小类。", status_code=422)


def _ensure_name_available(
    db: Session,
    name: str,
    parent_id: int | None,
    exclude_category_id: int | None = None,
) -> None:
    statement = select(Category.id).where(func.lower(Category.name) == name.lower())
    if parent_id is None:
        statement = statement.where(Category.parent_id.is_(None))
    else:
        statement = statement.where(Category.parent_id == parent_id)
    if exclude_category_id is not None:
        statement = statement.where(Category.id != exclude_category_id)
    if db.scalar(statement) is not None:
        raise DomainError("同级分类下已存在相同名称。", status_code=409)
