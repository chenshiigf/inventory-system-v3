"""Monthly product code allocation (Beijing YYMMNN) and list ordering."""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

from app.errors import DomainError
from app.models import Product, ProductCodeMonth


BEIJING = timezone(timedelta(hours=8))
MAX_SEQUENCE = 2**63 - 2


def product_creation_time() -> datetime:
    return datetime.now(timezone.utc)


def format_code_component(number: int, minimum_width: int = 2) -> str:
    if number < 1:
        raise ValueError("Code components must be positive")
    return str(number).zfill(minimum_width)


def allocate_product_code(db: Session, *, created_at: datetime) -> str:
    """Allocate next YYMMNN code under caller's BEGIN IMMEDIATE transaction."""
    return allocate_product_codes(db, 1, created_at=created_at)[0]


def allocate_product_codes(db: Session, count: int, *, created_at: datetime) -> list[str]:
    """Atomically allocate `count` sequential YYMMNN codes under BEGIN IMMEDIATE."""
    if count < 1:
        raise ValueError("count must be positive")
    if created_at.tzinfo is None:
        raise DomainError("建档时间必须包含时区", status_code=409)
    local_time = created_at.astimezone(BEIJING)
    if not 2000 <= local_time.year <= 2099:
        raise DomainError("当前编号规则仅支持 2000 至 2099 年", status_code=409)

    period = local_time.strftime("%Y%m")
    prefix = local_time.strftime("%y%m")

    # Preserve existing high-water mark in case historical/migrated rows exist for this month.
    largest = 0
    existing_codes = db.scalars(
        select(Product.product_code).where(Product.product_code.startswith(prefix))
    ).all()
    for code in existing_codes:
        if code and re.fullmatch(r"[0-9]{6,64}", code):
            largest = max(largest, int(code[4:]))
    if largest + count > MAX_SEQUENCE:
        raise DomainError("本月编号流水号超出安全范围", status_code=409)

    statement = insert(ProductCodeMonth).values(
        period_ym=period,
        next_sequence=largest + count + 1,
    )
    start_sequence = db.scalar(
        statement.on_conflict_do_update(
            index_elements=[ProductCodeMonth.period_ym],
            set_={
                "next_sequence": func.max(ProductCodeMonth.next_sequence, largest + 1) + count
            },
            where=ProductCodeMonth.next_sequence <= MAX_SEQUENCE - count + 1,
        ).returning(ProductCodeMonth.next_sequence - count)
    )
    if start_sequence is None:
        raise DomainError("本月编号流水号超出安全范围", status_code=409)
    return [prefix + format_code_component(start_sequence + offset) for offset in range(count)]


def product_code_ordering():
    """Order 25xxxx and YYMMNN/YYMM100+ codes cleanly by (prefix4, length, code, id)."""
    code = Product.product_code
    return (
        code.is_(None).asc(),
        func.substr(code, 1, 4).asc(),
        func.length(code).asc(),
        code.asc(),
        Product.id.asc(),
    )
