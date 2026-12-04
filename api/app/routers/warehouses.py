"""Warehouse HTTP routes."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Path, status
from sqlalchemy.orm import Session

from app.auth import require_auth
from app.database import get_db
from app.models import Warehouse
from app.schemas import WarehouseCreate, WarehouseRead, WarehouseSummaryRead, WarehouseUpdate
from app.services import warehouses as warehouse_service


router = APIRouter(
    prefix="/api/warehouses",
    tags=["warehouses"],
    dependencies=[Depends(require_auth)],
)


@router.get("/summary", response_model=list[WarehouseSummaryRead])
def list_warehouse_summaries(
    db: Annotated[Session, Depends(get_db)],
) -> list[WarehouseSummaryRead]:
    return warehouse_service.list_warehouse_summaries(db)


@router.get("", response_model=list[WarehouseRead])
def list_warehouses(db: Annotated[Session, Depends(get_db)]) -> list[Warehouse]:
    return warehouse_service.list_warehouses(db)


@router.post("", response_model=WarehouseRead, status_code=status.HTTP_201_CREATED)
def create_warehouse(
    payload: WarehouseCreate,
    db: Annotated[Session, Depends(get_db)],
) -> Warehouse:
    return warehouse_service.create_warehouse(db, payload.name)


@router.patch("/{warehouse_id}", response_model=WarehouseRead)
def update_warehouse(
    warehouse_id: Annotated[int, Path(ge=1)],
    payload: WarehouseUpdate,
    db: Annotated[Session, Depends(get_db)],
) -> Warehouse:
    return warehouse_service.update_warehouse(db, warehouse_id, payload.name)


@router.delete("/{warehouse_id}")
def delete_warehouse(
    warehouse_id: Annotated[int, Path(ge=1)],
    db: Annotated[Session, Depends(get_db)],
) -> dict[str, str]:
    warehouse_service.delete_warehouse(db, warehouse_id)
    return {"message": "仓库已删除。"}
