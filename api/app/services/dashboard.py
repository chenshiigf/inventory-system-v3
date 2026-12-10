"""Dashboard summary aggregation service."""

from __future__ import annotations

from sqlalchemy import and_, case, func, literal, select
from sqlalchemy.orm import Session, aliased

from app.models import Category, Product, ProductPackaging, Warehouse
from app.schemas import (
    DashboardCategoryDistributionRead,
    DashboardSummaryRead,
    DashboardWarehouseDistributionRead,
)


def _carton_sum_expr():
    return func.coalesce(
        func.sum(
            case(
                (ProductPackaging.stock_unit_type == "carton", ProductPackaging.carton_count),
                else_=0,
            )
        ),
        0,
    )


def _loose_sum_expr():
    return func.coalesce(
        func.sum(
            case(
                (ProductPackaging.stock_unit_type == "loose", ProductPackaging.carton_count),
                else_=0,
            )
        ),
        0,
    )


def get_dashboard_summary(db: Session) -> DashboardSummaryRead:
    active_product_count = (
        db.scalar(select(func.count(Product.id)).where(Product.is_active.is_(True))) or 0
    )
    total_carton_count, total_loose_qty = db.execute(
        select(_carton_sum_expr(), _loose_sum_expr())
        .select_from(ProductPackaging)
        .join(Product, Product.id == ProductPackaging.product_id)
        .where(Product.is_active.is_(True))
    ).one()
    total_carton_count = int(total_carton_count or 0)
    total_loose_qty = int(total_loose_qty or 0)

    zero_stock_subquery = (
        select(Product.id.label("product_id"))
        .outerjoin(ProductPackaging, ProductPackaging.product_id == Product.id)
        .where(Product.is_active.is_(True))
        .group_by(Product.id)
        .having(_carton_sum_expr() == 0, _loose_sum_expr() == 0)
        .subquery()
    )
    zero_stock_product_count = (
        db.scalar(select(func.count()).select_from(zero_stock_subquery)) or 0
    )

    loose_product_subquery = (
        select(Product.id.label("product_id"))
        .join(ProductPackaging, ProductPackaging.product_id == Product.id)
        .where(Product.is_active.is_(True), ProductPackaging.stock_unit_type == "loose")
        .group_by(Product.id)
        .having(func.coalesce(func.sum(ProductPackaging.carton_count), 0) != 0)
        .subquery()
    )
    loose_product_count = (
        db.scalar(select(func.count()).select_from(loose_product_subquery)) or 0
    )

    return DashboardSummaryRead(
        active_product_count=active_product_count,
        total_carton_count=total_carton_count,
        total_loose_qty=total_loose_qty,
        zero_stock_product_count=zero_stock_product_count,
        loose_product_count=loose_product_count,
        category_distribution=_get_category_distribution(db),
        warehouse_distribution=_get_warehouse_distribution(db),
    )


def _get_category_distribution(db: Session) -> list[DashboardCategoryDistributionRead]:
    child_category = aliased(Category)
    parent_category = aliased(Category)
    category_id = case(
        (parent_category.id.is_not(None), parent_category.id),
        (child_category.id.is_not(None), child_category.id),
        else_=None,
    ).label("category_id")
    category_name = func.coalesce(
        parent_category.name,
        child_category.name,
        literal("未分类"),
    ).label("category_name")
    product_count = func.count(func.distinct(Product.id)).label("product_count")
    carton_count = _carton_sum_expr().label("carton_count")
    loose_qty = _loose_sum_expr().label("loose_qty")

    rows = (
        db.execute(
            select(category_id, category_name, product_count, carton_count, loose_qty)
            .select_from(Product)
            .outerjoin(child_category, Product.category_id == child_category.id)
            .outerjoin(parent_category, child_category.parent_id == parent_category.id)
            .outerjoin(ProductPackaging, ProductPackaging.product_id == Product.id)
            .where(Product.is_active.is_(True))
            .group_by(category_id, category_name)
            .order_by(carton_count.desc(), loose_qty.desc(), category_name.asc())
        )
        .mappings()
        .all()
    )
    return [DashboardCategoryDistributionRead(**row) for row in rows]


def _get_warehouse_distribution(db: Session) -> list[DashboardWarehouseDistributionRead]:
    carton_count = _carton_sum_expr().label("carton_count")
    loose_qty = _loose_sum_expr().label("loose_qty")
    rows = (
        db.execute(
            select(
                Warehouse.id.label("warehouse_id"),
                Warehouse.name.label("warehouse_name"),
                carton_count,
                loose_qty,
            )
            .select_from(Warehouse)
            .outerjoin(
                Product,
                and_(
                    Product.warehouse_id == Warehouse.id,
                    Product.is_active.is_(True),
                ),
            )
            .outerjoin(ProductPackaging, ProductPackaging.product_id == Product.id)
            .group_by(Warehouse.id)
            .order_by(
                carton_count.desc(),
                loose_qty.desc(),
                Warehouse.sort_order.asc(),
                Warehouse.id.asc(),
            )
        )
        .mappings()
        .all()
    )
    return [DashboardWarehouseDistributionRead(**row) for row in rows]
