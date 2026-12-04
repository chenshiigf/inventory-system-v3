"""Authenticated single-image upload and protected image serving routes."""

from __future__ import annotations

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile, status
from fastapi.responses import FileResponse

from app.auth import require_auth
from app.config import Settings
from app.schemas import ProductImageUploadRead
from app.services.images import (
    MAX_PRODUCT_IMAGE_BYTES,
    resolve_product_image_file,
    save_product_main_image,
)


logger = logging.getLogger(__name__)
router = APIRouter(tags=["images"], dependencies=[Depends(require_auth)])


@router.post(
    "/api/product-images",
    response_model=ProductImageUploadRead,
    status_code=status.HTTP_201_CREATED,
)
async def upload_product_image(
    request: Request,
    file: Annotated[UploadFile, File(...)],
) -> ProductImageUploadRead:
    settings: Settings = request.app.state.settings
    try:
        data = await file.read(MAX_PRODUCT_IMAGE_BYTES + 1)
        if len(data) > MAX_PRODUCT_IMAGE_BYTES:
            raise HTTPException(status_code=413, detail="图片不能超过 10MB。")
        try:
            image_path = save_product_main_image(
                data,
                original_filename=file.filename,
                product_images_dir=settings.product_images_dir,
            )
        except OSError as error:
            logger.exception("Unable to save processed product image")
            raise HTTPException(status_code=500, detail="图片保存失败，请稍后重试。") from error
        return ProductImageUploadRead(
            image_path=image_path,
            image_url=f"/api/uploads/{image_path}",
        )
    finally:
        await file.close()


@router.get("/api/uploads/products/{filename}")
def get_product_image(filename: str, request: Request) -> FileResponse:
    settings: Settings = request.app.state.settings
    path = resolve_product_image_file(settings.uploads_dir, filename)
    return FileResponse(
        path,
        media_type="image/webp",
        headers={"Cache-Control": "private, max-age=31536000, immutable"},
    )
