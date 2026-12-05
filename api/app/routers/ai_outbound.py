"""HTTP routes for built-in vector index sync and visual outbound review workbench."""

from __future__ import annotations

from pathlib import Path
import threading
from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.auth import require_auth
from app.config import Settings
from app.database import get_db
from app.errors import DomainError
from app.services.ai_outbound import VisualOutboundService
from app.services.ai_vectors import VectorIndexManager


ALLOWED_IMAGE_SUFFIXES = frozenset({".jpg", ".jpeg", ".png", ".webp", ".bmp"})
MAX_UPLOAD_BYTES = 20 * 1024 * 1024
MAX_UPLOAD_COUNT = 30

router = APIRouter(
    prefix="/api/ai",
    tags=["ai-outbound"],
    dependencies=[Depends(require_auth)],
)


class OutboundItemPatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    customer_code: str | None = Field(default=None, max_length=100)
    formal_code: str | None = Field(default=None, max_length=64)
    field_qty: str | None = Field(default=None, max_length=200)
    delivery_qty: str | None = Field(default=None, max_length=200)
    remark: str | None = Field(default=None, max_length=500)
    match_confirmed: bool | None = None


class OutboundRecropRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_image: str = Field(min_length=1, max_length=200)
    bbox: list[float] = Field(min_length=4, max_length=4)


class OutboundAddItemRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    customer_code: str = Field(default="", max_length=100)
    field_qty: str = Field(default="", max_length=200)
    delivery_qty: str = Field(default="", max_length=200)
    remark: str = Field(default="", max_length=500)
    source_image: str | None = Field(default=None, max_length=200)
    bbox: list[float] | None = Field(default=None, min_length=4, max_length=4)


async def _read_validated_uploads(files: list[UploadFile], label: str) -> list[tuple[str, bytes]]:
    if len(files) > MAX_UPLOAD_COUNT:
        raise DomainError(f"{label}最多一次上传 {MAX_UPLOAD_COUNT} 张。", status_code=400)
    out: list[tuple[str, bytes]] = []
    for upload in files:
        fname = upload.filename or "upload.jpg"
        suffix = Path(fname).suffix.lower()
        if suffix and suffix not in ALLOWED_IMAGE_SUFFIXES:
            raise DomainError(f"不支持的图片格式：{fname}", status_code=400)
        data = await upload.read()
        if not data:
            raise DomainError(f"图片文件为空：{fname}", status_code=400)
        if len(data) > MAX_UPLOAD_BYTES:
            raise DomainError(f"单张图片不能超过 20MB：{fname}", status_code=400)
        out.append((fname, data))
    return out


@router.get("/vectors/status")
def get_vector_status(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
) -> dict[str, Any]:
    manager: VectorIndexManager = request.app.state.ai_vector_manager
    return manager.get_status(db)


@router.post("/vectors/sync")
def sync_vectors(request: Request) -> dict[str, Any]:
    settings: Settings = request.app.state.settings
    if not settings.ai_enabled:
        raise DomainError("AI_API_KEY 未配置，无法同步图片向量。", status_code=503)
    manager: VectorIndexManager = request.app.state.ai_vector_manager
    transport = getattr(request.app.state, "ai_http_transport", None)
    return manager.start_incremental_sync(
        request.app.state.session_factory,
        transport=transport,
    )


@router.post("/outbound/tasks")
async def create_outbound_task(
    request: Request,
    customer_name: str = Form(default=""),
    delivery_no: str = Form(default=""),
    field_images: list[UploadFile] = File(...),
    delivery_images: list[UploadFile] = File(default=[]),
) -> dict[str, Any]:
    settings: Settings = request.app.state.settings
    service: VisualOutboundService = request.app.state.ai_outbound_service
    if not settings.ai_enabled and service.vl_fn is None:
        raise DomainError("AI_API_KEY 未配置，无法执行识图出库。", status_code=503)

    field_bytes = await _read_validated_uploads(field_images, "现场下单图")
    delivery_bytes = (
        await _read_validated_uploads(delivery_images, "仓管送货单")
        if delivery_images
        else []
    )
    session = service.create_task(
        customer_name=customer_name,
        delivery_no=delivery_no,
        field_files=field_bytes,
        delivery_files=delivery_bytes,
    )
    transport = getattr(request.app.state, "ai_http_transport", None)
    worker = threading.Thread(
        target=service.run_task_pipeline,
        args=(session["task_id"], request.app.state.session_factory),
        kwargs={"transport": transport},
        daemon=True,
    )
    worker.start()
    return {"task_id": session["task_id"], "status": session["status"]}


@router.get("/outbound/tasks/{task_id}")
def get_outbound_task(task_id: str, request: Request) -> dict[str, Any]:
    service: VisualOutboundService = request.app.state.ai_outbound_service
    return service.get_task(task_id)


@router.patch("/outbound/tasks/{task_id}/items/{item_id}")
def patch_outbound_item(
    task_id: str,
    item_id: str,
    payload: OutboundItemPatchRequest,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
) -> dict[str, Any]:
    service: VisualOutboundService = request.app.state.ai_outbound_service
    return service.update_item(
        task_id,
        item_id,
        payload.model_dump(exclude_unset=True),
        db,
    )


@router.post("/outbound/tasks/{task_id}/items/{item_id}/recrop")
def recrop_outbound_item(
    task_id: str,
    item_id: str,
    payload: OutboundRecropRequest,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
) -> dict[str, Any]:
    service: VisualOutboundService = request.app.state.ai_outbound_service
    transport = getattr(request.app.state, "ai_http_transport", None)
    return service.recrop_and_search(
        task_id,
        item_id,
        source_image_rel=payload.source_image,
        bbox_norm_1000=payload.bbox,
        db=db,
        transport=transport,
    )


@router.post("/outbound/tasks/{task_id}/items")
def add_outbound_item(
    task_id: str,
    payload: OutboundAddItemRequest,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
) -> dict[str, Any]:
    service: VisualOutboundService = request.app.state.ai_outbound_service
    transport = getattr(request.app.state, "ai_http_transport", None)
    return service.add_item(
        task_id,
        customer_code=payload.customer_code,
        field_qty=payload.field_qty,
        delivery_qty=payload.delivery_qty,
        remark=payload.remark,
        source_image_rel=payload.source_image,
        bbox_norm_1000=payload.bbox,
        db=db,
        transport=transport,
    )


@router.delete("/outbound/tasks/{task_id}/items/{item_id}")
def delete_outbound_item(
    task_id: str,
    item_id: str,
    request: Request,
) -> dict[str, Any]:
    service: VisualOutboundService = request.app.state.ai_outbound_service
    return service.delete_item(task_id, item_id)


@router.get("/outbound/tasks/{task_id}/files/{rel_path:path}")
def get_outbound_task_file(
    task_id: str,
    rel_path: str,
    request: Request,
) -> FileResponse:
    service: VisualOutboundService = request.app.state.ai_outbound_service
    target = service.resolve_task_file(task_id, rel_path)
    return FileResponse(target, headers={"Cache-Control": "no-store"})
