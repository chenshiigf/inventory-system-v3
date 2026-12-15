"""Customer HTTP routes."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, status
from sqlalchemy.orm import Session

from app.auth import require_auth
from app.database import get_db
from app.models import Customer
from app.schemas import (
    CustomerCreate,
    CustomerDetailRead,
    CustomerMergeRequest,
    CustomerMergeResult,
    CustomerRead,
    CustomerSummaryRead,
    CustomerUpdate,
)
from app.services import customers as customer_service


router = APIRouter(
    prefix="/api/customers",
    tags=["customers"],
    dependencies=[Depends(require_auth)],
)


@router.get("", response_model=list[CustomerSummaryRead])
def list_customers(
    db: Annotated[Session, Depends(get_db)],
    search: Annotated[str | None, Query(max_length=100)] = None,
) -> list[CustomerSummaryRead]:
    return customer_service.list_customers(db, search=search)


@router.post("", response_model=CustomerRead, status_code=status.HTTP_201_CREATED)
def create_customer(
    payload: CustomerCreate,
    db: Annotated[Session, Depends(get_db)],
) -> Customer:
    return customer_service.create_customer(db, payload)


@router.get("/{customer_id}", response_model=CustomerDetailRead)
def get_customer_detail(
    customer_id: Annotated[int, Path(ge=1)],
    db: Annotated[Session, Depends(get_db)],
) -> CustomerDetailRead:
    return customer_service.get_customer_detail(db, customer_id)


@router.patch("/{customer_id}", response_model=CustomerRead)
def update_customer(
    customer_id: Annotated[int, Path(ge=1)],
    payload: CustomerUpdate,
    db: Annotated[Session, Depends(get_db)],
) -> Customer:
    return customer_service.update_customer(db, customer_id, payload)


@router.delete("/{customer_id}")
def delete_customer(
    customer_id: Annotated[int, Path(ge=1)],
    db: Annotated[Session, Depends(get_db)],
) -> dict[str, str]:
    customer_service.delete_customer(db, customer_id)
    return {"message": "客户已删除。"}


@router.post("/{customer_id}/merge", response_model=CustomerMergeResult)
def merge_customer(
    customer_id: Annotated[int, Path(ge=1)],
    payload: CustomerMergeRequest,
    db: Annotated[Session, Depends(get_db)],
) -> CustomerMergeResult:
    return customer_service.merge_customer(
        db,
        target_customer_id=customer_id,
        source_customer_id=payload.source_customer_id,
    )
