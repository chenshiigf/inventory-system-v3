"""Inventory movement, stock adjustment, and batch outbound HTTP routes."""

from __future__ import annotations

from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Query, Request, status
from sqlalchemy.orm import Session

from app.auth import require_auth
from app.database import get_db
from app.models import InventoryMovement
from app.schemas import (
    BatchMovementAttributionUpdate,
    BatchStockOutCommitRead,
    BatchStockOutCommitRequest,
    BatchStockOutPreviewRead,
    BatchStockOutPreviewRequest,
    InventoryMovementAttributionUpdate,
    InventoryMovementListRead,
    InventoryMovementRead,
    ProductBatchResult,
    StockAdjustmentCreate,
    StockMovementCreate,
)
from app.services import inventory as inventory_service


router = APIRouter(
    prefix="/api",
    tags=["inventory-movements"],
    dependencies=[Depends(require_auth)],
)


@router.post("/inventory/batch-outbound/preview", response_model=BatchStockOutPreviewRead)
def preview_batch_stock_out(
    payload: BatchStockOutPreviewRequest,
    db: Annotated[Session, Depends(get_db)],
) -> BatchStockOutPreviewRead:
    return inventory_service.get_batch_stock_out_preview(db, product_ids=payload.product_ids)


@router.post("/inventory/batch-outbound/commit", response_model=BatchStockOutCommitRead)
def commit_batch_stock_out(
    payload: BatchStockOutCommitRequest,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
) -> BatchStockOutCommitRead:
    result = inventory_service.commit_batch_stock_out(db, payload=payload)
    if payload.outbound_task_id:
        outbound_service = getattr(request.app.state, "ai_outbound_service", None)
        if outbound_service is not None:
            outbound_service.mark_task_committed(
                payload.outbound_task_id,
                movement_count=result.movement_count,
                total_cartons=result.total_cartons,
                total_loose_qty=result.total_loose_qty,
            )
    return result


@router.post(
    "/products/{product_id}/stock/in",
    response_model=InventoryMovementRead,
    status_code=status.HTTP_201_CREATED,
)
def stock_in(
    product_id: Annotated[int, Path(ge=1)],
    payload: StockMovementCreate,
    db: Annotated[Session, Depends(get_db)],
) -> InventoryMovement:
    return inventory_service.create_stock_movement(
        db,
        product_id=product_id,
        direction="IN",
        payload=payload,
    )


@router.post(
    "/products/{product_id}/stock/out",
    response_model=InventoryMovementRead,
    status_code=status.HTTP_201_CREATED,
)
def stock_out(
    product_id: Annotated[int, Path(ge=1)],
    payload: StockMovementCreate,
    db: Annotated[Session, Depends(get_db)],
) -> InventoryMovement:
    return inventory_service.create_stock_movement(
        db,
        product_id=product_id,
        direction="OUT",
        payload=payload,
    )


@router.post(
    "/products/{product_id}/stock/adjust",
    response_model=InventoryMovementRead,
    status_code=status.HTTP_201_CREATED,
)
def stock_adjust(
    product_id: Annotated[int, Path(ge=1)],
    payload: StockAdjustmentCreate,
    db: Annotated[Session, Depends(get_db)],
) -> InventoryMovement:
    return inventory_service.create_stock_adjustment(
        db,
        product_id=product_id,
        payload=payload,
    )


@router.get("/inventory-movements", response_model=InventoryMovementListRead)
def list_inventory_movements(
    db: Annotated[Session, Depends(get_db)],
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
    product_id: Annotated[int | None, Query(ge=1)] = None,
    product_packaging_id: Annotated[int | None, Query(ge=1)] = None,
    movement_type: Annotated[Literal["IN", "OUT", "ADJUST"] | None, Query()] = None,
    search: Annotated[str | None, Query(max_length=100)] = None,
    warehouse_id: Annotated[int | None, Query(ge=1)] = None,
    customer_id: Annotated[int | None, Query(ge=1)] = None,
    unattributed_only: bool = False,
    start_date: date | None = None,
    end_date: date | None = None,
) -> InventoryMovementListRead:
    return inventory_service.list_inventory_movements(
        db,
        page=page,
        page_size=page_size,
        product_id=product_id,
        product_packaging_id=product_packaging_id,
        movement_type=movement_type,
        search=search,
        warehouse_id=warehouse_id,
        customer_id=customer_id,
        unattributed_only=unattributed_only,
        start_date=start_date,
        end_date=end_date,
    )


@router.patch(
    "/inventory-movements/{movement_id}/attribution",
    response_model=InventoryMovementRead,
)
def update_movement_attribution(
    movement_id: Annotated[int, Path(ge=1)],
    payload: InventoryMovementAttributionUpdate,
    db: Annotated[Session, Depends(get_db)],
) -> InventoryMovement:
    return inventory_service.update_movement_attribution(
        db,
        movement_id=movement_id,
        payload=payload,
    )


@router.post(
    "/inventory-movements/batch-attribution",
    response_model=ProductBatchResult,
)
def batch_update_movement_attribution(
    payload: BatchMovementAttributionUpdate,
    db: Annotated[Session, Depends(get_db)],
) -> ProductBatchResult:
    updated_count = inventory_service.batch_update_movement_attribution(
        db,
        payload=payload,
    )
    return ProductBatchResult(updated_count=updated_count)
