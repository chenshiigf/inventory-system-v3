"""Built-in single-table image vector store, DashScope multimodal embedding client, and legacy importer."""

from __future__ import annotations

import base64
from datetime import datetime, timezone
import hashlib
from io import BytesIO
import logging
from pathlib import Path
import sqlite3
import threading
import warnings
from typing import Any, Callable

import httpx
import numpy as np
from PIL import Image, ImageOps, UnidentifiedImageError
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload, selectinload, sessionmaker

from app.config import Settings
from app.errors import DomainError
from app.models import Category, Product


logger = logging.getLogger(__name__)

VECTOR_DIMENSION = 2560
MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_IMAGE_PIXELS = 40_000_000
MAX_DIMENSION_PX = 1024
JPEG_QUALITY = 90
DEFAULT_TOP_K = 3
DEFAULT_HIGH_CONFIDENCE_SCORE = 0.85
DEFAULT_MIN_CONFIDENCE_MARGIN = 0.05


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sanitize_text(text: str | None, secret: str, max_len: int = 240) -> str:
    if not text:
        return ""
    cleaned = str(text)
    if secret:
        cleaned = cleaned.replace(secret, "[REDACTED]")
    return " ".join(cleaned.split())[:max_len]


def compute_file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def prepare_embed_image(data: bytes) -> bytes:
    """Apply deterministic exif-rgb-white-jpeg90-1024-v1 preprocessing to raw image bytes."""
    if not data or len(data) > MAX_IMAGE_BYTES:
        raise DomainError(f"图片文件无效或超过 {MAX_IMAGE_BYTES // (1024 * 1024)}MB 限制。", status_code=400)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(data)) as source:
                if source.format not in {"JPEG", "PNG", "WEBP", "BMP"}:
                    raise DomainError(f"不支持的图片格式：{source.format}", status_code=415)
                width, height = source.size
                if width * height > MAX_IMAGE_PIXELS:
                    raise DomainError("图片分辨率过大，请缩小后重试。", status_code=413)
                if getattr(source, "n_frames", 1) > 1:
                    raise DomainError("暂不支持动画图片。", status_code=415)

                image = ImageOps.exif_transpose(source)
                has_alpha = "A" in image.getbands() or "transparency" in image.info
                if has_alpha:
                    if image.mode != "RGBA":
                        image = image.convert("RGBA")
                    image.thumbnail((MAX_DIMENSION_PX, MAX_DIMENSION_PX), Image.Resampling.LANCZOS)
                    background = Image.new("RGB", image.size, "white")
                    background.paste(image, mask=image.getchannel("A"))
                else:
                    background = image if image.mode == "RGB" else image.convert("RGB")
                    background.thumbnail((MAX_DIMENSION_PX, MAX_DIMENSION_PX), Image.Resampling.LANCZOS)

                out = BytesIO()
                background.save(out, "JPEG", quality=JPEG_QUALITY)
                return out.getvalue()
    except DomainError:
        raise
    except (
        OSError,
        ValueError,
        SyntaxError,
        UnidentifiedImageError,
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
    ) as exc:
        raise DomainError(f"无法读取或预处理图片：{type(exc).__name__}", status_code=400) from exc


def normalize_vector(vector: object, dimension: int = VECTOR_DIMENSION) -> np.ndarray:
    """Validate finite float32 vector of expected dimension and return L2-normalized <f4 array."""
    value = np.asarray(vector, dtype=np.dtype("<f4"))
    if value.shape != (dimension,) or not np.isfinite(value).all():
        raise ValueError(f"Vector shape or finiteness invalid: shape={value.shape}")
    length = float(np.linalg.norm(value))
    if not np.isfinite(length) or length <= 0.0:
        raise ValueError("Vector L2 norm is non-positive or non-finite")
    normalized = (value / np.float32(length)).astype(np.dtype("<f4"), copy=False)
    norm_after = float(np.linalg.norm(normalized))
    if not np.isfinite(norm_after) or abs(norm_after - 1.0) >= 1e-4:
        raise ValueError(f"Post-normalization L2 norm out of tolerance: {norm_after}")
    return normalized


def request_embedding(
    jpeg_bytes: bytes,
    *,
    settings: Settings,
    transport: httpx.BaseTransport | None = None,
) -> np.ndarray:
    """Call DashScope multimodal-embedding endpoint and return a normalized float32 vector."""
    if not settings.ai_api_key:
        raise DomainError("AI_API_KEY 未配置，无法调用向量接口。", status_code=503)

    payload = {
        "model": settings.ai_embed_model,
        "input": {
            "contents": [
                {"image": "data:image/jpeg;base64," + base64.b64encode(jpeg_bytes).decode("ascii")}
            ]
        },
        "parameters": {"dimension": VECTOR_DIMENSION},
    }

    try:
        with httpx.Client(
            transport=transport,
            timeout=settings.ai_timeout_seconds,
            follow_redirects=False,
        ) as client:
            response = client.post(
                settings.ai_embed_endpoint,
                json=payload,
                headers={"Authorization": f"Bearer {settings.ai_api_key}"},
            )
    except httpx.TimeoutException as exc:
        raise DomainError("向量模型请求超时，请稍后重试。", status_code=504) from exc
    except httpx.HTTPError as exc:
        logger.warning("DashScope embedding transport error: %s", type(exc).__name__)
        raise DomainError("向量模型网络请求失败，请检查网络或配置。", status_code=502) from exc

    if response.status_code != 200:
        detail = f"向量模型返回异常（HTTP {response.status_code}）"
        try:
            err_body = response.json()
            if isinstance(err_body, dict):
                msg = _sanitize_text(err_body.get("message"), settings.ai_api_key)
                if msg:
                    detail = f"向量模型返回异常（HTTP {response.status_code}）：{msg}"
        except ValueError:
            pass
        raise DomainError(detail, status_code=502)

    try:
        body = response.json()
        embeddings = body["output"]["embeddings"]
        if not isinstance(embeddings, list) or len(embeddings) != 1:
            raise ValueError("unexpected embeddings count")
        item = embeddings[0]
        if not isinstance(item, dict) or item.get("type") not in {"image", "fused", "vl"}:
            raise ValueError("unexpected embedding type")
        return normalize_vector(item["embedding"], dimension=VECTOR_DIMENSION)
    except (ValueError, KeyError, TypeError, AttributeError, IndexError) as exc:
        raise DomainError(
            f"向量模型返回格式无效：{_sanitize_text(str(exc), settings.ai_api_key)}",
            status_code=502,
        ) from exc


def _open_vectors_db(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS image_vectors (
            image_path TEXT PRIMARY KEY,
            file_sha256 TEXT NOT NULL,
            model_name TEXT NOT NULL,
            dimension INTEGER NOT NULL,
            embedding BLOB NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    return conn


def evaluate_uncertainty(
    candidates: list[dict[str, Any]],
    *,
    high_threshold: float = DEFAULT_HIGH_CONFIDENCE_SCORE,
    margin_threshold: float = DEFAULT_MIN_CONFIDENCE_MARGIN,
) -> tuple[str, list[str]]:
    """Determine review status without ever auto-confirming a match."""
    if not candidates:
        return "UNCERTAIN_MANUAL_CHECK", ["未找到任何候选商品"]

    reasons: list[str] = []
    top1 = candidates[0]
    top1_sim = float(top1["similarity"])
    if top1_sim < high_threshold:
        reasons.append(f"最高相似度({top1_sim:.4f})低于阈值({high_threshold:.2f})")

    if len(candidates) >= 2:
        margin = top1_sim - float(candidates[1]["similarity"])
        if margin < margin_threshold:
            reasons.append(f"Top1与Top2分差({margin:.4f})小于阈值({margin_threshold:.2f})")

    if top1["is_shared_image"]:
        codes_str = "、".join(top1["product_codes"])
        reasons.append(f"Top1为共用图片(对应{top1['shared_product_count']}个正式货号: {codes_str})，需人工核对规格")

    if any(not p["is_active"] for p in top1["products"]):
        reasons.append("Top1包含已停用商品，需人工确认是否可售")

    if reasons:
        return "UNCERTAIN_MANUAL_CHECK", reasons
    return "CANDIDATE_REVIEW", []


def _category_paths_map(db: Session) -> dict[int, str]:
    cats = list(db.scalars(select(Category)).all())
    by_id = {c.id: c for c in cats}
    out: dict[int, str] = {}
    for cat in cats:
        if cat.parent_id is not None and cat.parent_id in by_id:
            out[cat.id] = f"{by_id[cat.parent_id].name} / {cat.name}"
        else:
            out[cat.id] = cat.name
    return out


def _format_dim_str(value: object) -> str | None:
    if value is None:
        return None
    text = format(value, "f") if not isinstance(value, str) else value
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def serialize_candidate_product(product: Product, category_paths: dict[int, str]) -> dict[str, Any]:
    return {
        "product_id": product.id,
        "product_code": product.product_code or f"#{product.id}",
        "original_product_code": product.original_product_code,
        "is_active": bool(product.is_active),
        "category_id": product.category_id,
        "category_name": category_paths.get(product.category_id) if product.category_id is not None else None,
        "warehouse_id": product.warehouse_id,
        "warehouse_name": product.warehouse_name,
        "size": product.size,
        "unit": product.unit,
        "remark": product.remark,
        "image_path": product.image_path,
        "packagings": [
            {
                "id": pkg.id,
                "stock_unit_type": pkg.stock_unit_type,
                "packing_qty": pkg.packing_qty,
                "carton_count": pkg.carton_count,
                "carton_length_cm": _format_dim_str(pkg.carton_length_cm),
                "carton_width_cm": _format_dim_str(pkg.carton_width_cm),
                "carton_height_cm": _format_dim_str(pkg.carton_height_cm),
                "sort_order": pkg.sort_order,
            }
            for pkg in product.packagings
        ],
    }


class VectorIndexManager:
    """Thread-safe incremental image vector store and live-DB cosine similarity matcher."""

    def __init__(
        self,
        settings: Settings,
        *,
        http_transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.settings = settings
        self.http_transport = http_transport
        self._matrix_lock = threading.Lock()
        self._cached_mtime_ns: int | None = None
        self._cached_model: str | None = None
        self._image_paths: list[str] = []
        self._matrix: np.ndarray | None = None

        self._sync_lock = threading.Lock()
        self._syncing = False
        self._sync_total = 0
        self._sync_processed = 0
        self._sync_succeeded = 0
        self._sync_failed = 0
        self._sync_skipped = 0
        self._sync_deleted_orphans = 0
        self._last_error: str | None = None
        self._last_synced_at: str | None = None

    def _invalidate_cache(self) -> None:
        with self._matrix_lock:
            self._cached_mtime_ns = None

    def _ensure_matrix_loaded(self) -> tuple[list[str], np.ndarray | None]:
        db_path = self.settings.ai_vectors_db_path
        with self._matrix_lock:
            if not db_path.is_file():
                self._image_paths = []
                self._matrix = None
                self._cached_mtime_ns = None
                return [], None

            cur_mtime = db_path.stat().st_mtime_ns
            if (
                self._cached_mtime_ns == cur_mtime
                and self._cached_model == self.settings.ai_embed_model
                and self._matrix is not None
            ):
                return self._image_paths, self._matrix

            conn = _open_vectors_db(db_path)
            try:
                rows = conn.execute(
                    """
                    SELECT image_path, embedding
                    FROM image_vectors
                    WHERE model_name = ? AND dimension = ?
                    ORDER BY image_path
                    """,
                    (self.settings.ai_embed_model, VECTOR_DIMENSION),
                ).fetchall()
            finally:
                conn.close()

            paths: list[str] = []
            vecs: list[np.ndarray] = []
            for row in rows:
                try:
                    vec = normalize_vector(
                        np.frombuffer(row["embedding"], dtype=np.dtype("<f4")),
                        dimension=VECTOR_DIMENSION,
                    )
                except ValueError:
                    continue
                paths.append(str(row["image_path"]))
                vecs.append(vec)

            self._image_paths = paths
            self._matrix = np.stack(vecs).astype(np.dtype("<f4"), copy=False) if vecs else None
            self._cached_mtime_ns = cur_mtime
            self._cached_model = self.settings.ai_embed_model
            return self._image_paths, self._matrix

    def get_status(self, db: Session) -> dict[str, Any]:
        rows = db.execute(
            select(Product.image_path, Product.is_active).where(
                Product.image_path.is_not(None),
                Product.image_path != "",
            )
        ).all()
        all_paths: set[str] = set()
        active_paths: set[str] = set()
        for raw_path, is_active in rows:
            cleaned = str(raw_path).strip()
            if not cleaned:
                continue
            all_paths.add(cleaned)
            if is_active:
                active_paths.add(cleaned)

        indexed_paths: set[str] = set()
        db_path = self.settings.ai_vectors_db_path
        if db_path.is_file():
            conn = _open_vectors_db(db_path)
            try:
                vec_rows = conn.execute(
                    """
                    SELECT image_path
                    FROM image_vectors
                    WHERE model_name = ? AND dimension = ?
                    """,
                    (self.settings.ai_embed_model, VECTOR_DIMENSION),
                ).fetchall()
                indexed_paths = {str(r["image_path"]) for r in vec_rows}
            finally:
                conn.close()

        indexed_all = all_paths & indexed_paths
        indexed_active = active_paths & indexed_paths

        with self._sync_lock:
            sync_info = {
                "syncing": self._syncing,
                "total": self._sync_total,
                "processed": self._sync_processed,
                "succeeded": self._sync_succeeded,
                "failed": self._sync_failed,
                "skipped": self._sync_skipped,
                "deleted_orphans": self._sync_deleted_orphans,
                "last_error": self._last_error,
                "last_synced_at": self._last_synced_at,
            }

        return {
            "ready": len(indexed_all) > 0,
            "embed_model": self.settings.ai_embed_model,
            "total_product_images": len(all_paths),
            "active_product_images": len(active_paths),
            "indexed_images": len(indexed_all),
            "indexed_active_images": len(indexed_active),
            "missing_images": max(0, len(all_paths) - len(indexed_all)),
            **sync_info,
        }

    def start_incremental_sync(
        self,
        session_factory: sessionmaker[Session],
        *,
        embed_fn: Callable[[bytes], object] | None = None,
        transport: httpx.BaseTransport | None = None,
        background: bool = True,
    ) -> dict[str, Any]:
        if embed_fn is None and not self.settings.ai_api_key:
            raise DomainError("AI_API_KEY 未配置，无法同步图片向量。", status_code=503)

        with self._sync_lock:
            if self._syncing:
                return {"started": False, "message": "向量同步正在进行中。"}
            self._syncing = True
            self._sync_total = 0
            self._sync_processed = 0
            self._sync_succeeded = 0
            self._sync_failed = 0
            self._sync_skipped = 0
            self._sync_deleted_orphans = 0
            self._last_error = None

        resolved_transport = transport if transport is not None else self.http_transport
        if background:
            worker = threading.Thread(
                target=self._run_sync,
                args=(session_factory,),
                kwargs={"embed_fn": embed_fn, "transport": resolved_transport},
                daemon=True,
            )
            worker.start()
            return {"started": True, "message": "已启动增量向量同步。"}

        self._run_sync(session_factory, embed_fn=embed_fn, transport=resolved_transport)
        return {"started": True, "message": "增量向量同步已完成。"}

    def _run_sync(
        self,
        session_factory: sessionmaker[Session],
        *,
        embed_fn: Callable[[bytes], object] | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        try:
            with session_factory() as db:
                raw_paths = db.scalars(
                    select(Product.image_path)
                    .where(Product.image_path.is_not(None), Product.image_path != "")
                    .distinct()
                ).all()
            target_paths = sorted({str(p).strip() for p in raw_paths if p and str(p).strip()})

            conn = _open_vectors_db(self.settings.ai_vectors_db_path)
            try:
                existing_rows = conn.execute(
                    "SELECT image_path, file_sha256, model_name, dimension FROM image_vectors"
                ).fetchall()
                existing_meta = {
                    str(r["image_path"]): (str(r["file_sha256"]), str(r["model_name"]), int(r["dimension"]))
                    for r in existing_rows
                }

                target_set = set(target_paths)
                orphans = [path for path in existing_meta if path not in target_set]
                if orphans:
                    conn.executemany(
                        "DELETE FROM image_vectors WHERE image_path = ?",
                        [(p,) for p in orphans],
                    )
                    conn.commit()
                with self._sync_lock:
                    self._sync_deleted_orphans = len(orphans)

                uploads_root = self.settings.uploads_dir.resolve()
                pending: list[tuple[str, Path, str]] = []
                skipped = 0
                missing_files = 0
                for rel in target_paths:
                    meta = existing_meta.get(rel)
                    # Product image paths are immutable UUID filenames; skip disk hashing for already-indexed rows.
                    if (
                        meta is not None
                        and meta[1] == self.settings.ai_embed_model
                        and meta[2] == VECTOR_DIMENSION
                    ):
                        skipped += 1
                        continue
                    file_path = (uploads_root / rel).resolve()
                    if not file_path.is_relative_to(uploads_root) or not file_path.is_file():
                        missing_files += 1
                        continue
                    file_sha = compute_file_sha256(file_path)
                    pending.append((rel, file_path, file_sha))

                with self._sync_lock:
                    self._sync_skipped = skipped
                    self._sync_total = len(pending)
                    self._sync_failed = missing_files
                    if missing_files:
                        self._last_error = f"{missing_files} 张商品主图文件缺失，已跳过。"

                for rel, file_path, file_sha in pending:
                    try:
                        jpeg_bytes = prepare_embed_image(file_path.read_bytes())
                        if embed_fn is not None:
                            vec = normalize_vector(embed_fn(jpeg_bytes), dimension=VECTOR_DIMENSION)
                        else:
                            vec = request_embedding(
                                jpeg_bytes,
                                settings=self.settings,
                                transport=transport,
                            )
                        conn.execute(
                            """
                            INSERT INTO image_vectors (image_path, file_sha256, model_name, dimension, embedding, updated_at)
                            VALUES (?, ?, ?, ?, ?, ?)
                            ON CONFLICT(image_path) DO UPDATE SET
                                file_sha256 = excluded.file_sha256,
                                model_name = excluded.model_name,
                                dimension = excluded.dimension,
                                embedding = excluded.embedding,
                                updated_at = excluded.updated_at
                            """,
                            (
                                rel,
                                file_sha,
                                self.settings.ai_embed_model,
                                VECTOR_DIMENSION,
                                vec.tobytes(),
                                _utc_now_iso(),
                            ),
                        )
                        conn.commit()
                        with self._sync_lock:
                            self._sync_succeeded += 1
                    except Exception as exc:
                        err_text = str(exc.detail) if isinstance(exc, DomainError) else str(exc)
                        err_text = _sanitize_text(err_text, self.settings.ai_api_key)
                        with self._sync_lock:
                            self._sync_failed += 1
                            self._last_error = err_text or type(exc).__name__
                    finally:
                        with self._sync_lock:
                            self._sync_processed += 1
            finally:
                conn.close()
            self._invalidate_cache()
        except Exception as exc:
            logger.exception("Vector incremental sync failed")
            with self._sync_lock:
                self._last_error = _sanitize_text(str(exc), self.settings.ai_api_key) or type(exc).__name__
        finally:
            with self._sync_lock:
                self._syncing = False
                self._last_synced_at = _utc_now_iso()

    def search_both(
        self,
        db: Session,
        query_vector: object,
        *,
        top_k: int = DEFAULT_TOP_K,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Search active products Top-K and inactive/non-top fallback candidates against live inventory."""
        paths, matrix = self._ensure_matrix_loaded()
        if matrix is None or not paths:
            raise DomainError(
                "尚未建立商品主图向量索引，请先点击「同步新增主图向量」或导入存量向量。",
                status_code=503,
            )

        q_norm = normalize_vector(query_vector, dimension=VECTOR_DIMENSION)
        scores = np.clip(matrix @ q_norm, -1.0, 1.0).tolist()

        products = list(
            db.scalars(
                select(Product)
                .options(
                    selectinload(Product.packagings),
                    joinedload(Product.warehouse),
                )
                .where(Product.image_path.is_not(None), Product.image_path != "")
                .order_by(Product.product_code.asc(), Product.id.asc())
            ).all()
        )
        category_paths = _category_paths_map(db)

        active_by_path: dict[str, list[dict[str, Any]]] = {}
        all_by_path: dict[str, list[dict[str, Any]]] = {}
        for prod in products:
            rel = str(prod.image_path or "").strip()
            if not rel:
                continue
            item = serialize_candidate_product(prod, category_paths)
            all_by_path.setdefault(rel, []).append(item)
            if prod.is_active:
                active_by_path.setdefault(rel, []).append(item)

        ranked_all = sorted(
            ((rel, float(sim)) for rel, sim in zip(paths, scores) if rel in all_by_path),
            key=lambda pair: (-pair[1], pair[0]),
        )

        active_candidates: list[dict[str, Any]] = []
        active_top_paths: set[str] = set()
        for rel, sim in ranked_all:
            prods = active_by_path.get(rel)
            if not prods:
                continue
            active_candidates.append(
                {
                    "rank": len(active_candidates) + 1,
                    "similarity": round(sim, 6),
                    "image_path": rel,
                    "is_shared_image": len(prods) > 1,
                    "shared_product_count": len(prods),
                    "product_codes": [p["product_code"] for p in prods],
                    "products": prods,
                }
            )
            active_top_paths.add(rel)
            if len(active_candidates) >= top_k:
                break

        inactive_candidates: list[dict[str, Any]] = []
        for rel, sim in ranked_all:
            prods = all_by_path[rel]
            has_inactive = any(not p["is_active"] for p in prods)
            if rel not in active_top_paths or has_inactive:
                inactive_candidates.append(
                    {
                        "rank": len(inactive_candidates) + 1,
                        "similarity": round(sim, 6),
                        "image_path": rel,
                        "is_shared_image": len(prods) > 1,
                        "shared_product_count": len(prods),
                        "product_codes": [p["product_code"] for p in prods],
                        "products": prods,
                    }
                )
                if len(inactive_candidates) >= top_k:
                    break

        return active_candidates, inactive_candidates


def import_legacy_vectors(
    legacy_db_path: Path | str,
    *,
    session_factory: sessionmaker[Session],
    uploads_dir: Path,
    target_vectors_db: Path,
    model_name: str = "qwen3-vl-embedding",
    dimension: int = VECTOR_DIMENSION,
) -> dict[str, int]:
    """Copy matching product_code embeddings from legacy xinmao_product_vectors_v1.sqlite into v3 cache."""
    legacy_path = Path(legacy_db_path).resolve()
    if not legacy_path.is_file():
        raise FileNotFoundError(f"旧向量库不存在：{legacy_path}")

    uri = legacy_path.as_uri() + "?mode=ro"
    legacy_conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    legacy_conn.row_factory = sqlite3.Row
    legacy_conn.execute("PRAGMA query_only = ON")
    try:
        rows = legacy_conn.execute(
            """
            SELECT p.product_code, iv.embedding
            FROM products p
            JOIN image_vectors iv ON iv.image_sha256 = p.image_sha256
            WHERE p.is_deleted = 0
              AND p.product_code IS NOT NULL
              AND iv.status = 'succeeded'
              AND iv.embedding IS NOT NULL
            """
        ).fetchall()
    finally:
        legacy_conn.close()

    legacy_by_code: dict[str, bytes] = {}
    for row in rows:
        code = str(row["product_code"]).strip()
        blob = row["embedding"]
        if code and isinstance(blob, (bytes, bytearray)) and len(blob) == dimension * 4:
            legacy_by_code[code] = bytes(blob)

    with session_factory() as db:
        v3_rows = db.execute(
            select(Product.product_code, Product.image_path).where(
                Product.product_code.is_not(None),
                Product.image_path.is_not(None),
                Product.image_path != "",
            )
        ).all()

    v3_by_image: dict[str, list[str]] = {}
    for code, img_path in v3_rows:
        rel = str(img_path).strip()
        p_code = str(code).strip()
        if rel and p_code:
            v3_by_image.setdefault(rel, []).append(p_code)

    uploads_root = Path(uploads_dir).resolve()
    target_conn = _open_vectors_db(Path(target_vectors_db))
    imported = 0
    already_present = 0
    skipped_missing_file = 0
    skipped_no_legacy_match = 0

    try:
        existing_meta = {
            str(r["image_path"]): (str(r["file_sha256"]), str(r["model_name"]), int(r["dimension"]))
            for r in target_conn.execute(
                "SELECT image_path, file_sha256, model_name, dimension FROM image_vectors"
            ).fetchall()
        }

        for rel, codes in v3_by_image.items():
            matched_blob = next((legacy_by_code[c] for c in codes if c in legacy_by_code), None)
            if matched_blob is None:
                skipped_no_legacy_match += 1
                continue

            file_path = (uploads_root / rel).resolve()
            if not file_path.is_relative_to(uploads_root) or not file_path.is_file():
                skipped_missing_file += 1
                continue

            file_sha = compute_file_sha256(file_path)
            if existing_meta.get(rel) == (file_sha, model_name, dimension):
                already_present += 1
                continue

            try:
                norm_vec = normalize_vector(
                    np.frombuffer(matched_blob, dtype=np.dtype("<f4")),
                    dimension=dimension,
                )
            except ValueError:
                skipped_no_legacy_match += 1
                continue

            target_conn.execute(
                """
                INSERT INTO image_vectors (image_path, file_sha256, model_name, dimension, embedding, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(image_path) DO UPDATE SET
                    file_sha256 = excluded.file_sha256,
                    model_name = excluded.model_name,
                    dimension = excluded.dimension,
                    embedding = excluded.embedding,
                    updated_at = excluded.updated_at
                """,
                (rel, file_sha, model_name, dimension, norm_vec.tobytes(), _utc_now_iso()),
            )
            imported += 1

        target_conn.commit()
    finally:
        target_conn.close()

    return {
        "imported": imported,
        "already_present": already_present,
        "skipped_missing_file": skipped_missing_file,
        "skipped_no_legacy_match": skipped_no_legacy_match,
        "total_v3_images": len(v3_by_image),
    }
