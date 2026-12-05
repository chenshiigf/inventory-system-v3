"""Validate, normalize, save, serve, and clean up single WebP product main images."""

from __future__ import annotations

import os
import re
import tempfile
import time
import uuid
import warnings
from io import BytesIO
from pathlib import Path, PurePosixPath
from typing import Final
from urllib.parse import unquote

from PIL import Image, ImageOps, UnidentifiedImageError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.errors import DomainError
from app.models import Product


MAX_PRODUCT_IMAGE_BYTES: Final = 10 * 1024 * 1024
MAX_PRODUCT_IMAGE_PIXELS: Final = 40_000_000
MAIN_IMAGE_MAX_SIDE: Final = 1600
MAIN_WEBP_QUALITY: Final = 84
IMAGE_FILENAME_PATTERN: Final = re.compile(r"^[a-f0-9]{32}\.webp$")

ALLOWED_IMAGE_FORMATS: Final = {
    "JPEG": {".jpg", ".jpeg"},
    "PNG": {".png"},
    "WEBP": {".webp"},
}


def _format_for_filename(original_filename: str | None) -> str | None:
    if not original_filename:
        return None
    safe_name = unquote(original_filename).replace("\\", "/")
    suffix = PurePosixPath(safe_name).suffix.lower()
    for image_format, extensions in ALLOWED_IMAGE_FORMATS.items():
        if suffix in extensions:
            return image_format
    if suffix:
        raise DomainError("仅支持 JPG、PNG、WEBP 格式的图片。", status_code=415)
    return None


def validate_product_image_bytes(
    data: bytes,
    original_filename: str | None = None,
) -> None:
    """Validate raw product image bytes without writing to disk."""
    expected_format = _format_for_filename(original_filename)
    if not data:
        raise DomainError("图片文件不能为空。", status_code=400)
    if len(data) > MAX_PRODUCT_IMAGE_BYTES:
        raise DomainError("图片不能超过 10MB。", status_code=413)

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(data)) as probe:
                image_format = probe.format
                if image_format not in ALLOWED_IMAGE_FORMATS:
                    raise DomainError("仅支持 JPG、PNG、WEBP 格式的图片。", status_code=415)
                if expected_format is not None and expected_format != image_format:
                    raise DomainError(
                        "图片内容与文件扩展名不匹配，请选择有效的 JPG、PNG 或 WEBP 图片。",
                        status_code=400,
                    )
                width, height = probe.size
                if width * height > MAX_PRODUCT_IMAGE_PIXELS:
                    raise DomainError("图片分辨率过大，请缩小图片后重试。", status_code=413)
                if getattr(probe, "is_animated", False) or getattr(probe, "n_frames", 1) > 1:
                    raise DomainError("暂不支持动画图片，请上传静态图片。", status_code=415)
                probe.verify()
    except DomainError:
        raise
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as error:
        raise DomainError("图片分辨率过大，请缩小图片后重试。", status_code=413) from error
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError) as error:
        raise DomainError("无法读取图片内容，请选择有效的 JPG、PNG 或 WEBP 图片。", status_code=400) from error


def _encode_main_webp(data: bytes, original_filename: str | None) -> bytes:
    validate_product_image_bytes(data, original_filename)

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(data)) as source:
                oriented = ImageOps.exif_transpose(source)
                oriented.load()
                has_transparency = (
                    "A" in oriented.getbands() or "transparency" in oriented.info
                )
                normalized = oriented.convert("RGBA" if has_transparency else "RGB")
                normalized.thumbnail(
                    (MAIN_IMAGE_MAX_SIDE, MAIN_IMAGE_MAX_SIDE),
                    Image.Resampling.LANCZOS,
                )
                output = BytesIO()
                normalized.save(output, format="WEBP", quality=MAIN_WEBP_QUALITY, method=5)
                return output.getvalue()
    except DomainError:
        raise
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as error:
        raise DomainError("图片分辨率过大，请缩小图片后重试。", status_code=413) from error
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError) as error:
        raise DomainError("无法读取图片内容，请选择有效的 JPG、PNG 或 WEBP 图片。", status_code=400) from error


def _save_webp_atomic(product_images_dir: Path, content: bytes) -> str:
    root = product_images_dir.resolve()
    root.mkdir(parents=True, exist_ok=True)
    for _ in range(5):
        filename = f"{uuid.uuid4().hex}.webp"
        target = root / filename
        if target.exists():
            continue
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb",
                prefix=f".{filename}-",
                suffix=".tmp",
                dir=root,
                delete=False,
            ) as tmp:
                tmp_path = Path(tmp.name)
                tmp.write(content)
                tmp.flush()
                os.fsync(tmp.fileno())
            os.replace(tmp_path, target)
            tmp_path = None
            return f"products/{filename}"
        except OSError:
            if tmp_path is not None:
                tmp_path.unlink(missing_ok=True)
            raise
    raise DomainError("无法生成唯一商品图片文件名，请重试。", status_code=500)


def save_product_main_image(
    data: bytes,
    *,
    original_filename: str | None = None,
    product_images_dir: Path,
) -> str:
    """Validate, resize, convert to WebP, and save a single main product image."""
    webp_bytes = _encode_main_webp(data, original_filename)
    return _save_webp_atomic(product_images_dir, webp_bytes)


def resolve_product_image_file(uploads_dir: Path, filename: str) -> Path:
    if not IMAGE_FILENAME_PATTERN.fullmatch(filename):
        raise DomainError("图片不存在。", status_code=404)
    root = (uploads_dir / "products").resolve()
    candidate = (root / filename).resolve()
    if not candidate.is_relative_to(root) or not candidate.is_file():
        raise DomainError("图片不存在。", status_code=404)
    return candidate


def _extract_managed_filename(image_path: str | None) -> str | None:
    if not image_path or not image_path.startswith("products/"):
        return None
    filename = image_path[len("products/"):]
    return filename if IMAGE_FILENAME_PATTERN.fullmatch(filename) else None


def delete_unreferenced_image(db: Session, uploads_dir: Path, image_path: str | None) -> bool:
    """Delete a managed product image file only when no Product row references it."""
    filename = _extract_managed_filename(image_path)
    if filename is None:
        return False
    still_used = db.scalar(
        select(Product.id).where(Product.image_path == image_path).limit(1)
    )
    if still_used is not None:
        return False
    target = (uploads_dir / "products" / filename).resolve()
    try:
        if target.is_file():
            target.unlink()
            return True
    except OSError:
        return False
    return False


def cleanup_orphan_images(
    db: Session,
    uploads_dir: Path,
    *,
    min_age_seconds: int = 86400,
) -> int:
    """Remove unreferenced managed product images older than min_age_seconds."""
    products_dir = (uploads_dir / "products").resolve()
    if not products_dir.is_dir():
        return 0
    referenced = set(
        db.scalars(select(Product.image_path).where(Product.image_path.is_not(None))).all()
    )
    cutoff = time.time() - min_age_seconds
    deleted = 0
    for entry in products_dir.iterdir():
        if not entry.is_file() or not IMAGE_FILENAME_PATTERN.fullmatch(entry.name):
            continue
        rel_path = f"products/{entry.name}"
        if rel_path in referenced:
            continue
        try:
            if entry.stat().st_mtime <= cutoff:
                entry.unlink()
                deleted += 1
        except OSError:
            continue
    return deleted
