"""HTTP routes for standardized JSON / ZIP product import and export."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from sqlalchemy.orm import Session
from starlette.background import BackgroundTask

from app.auth import require_auth
from app.config import Settings
from app.database import get_db
from app.errors import DomainError
from app.schemas import (
    DataExportRequest,
    DataExportSummaryRead,
    DataImportCommitRead,
    DataImportPreviewRead,
)
from app.services import data_transfer as data_transfer_service
from app.services.product_codes import BEIJING


router = APIRouter(
    prefix="/api/data-transfer",
    tags=["data-transfer"],
    dependencies=[Depends(require_auth)],
)


async def _read_upload_bounded(upload: UploadFile, max_bytes: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await upload.read(1024 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise DomainError("上传文件不能超过 100MB。", status_code=413)
        chunks.append(chunk)
    data = b"".join(chunks)
    if not data:
        raise DomainError("上传文件不能为空。", status_code=400)
    return data


def _cleanup_temp_file(path: Path) -> None:
    path.unlink(missing_ok=True)


@router.get("/import/template")
def get_import_template(
    db: Annotated[Session, Depends(get_db)],
    download: Annotated[bool, Query()] = False,
) -> Response:
    if not download:
        return JSONResponse(content=data_transfer_service.build_import_template(db))

    filename = f"inventory_import_template_{datetime.now(BEIJING).date().isoformat()}.zip"
    body = data_transfer_service.build_import_template_zip(db)
    return Response(
        content=body,
        media_type="application/zip",
        headers={
            "Content-Disposition": (
                f"attachment; filename=\"inventory_import_template.zip\"; filename*=UTF-8''{quote(filename)}"
            )
        },
    )


@router.post("/import/preview", response_model=DataImportPreviewRead)
async def preview_import(
    db: Annotated[Session, Depends(get_db)],
    file: UploadFile = File(...),
) -> DataImportPreviewRead:
    raw_bytes = await _read_upload_bounded(file, data_transfer_service.MAX_UPLOAD_BYTES)
    return data_transfer_service.preview_import(
        db,
        filename=file.filename or "import.zip",
        raw_bytes=raw_bytes,
    )


@router.post("/import/commit", response_model=DataImportCommitRead)
async def commit_import(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    file: UploadFile = File(...),
) -> DataImportCommitRead:
    settings: Settings = request.app.state.settings
    raw_bytes = await _read_upload_bounded(file, data_transfer_service.MAX_UPLOAD_BYTES)
    return data_transfer_service.commit_import(
        db,
        filename=file.filename or "import.zip",
        raw_bytes=raw_bytes,
        product_images_dir=settings.product_images_dir,
    )


@router.get("/export/summary", response_model=DataExportSummaryRead)
def get_export_summary(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    search: Annotated[str | None, Query(max_length=100)] = None,
    category_id: Annotated[int | None, Query(ge=1)] = None,
    warehouse_id: Annotated[int | None, Query(ge=1)] = None,
    product_status: Annotated[
        Literal["active", "inactive", "all"], Query(alias="status")
    ] = "active",
    stock_status: Annotated[Literal["all", "in_stock", "zero"], Query()] = "all",
    stock_min: Annotated[int | None, Query()] = None,
    stock_max: Annotated[int | None, Query()] = None,
) -> DataExportSummaryRead:
    settings: Settings = request.app.state.settings
    return data_transfer_service.get_export_summary(
        db,
        uploads_dir=settings.uploads_dir,
        search=search,
        category_id=category_id,
        warehouse_id=warehouse_id,
        product_status=product_status,
        stock_status=stock_status,
        stock_min=stock_min,
        stock_max=stock_max,
    )


@router.post("/export")
def export_data(
    payload: DataExportRequest,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
) -> Response:
    settings: Settings = request.app.state.settings
    manifest, images = data_transfer_service.build_export_payload(
        db,
        uploads_dir=settings.uploads_dir,
        search=payload.search,
        category_id=payload.category_id,
        warehouse_id=payload.warehouse_id,
        product_status=payload.status,
        stock_status=payload.stock_status,
        stock_min=payload.stock_min,
        stock_max=payload.stock_max,
    )
    filename = data_transfer_service.build_export_filename()
    content_disposition = (
        f"attachment; filename=\"inventory_export.zip\"; filename*=UTF-8''{quote(filename)}"
    )
    tmp_path = data_transfer_service.write_export_zip_tempfile(manifest, images)
    return FileResponse(
        path=tmp_path,
        media_type="application/zip",
        headers={"Content-Disposition": content_disposition},
        background=BackgroundTask(_cleanup_temp_file, tmp_path),
    )
