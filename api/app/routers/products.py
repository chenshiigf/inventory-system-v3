"""Product HTTP routes."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Annotated, Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, Path, Query, Request, status
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.auth import require_auth
from app.config import Settings
from app.database import get_db
from app.models import Product
from app.schemas import (
    ProductBatchCategoryRequest,
    ProductBatchEditRequest,
    ProductBatchIdsRequest,
    ProductBatchResult,
    ProductCreate,
    ProductDetailRead,
    ProductListRead,
    ProductQuoteExportRequest,
    ProductRead,
    ProductUpdate,
)
from app.services import products as product_service
from app.services.product_codes import BEIJING
from app.services.quote_export import (
    XLSX_MEDIA_TYPE,
    build_domestic_quote_workbook,
    build_overseas_quote_workbook,
    build_quote_filename,
)


router = APIRouter(
    prefix="/api/products",
    tags=["products"],
    dependencies=[Depends(require_auth)],
)


@router.get("", response_model=ProductListRead)
def list_products(
    db: Annotated[Session, Depends(get_db)],
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
    search: Annotated[str | None, Query(max_length=100)] = None,
    category_id: Annotated[int | None, Query(ge=1)] = None,
    warehouse_id: Annotated[int | None, Query(ge=1)] = None,
    product_status: Annotated[
        Literal["active", "inactive", "all"], Query(alias="status")
    ] = "active",
    stock_status: Annotated[Literal["all", "in_stock", "zero"], Query()] = "all",
    stock_min: Annotated[int | None, Query(ge=0)] = None,
    stock_max: Annotated[int | None, Query(ge=0)] = None,
) -> ProductListRead:
    return product_service.list_products(
        db,
        page=page,
        page_size=page_size,
        search=search,
        category_id=category_id,
        warehouse_id=warehouse_id,
        product_status=product_status,
        stock_status=stock_status,
        stock_min=stock_min,
        stock_max=stock_max,
    )


@router.post("/batch/category", response_model=ProductBatchResult)
def batch_update_category(
    payload: ProductBatchCategoryRequest,
    db: Annotated[Session, Depends(get_db)],
) -> ProductBatchResult:
    updated_count = product_service.batch_update_category(db, payload)
    return ProductBatchResult(updated_count=updated_count)


@router.post("/batch/edit", response_model=ProductBatchResult)
def batch_edit_products(
    payload: ProductBatchEditRequest,
    db: Annotated[Session, Depends(get_db)],
) -> ProductBatchResult:
    updated_count = product_service.batch_edit_products(db, payload)
    return ProductBatchResult(updated_count=updated_count)


@router.post("/batch/deactivate", response_model=ProductBatchResult)
def batch_deactivate(
    payload: ProductBatchIdsRequest,
    db: Annotated[Session, Depends(get_db)],
) -> ProductBatchResult:
    updated_count = product_service.batch_set_active(db, payload.product_ids, is_active=False)
    return ProductBatchResult(updated_count=updated_count)


@router.post("/batch/activate", response_model=ProductBatchResult)
def batch_activate(
    payload: ProductBatchIdsRequest,
    db: Annotated[Session, Depends(get_db)],
) -> ProductBatchResult:
    updated_count = product_service.batch_set_active(db, payload.product_ids, is_active=True)
    return ProductBatchResult(updated_count=updated_count)


@router.post("/batch/export-quote")
def batch_export_quote(
    payload: ProductQuoteExportRequest,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
) -> StreamingResponse:
    settings: Settings = request.app.state.settings
    products = product_service.get_products_for_quote(db, payload.product_ids)
    quote_date = payload.quote_date or datetime.now(BEIJING).date()

    if payload.template == "overseas":
        workbook = build_overseas_quote_workbook(
            products,
            customer_name=payload.customer_name,
            quote_date=quote_date,
            valid_until=quote_date + timedelta(days=payload.validity_days or 7),
            currency=payload.currency,
            exchange_rate=payload.exchange_rate,
            image_root=settings.uploads_dir,
            overseas_title=settings.quote_overseas_title,
        )
        filename = build_quote_filename(
            payload.customer_name,
            quote_date,
            title=f"Quotation_{payload.currency}",
        )
    else:
        workbook = build_domestic_quote_workbook(
            products,
            customer_name=payload.customer_name,
            quote_date=quote_date,
            image_root=settings.uploads_dir,
        )
        filename = build_quote_filename(payload.customer_name, quote_date)

    content_disposition = f"attachment; filename=\"quote.xlsx\"; filename*=UTF-8''{quote(filename)}"
    return StreamingResponse(
        workbook,
        media_type=XLSX_MEDIA_TYPE,
        headers={"Content-Disposition": content_disposition},
    )


@router.post("/{product_id}/deactivate", response_model=ProductRead)
def deactivate_product(
    product_id: Annotated[int, Path(ge=1)],
    db: Annotated[Session, Depends(get_db)],
) -> Product:
    return product_service.set_product_active(db, product_id, is_active=False)


@router.post("/{product_id}/activate", response_model=ProductRead)
def activate_product(
    product_id: Annotated[int, Path(ge=1)],
    db: Annotated[Session, Depends(get_db)],
) -> Product:
    return product_service.set_product_active(db, product_id, is_active=True)


@router.get("/{product_id}", response_model=ProductDetailRead)
def get_product(
    product_id: Annotated[int, Path(ge=1)],
    db: Annotated[Session, Depends(get_db)],
) -> Product:
    return product_service.get_product_detail(db, product_id)


@router.post("", response_model=ProductRead, status_code=status.HTTP_201_CREATED)
def create_product(
    payload: ProductCreate,
    db: Annotated[Session, Depends(get_db)],
) -> Product:
    return product_service.create_product(db, payload)


@router.patch("/{product_id}", response_model=ProductRead)
def update_product(
    product_id: Annotated[int, Path(ge=1)],
    payload: ProductUpdate,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
) -> Product:
    settings: Settings = request.app.state.settings
    return product_service.update_product(
        db,
        product_id,
        payload,
        uploads_dir=settings.uploads_dir,
    )
