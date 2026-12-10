"""Standardized JSON / ZIP product import and bulk data export services."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from io import BytesIO
import json
import os
from pathlib import Path, PurePosixPath
import tempfile
from typing import Any, Literal
import zipfile

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session, joinedload, selectinload

from app.database import begin_write_transaction
from app.errors import DomainError
from app.models import Category, InventoryMovement, Product, ProductPackaging, Warehouse, utc_now
from app.schemas import (
    DataExportSummaryRead,
    DataImportCommitRead,
    DataImportIssueRead,
    DataImportPreviewItemRead,
    DataImportPreviewPackagingRead,
    DataImportPreviewRead,
    DataImportPreviewSummaryRead,
    ProductUnit,
    StockUnitType,
)
from app.services import product_codes
from app.services.images import MAX_PRODUCT_IMAGE_BYTES, save_product_main_image, validate_product_image_bytes
from app.services.product_codes import BEIJING
from app.services.products import build_product_filters


SCHEMA_VERSION = 1
MAX_UPLOAD_BYTES = 100 * 1024 * 1024
MAX_JSON_BYTES = 20 * 1024 * 1024
MAX_IMPORT_ITEMS = 2000
MAX_ZIP_ENTRIES = 5000
MAX_ZIP_UNCOMPRESSED_BYTES = 300 * 1024 * 1024
INITIAL_STOCK_MOVEMENT_REMARK = "批量导入期初入库"

ALLOWED_TOP_KEYS = frozenset(
    {
        "schema_version",
        "kind",
        "items",
        "reference",
        "instructions",
        "exported_at",
        "include_images",
        "filters",
        "summary",
        "field_guide",
        "meta",
    }
)
ALLOWED_ITEM_KEYS = frozenset(
    {
        "warehouse",
        "category",
        "original_product_code",
        "size",
        "unit",
        "price",
        "remark",
        "image",
        "packagings",
    }
)
ALLOWED_PACKAGING_KEYS = frozenset(
    {
        "stock_unit_type",
        "packing_qty",
        "carton_count",
        "carton_length_cm",
        "carton_width_cm",
        "carton_height_cm",
    }
)


@dataclass(frozen=True)
class _ValidatedPackaging:
    stock_unit_type: StockUnitType
    packing_qty: int | None
    carton_count: int
    carton_length_cm: Decimal | None = None
    carton_width_cm: Decimal | None = None
    carton_height_cm: Decimal | None = None


@dataclass(frozen=True)
class _ValidatedImportItem:
    row_index: int
    warehouse_id: int
    warehouse_name: str
    category_id: int
    category_path: str
    original_product_code: str | None
    size: str
    unit: ProductUnit | None
    price: Decimal | None
    remark: str | None
    image_rel_path: str | None
    image_bytes: bytes | None
    image_filename: str | None
    packagings: tuple[_ValidatedPackaging, ...]


@dataclass(frozen=True)
class _ValidationResult:
    preview: DataImportPreviewRead
    valid_items: list[_ValidatedImportItem]


def build_import_template(db: Session) -> dict[str, Any]:
    """Return a live AI-ready JSON import template populated with valid warehouses and categories."""
    warehouses = list(
        db.scalars(select(Warehouse).order_by(Warehouse.sort_order.asc(), Warehouse.id.asc())).all()
    )
    categories = list(
        db.scalars(select(Category).order_by(Category.sort_order.asc(), Category.id.asc())).all()
    )
    category_paths = _build_category_path_list(categories)

    sample_warehouse = warehouses[0].name if warehouses else "主仓库"
    sample_category = category_paths[0] if category_paths else "一级分类/二级分类"

    return {
        "schema_version": SCHEMA_VERSION,
        "kind": "inventory_import",
        "instructions": [
            "本模板用于向库存系统批量新增带图商品；仅支持新增，不支持更新已有商品。",
            "请将修改后的 JSON 保存为 manifest.json，连同 images/ 图片目录打包为 .zip 上传（支持根目录或单层文件夹压缩）。",
            "每款商品必须填写 image（例如 \"images/SAMPLE-001.jpg\"），支持 JPG/PNG/WEBP；缺失或无效图片会被拦截。",
            "warehouse 必须精确匹配 reference.warehouses 中的仓库名称。",
            "category 必须使用「一级分类/二级分类」格式，且精确匹配 reference.categories。",
            "packagings 至少包含 1 个规格；stock_unit_type 可选 \"carton\"（默认整箱）或 \"loose\"（散件按 pcs/set 计，最多 1 条且 packing_qty 须为 null）；整箱单包装时 packing_qty 可为 null，多包装时须为不重复正整数；整箱规格可选填外箱长宽高 carton_length_cm / carton_width_cm / carton_height_cm（单位 cm，须同时填写或同时留空，散件勿填）；carton_count 为可选期初库存数量（默认 0，大于 0 将自动生成「批量导入期初入库」IN 流水）。",
            "unit 仅支持 \"pcs\"、\"set\" 或 null；price 为 RMB 单价字符串（最多两位小数）或 null。",
        ],
        "reference": {
            "warehouses": [warehouse.name for warehouse in warehouses],
            "categories": category_paths,
            "units": ["pcs", "set", None],
            "stock_unit_types": ["carton", "loose"],
        },
        "items": [
            {
                "warehouse": sample_warehouse,
                "category": sample_category,
                "original_product_code": "SAMPLE-001",
                "size": "15×15×30cm",
                "unit": "pcs",
                "price": "18.50",
                "remark": "示例商品（单包装，含期初库存）",
                "image": "images/SAMPLE-001.jpg",
                "packagings": [
                    {
                        "stock_unit_type": "carton",
                        "packing_qty": 24,
                        "carton_count": 10,
                        "carton_length_cm": "50",
                        "carton_width_cm": "40",
                        "carton_height_cm": "30",
                    }
                ],
            },
            {
                "warehouse": sample_warehouse,
                "category": sample_category,
                "original_product_code": "SAMPLE-002",
                "size": "20×20×40cm",
                "unit": "set",
                "price": "42.00",
                "remark": "示例商品（多包装，无期初库存）",
                "image": "images/SAMPLE-002.jpg",
                "packagings": [
                    {"stock_unit_type": "carton", "packing_qty": 12, "carton_count": 0},
                    {"stock_unit_type": "carton", "packing_qty": 24, "carton_count": 0},
                ],
            },
            {
                "warehouse": sample_warehouse,
                "category": sample_category,
                "original_product_code": "SAMPLE-003",
                "size": "10×10×15cm",
                "unit": "pcs",
                "price": "6.50",
                "remark": "示例商品（散件按个数入库）",
                "image": "images/SAMPLE-003.jpg",
                "packagings": [{"stock_unit_type": "loose", "packing_qty": None, "carton_count": 200}],
            },
        ],
    }


def build_import_template_zip(db: Session) -> bytes:
    """Package the live AI import manifest template with an empty images/ folder as a ZIP."""
    template = build_import_template(db)
    manifest_bytes = json.dumps(template, ensure_ascii=False, indent=2).encode("utf-8")
    buf = BytesIO()
    with zipfile.ZipFile(buf, mode="w") as archive:
        manifest_info = zipfile.ZipInfo("manifest.json", date_time=_zip_timestamp())
        manifest_info.compress_type = zipfile.ZIP_DEFLATED
        archive.writestr(manifest_info, manifest_bytes)
        images_dir_info = zipfile.ZipInfo("images/", date_time=_zip_timestamp())
        archive.writestr(images_dir_info, b"")
    return buf.getvalue()


def preview_import(
    db: Session,
    *,
    filename: str,
    raw_bytes: bytes,
) -> DataImportPreviewRead:
    """Validate an uploaded JSON or ZIP import package without mutating DB or disk."""
    return _validate_import_bundle(db, filename=filename, raw_bytes=raw_bytes).preview


def commit_import(
    db: Session,
    *,
    filename: str,
    raw_bytes: bytes,
    product_images_dir: Path,
) -> DataImportCommitRead:
    """Validate, encode images, and atomically insert imported products and initial IN movements."""
    result = _validate_import_bundle(db, filename=filename, raw_bytes=raw_bytes)
    if not result.preview.valid:
        raise DomainError(
            {
                "message": f"导入数据校验未通过，共 {len(result.preview.errors)} 处错误，请修正后再提交。",
                "errors": [issue.model_dump() for issue in result.preview.errors],
            },
            status_code=422,
        )

    saved_image_paths: list[str] = []
    resolved_image_paths: dict[int, str | None] = {}
    try:
        # Encode and persist WebP files before opening the SQLite write transaction.
        for item in result.valid_items:
            if item.image_bytes is not None:
                rel_path = save_product_main_image(
                    item.image_bytes,
                    original_filename=item.image_filename,
                    product_images_dir=product_images_dir,
                )
                saved_image_paths.append(rel_path)
                resolved_image_paths[item.row_index] = rel_path
            else:
                resolved_image_paths[item.row_index] = None

        begin_write_transaction(db)
        warehouse_ids = {item.warehouse_id for item in result.valid_items}
        category_ids = {item.category_id for item in result.valid_items}
        existing_warehouses = set(
            db.scalars(select(Warehouse.id).where(Warehouse.id.in_(warehouse_ids))).all()
        )
        missing_warehouses = warehouse_ids - existing_warehouses
        if missing_warehouses:
            raise DomainError("部分目标仓库在提交前已被删除，请重新预检后再试。", status_code=409)

        existing_categories = {
            row.id: row
            for row in db.scalars(select(Category).where(Category.id.in_(category_ids))).all()
        }
        if len(existing_categories) != len(category_ids) or any(
            category.parent_id is None for category in existing_categories.values()
        ):
            raise DomainError("部分目标分类已变更或被删除，请重新预检后再试。", status_code=409)

        created_at = product_codes.product_creation_time()
        created_at_utc = created_at.astimezone(timezone.utc).replace(tzinfo=None)
        allocated_codes = product_codes.allocate_product_codes(
            db,
            len(result.valid_items),
            created_at=created_at,
        )

        created_pairs: list[tuple[Product, list[_ValidatedPackaging]]] = []
        for item, code in zip(result.valid_items, allocated_codes, strict=True):
            product = Product(
                category_id=item.category_id,
                warehouse_id=item.warehouse_id,
                product_code=code,
                original_product_code=item.original_product_code,
                is_active=True,
                image_path=resolved_image_paths[item.row_index],
                size=item.size,
                unit=item.unit,
                price=item.price,
                remark=item.remark,
                created_at=created_at_utc,
                updated_at=created_at_utc,
                packagings=[
                    ProductPackaging(
                        stock_unit_type=pkg.stock_unit_type,
                        packing_qty=pkg.packing_qty,
                        carton_count=pkg.carton_count,
                        carton_length_cm=pkg.carton_length_cm,
                        carton_width_cm=pkg.carton_width_cm,
                        carton_height_cm=pkg.carton_height_cm,
                        sort_order=sort_order,
                        created_at=created_at_utc,
                        updated_at=created_at_utc,
                    )
                    for sort_order, pkg in enumerate(item.packagings)
                ],
            )
            db.add(product)
            created_pairs.append((product, list(item.packagings)))

        db.flush()

        initial_movement_count = 0
        total_initial_cartons = 0
        total_initial_loose_qty = 0
        for product, _pkgs in created_pairs:
            for packaging in product.packagings:
                if packaging.carton_count > 0:
                    db.add(
                        InventoryMovement(
                            product_id=product.id,
                            product_packaging_id=packaging.id,
                            warehouse_id=product.warehouse_id,
                            movement_type="IN",
                            quantity=packaging.carton_count,
                            before_carton_count=0,
                            after_carton_count=packaging.carton_count,
                            packing_qty_snapshot=packaging.packing_qty,
                            stock_unit_type_snapshot=packaging.stock_unit_type,
                            unit_snapshot=product.unit,
                            remark=INITIAL_STOCK_MOVEMENT_REMARK,
                            created_at=created_at_utc,
                        )
                    )
                    initial_movement_count += 1
                    if packaging.stock_unit_type == "loose":
                        total_initial_loose_qty += packaging.carton_count
                    else:
                        total_initial_cartons += packaging.carton_count

        db.commit()
        return DataImportCommitRead(
            created_count=len(allocated_codes),
            packaging_count=sum(len(item.packagings) for item in result.valid_items),
            image_count=len(saved_image_paths),
            initial_movement_count=initial_movement_count,
            total_initial_cartons=total_initial_cartons,
            total_initial_loose_qty=total_initial_loose_qty,
            first_product_code=allocated_codes[0] if allocated_codes else None,
            last_product_code=allocated_codes[-1] if allocated_codes else None,
            created_product_codes=allocated_codes,
        )
    except Exception:
        db.rollback()
        _cleanup_saved_images(product_images_dir, saved_image_paths)
        raise


def _scan_product_image_sizes(uploads_dir: Path) -> dict[str, int]:
    """Scan uploads/products once in memory to avoid thousands of per-row stat calls."""
    products_dir = uploads_dir.resolve() / "products"
    sizes: dict[str, int] = {}
    try:
        with os.scandir(products_dir) as entries:
            for entry in entries:
                try:
                    if entry.is_file():
                        sizes[f"products/{entry.name}"] = entry.stat().st_size
                except OSError:
                    continue
    except OSError:
        return {}
    return sizes


def get_export_summary(
    db: Session,
    *,
    uploads_dir: Path,
    search: str | None = None,
    category_id: int | None = None,
    warehouse_id: int | None = None,
    product_status: Literal["active", "inactive", "all"] = "active",
    stock_status: Literal["all", "in_stock", "zero"] = "all",
    stock_min: int | None = None,
    stock_max: int | None = None,
) -> DataExportSummaryRead:
    """Count matching products, packagings, cartons, and on-disk images for export preview."""
    filters = build_product_filters(
        db,
        search=search,
        category_id=category_id,
        warehouse_id=warehouse_id,
        product_status=product_status,
        stock_status=stock_status,
        stock_min=stock_min,
        stock_max=stock_max,
    )
    filtered_ids_stmt = select(Product.id)
    if filters:
        filtered_ids_stmt = filtered_ids_stmt.where(*filters)
    filtered_ids = filtered_ids_stmt.subquery()
    filtered_id_select = select(filtered_ids.c.id)

    product_count = int(db.scalar(select(func.count()).select_from(filtered_ids)) or 0)
    if product_count == 0:
        return DataExportSummaryRead(
            product_count=0,
            packaging_count=0,
            image_count=0,
            total_carton_count=0,
            total_loose_qty=0,
            estimated_image_bytes=0,
        )

    packaging_count_raw, total_carton_raw, total_loose_raw = db.execute(
        select(
            func.count(ProductPackaging.id),
            func.coalesce(
                func.sum(
                    case(
                        (ProductPackaging.stock_unit_type == "carton", ProductPackaging.carton_count),
                        else_=0,
                    )
                ),
                0,
            ),
            func.coalesce(
                func.sum(
                    case(
                        (ProductPackaging.stock_unit_type == "loose", ProductPackaging.carton_count),
                        else_=0,
                    )
                ),
                0,
            ),
        ).where(ProductPackaging.product_id.in_(filtered_id_select))
    ).one()

    image_paths = db.scalars(
        select(Product.image_path).where(
            Product.id.in_(filtered_id_select),
            Product.image_path.is_not(None),
        )
    ).all()

    image_count = 0
    estimated_image_bytes = 0
    if image_paths:
        size_map = _scan_product_image_sizes(uploads_dir)
        uploads_root = uploads_dir.resolve()
        for raw_path in image_paths:
            if not raw_path:
                continue
            norm = raw_path.strip().replace("\\", "/")
            if norm in size_map:
                image_count += 1
                estimated_image_bytes += size_map[norm]
            elif not (norm.startswith("products/") and "/" not in norm[len("products/"):]):
                disk_path = _resolve_existing_image(uploads_root, raw_path)
                if disk_path is not None:
                    image_count += 1
                    try:
                        estimated_image_bytes += disk_path.stat().st_size
                    except OSError:
                        pass

    return DataExportSummaryRead(
        product_count=product_count,
        packaging_count=int(packaging_count_raw or 0),
        image_count=image_count,
        total_carton_count=int(total_carton_raw or 0),
        total_loose_qty=int(total_loose_raw or 0),
        estimated_image_bytes=estimated_image_bytes,
    )


def build_export_payload(
    db: Session,
    *,
    uploads_dir: Path,
    search: str | None = None,
    category_id: int | None = None,
    warehouse_id: int | None = None,
    product_status: Literal["active", "inactive", "all"] = "active",
    stock_status: Literal["all", "in_stock", "zero"] = "all",
    stock_min: int | None = None,
    stock_max: int | None = None,
) -> tuple[dict[str, Any], list[tuple[str, Path]]]:
    """Build the standardized export manifest and list of (archive_path, disk_path) images."""
    products = _query_export_products(
        db,
        search=search,
        category_id=category_id,
        warehouse_id=warehouse_id,
        product_status=product_status,
        stock_status=stock_status,
        stock_min=stock_min,
        stock_max=stock_max,
        with_relations=True,
    )
    categories = list(db.scalars(select(Category)).all())
    category_by_id = {cat.id: cat for cat in categories}
    category_path_by_id = _build_category_path_map(categories)

    warehouse_filter_name: str | None = None
    if warehouse_id is not None:
        wh = db.get(Warehouse, warehouse_id)
        warehouse_filter_name = wh.name if wh is not None else None

    category_filter_name: str | None = None
    if category_id is not None:
        if category_id in category_path_by_id:
            category_filter_name = category_path_by_id[category_id]
        elif category_id in category_by_id:
            category_filter_name = category_by_id[category_id].name

    uploads_root = uploads_dir.resolve()
    images_to_pack: list[tuple[str, Path]] = []
    used_arcnames: set[str] = set()
    serialized_items: list[dict[str, Any]] = []
    packaging_count = 0
    total_carton_count = 0
    total_loose_qty = 0

    for product in products:
        packaging_count += len(product.packagings)
        total_carton_count += product.total_carton_count
        total_loose_qty += product.loose_qty

        image_arcname: str | None = None
        disk_path = _resolve_existing_image(uploads_root, product.image_path)
        if disk_path is not None:
            image_arcname = _allocate_image_arcname(product, disk_path, used_arcnames)
            images_to_pack.append((image_arcname, disk_path))

        serialized_items.append(
            {
                "product_code": product.product_code,
                "is_active": product.is_active,
                "warehouse": product.warehouse_name,
                "category": (
                    category_path_by_id.get(product.category_id)
                    if product.category_id is not None
                    else None
                ),
                "original_product_code": product.original_product_code,
                "size": product.size,
                "unit": product.unit,
                "price": f"{product.price:.2f}" if product.price is not None else None,
                "remark": product.remark,
                "image": image_arcname,
                "total_carton_count": product.total_carton_count,
                "loose_qty": product.loose_qty,
                "packagings": [
                    {
                        "stock_unit_type": pkg.stock_unit_type,
                        "packing_qty": pkg.packing_qty,
                        "carton_count": pkg.carton_count,
                        "carton_length_cm": _format_dim_str(pkg.carton_length_cm),
                        "carton_width_cm": _format_dim_str(pkg.carton_width_cm),
                        "carton_height_cm": _format_dim_str(pkg.carton_height_cm),
                    }
                    for pkg in sorted(product.packagings, key=lambda p: (p.sort_order, p.id))
                ],
                "created_at": _to_beijing_iso(product.created_at),
                "updated_at": _to_beijing_iso(product.updated_at),
            }
        )

    manifest: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "kind": "inventory_export",
        "exported_at": datetime.now(BEIJING).isoformat(timespec="seconds"),
        "include_images": True,
        "filters": {
            "warehouse": warehouse_filter_name,
            "category": category_filter_name,
            "status": product_status,
            "stock_status": stock_status,
            "stock_min": stock_min,
            "stock_max": stock_max,
            "search": search.strip() if search and search.strip() else None,
        },
        "summary": {
            "product_count": len(serialized_items),
            "packaging_count": packaging_count,
            "image_count": len(images_to_pack),
            "total_carton_count": total_carton_count,
            "total_loose_qty": total_loose_qty,
        },
        "field_guide": {
            "product_code": "系统唯一商品编号（按月自动分配）",
            "is_active": "商品状态：true=在用，false=已停用",
            "warehouse": "所属仓库名称",
            "category": "两级分类路径（一级分类/二级分类）",
            "original_product_code": "原货号（可选）",
            "size": "商品尺寸文本",
            "unit": "计价单位：pcs / set / null",
            "price": "单价（RMB，两位小数字符串或 null）",
            "remark": "商品备注",
            "image": "ZIP 包内图片相对路径（WebP，若商品暂无主图则为 null）",
            "packagings": "包装规格列表：stock_unit_type=carton(整箱)/loose(散件)，packing_qty=每箱装箱数（散件为 null），carton_count=当前箱数或散件个数，carton_length_cm/carton_width_cm/carton_height_cm=外箱长宽高(cm，整箱可选)",
            "total_carton_count": "所有整箱包装当前库存箱数合计",
            "loose_qty": "当前散件库存个数合计（pcs/set）",
        },
        "items": serialized_items,
    }
    return manifest, images_to_pack


def write_export_zip_tempfile(
    manifest: dict[str, Any],
    images: list[tuple[str, Path]],
) -> Path:
    """Write standardized manifest.json and images into a temporary ZIP archive."""
    tmp = tempfile.NamedTemporaryFile(prefix="inventory-export-", suffix=".zip", delete=False)
    tmp_path = Path(tmp.name)
    tmp.close()
    try:
        manifest_bytes = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
        with zipfile.ZipFile(tmp_path, mode="w") as archive:
            manifest_info = zipfile.ZipInfo("manifest.json", date_time=_zip_timestamp())
            manifest_info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(manifest_info, manifest_bytes)
            for arcname, disk_path in images:
                # Images are already compressed WebP; ZIP_STORED avoids wasted CPU and time.
                archive.write(disk_path, arcname=arcname, compress_type=zipfile.ZIP_STORED)
        return tmp_path
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def build_export_filename() -> str:
    today = datetime.now(BEIJING).date().isoformat()
    return f"inventory_export_{today}.zip"


def _query_export_products(
    db: Session,
    *,
    search: str | None,
    category_id: int | None,
    warehouse_id: int | None,
    product_status: Literal["active", "inactive", "all"],
    stock_status: Literal["all", "in_stock", "zero"],
    stock_min: int | None,
    stock_max: int | None,
    with_relations: bool,
) -> list[Product]:
    filters = build_product_filters(
        db,
        search=search,
        category_id=category_id,
        warehouse_id=warehouse_id,
        product_status=product_status,
        stock_status=stock_status,
        stock_min=stock_min,
        stock_max=stock_max,
    )
    statement = select(Product).options(selectinload(Product.packagings))
    if with_relations:
        statement = statement.options(
            joinedload(Product.warehouse),
            joinedload(Product.category),
        )
    if filters:
        statement = statement.where(*filters)
    statement = statement.order_by(*product_codes.product_code_ordering())
    return list(db.scalars(statement).all())


def _validate_import_bundle(
    db: Session,
    *,
    filename: str,
    raw_bytes: bytes,
) -> _ValidationResult:
    root_obj, zip_archive, zip_entries = _extract_import_source(filename, raw_bytes)
    source_type: Literal["zip"] = "zip"
    try:
        if not isinstance(root_obj, dict):
            raise DomainError("导入 JSON 根节点必须是对象（{...}）。", status_code=422)

        unknown_top = set(root_obj.keys()) - ALLOWED_TOP_KEYS
        if unknown_top:
            raise DomainError(
                f"导入文件根节点包含未定义字段：{', '.join(sorted(unknown_top))}",
                status_code=422,
            )

        version = root_obj.get("schema_version")
        if isinstance(version, bool) or version != SCHEMA_VERSION:
            raise DomainError(
                f"不支持的 schema_version：{version!r}，当前仅支持 {SCHEMA_VERSION}。",
                status_code=422,
            )

        kind = root_obj.get("kind")
        if kind is not None and kind not in {"inventory_import", "inventory_export"}:
            raise DomainError(f"不支持的导入类型 kind：{kind!r}。", status_code=422)

        raw_items = root_obj.get("items")
        if not isinstance(raw_items, list) or len(raw_items) == 0:
            raise DomainError("items 必须是非空数组，至少包含 1 个商品。", status_code=422)
        if len(raw_items) > MAX_IMPORT_ITEMS:
            raise DomainError(
                f"单次最多导入 {MAX_IMPORT_ITEMS} 款商品（当前 {len(raw_items)} 款），请分批上传。",
                status_code=422,
            )

        warehouses = list(db.scalars(select(Warehouse)).all())
        warehouse_by_key = {warehouse.name.strip().lower(): warehouse for warehouse in warehouses}

        categories = list(db.scalars(select(Category)).all())
        category_by_key, root_category_names = _build_category_lookup(categories)

        existing_original_codes = {
            code.strip().lower()
            for code in db.scalars(
                select(Product.original_product_code).where(Product.original_product_code.is_not(None))
            ).all()
            if code and code.strip()
        }
        batch_original_codes: set[str] = set()

        preview_items: list[DataImportPreviewItemRead] = []
        valid_items: list[_ValidatedImportItem] = []
        all_errors: list[DataImportIssueRead] = []
        all_warnings: list[DataImportIssueRead] = []
        referenced_zip_paths: set[str] = set()

        for index, raw_item in enumerate(raw_items, start=1):
            validated, preview_item, row_errors, row_warnings, ref_path = _validate_one_item(
                row_index=index,
                raw_item=raw_item,
                warehouse_by_key=warehouse_by_key,
                category_by_key=category_by_key,
                root_category_names=root_category_names,
                existing_original_codes=existing_original_codes,
                batch_original_codes=batch_original_codes,
                zip_archive=zip_archive,
                zip_entries=zip_entries,
            )
            preview_items.append(preview_item)
            all_errors.extend(row_errors)
            all_warnings.extend(row_warnings)
            if ref_path is not None:
                referenced_zip_paths.add(ref_path)
            if validated is not None:
                valid_items.append(validated)

        unused_files = sorted(set(zip_entries.keys()) - referenced_zip_paths)
        if unused_files:
            sample = ", ".join(unused_files[:3])
            suffix = " 等" if len(unused_files) > 3 else ""
            all_warnings.append(
                DataImportIssueRead(
                    row_index=None,
                    field="images",
                    message=f"ZIP 包中有 {len(unused_files)} 个未被引用的文件（{sample}{suffix}），导入时将被忽略。",
                )
            )

        valid_count = sum(1 for item in preview_items if not item.errors)
        error_count = len(preview_items) - valid_count
        packaging_count = sum(len(item.packagings) for item in preview_items)
        image_count = sum(1 for item in preview_items if item.has_image)
        total_initial_cartons = sum(
            pkg.carton_count
            for item in preview_items
            for pkg in item.packagings
            if pkg.stock_unit_type == "carton"
        )
        total_initial_loose_qty = sum(
            pkg.carton_count
            for item in preview_items
            for pkg in item.packagings
            if pkg.stock_unit_type == "loose"
        )

        preview = DataImportPreviewRead(
            source_type=source_type,
            filename=Path(filename).name or f"import.{source_type}",
            valid=len(all_errors) == 0,
            summary=DataImportPreviewSummaryRead(
                total_items=len(preview_items),
                valid_items=valid_count,
                error_items=error_count,
                packaging_count=packaging_count,
                image_count=image_count,
                total_initial_cartons=total_initial_cartons,
                total_initial_loose_qty=total_initial_loose_qty,
                warning_count=len(all_warnings),
            ),
            items=preview_items,
            errors=all_errors,
            warnings=all_warnings,
        )
        return _ValidationResult(
            preview=preview,
            valid_items=valid_items if len(all_errors) == 0 else [],
        )
    finally:
        if zip_archive is not None:
            zip_archive.close()


def _extract_import_source(
    filename: str,
    raw_bytes: bytes,
) -> tuple[Any, zipfile.ZipFile, dict[str, zipfile.ZipInfo]]:
    safe_name = filename.replace("\\", "/")
    suffix = PurePosixPath(safe_name).suffix.lower()
    if suffix != ".zip":
        raise DomainError(
            "仅支持上传带图 .zip 压缩包（内含 manifest.json 与 images/ 目录）。",
            status_code=415,
        )
    if not raw_bytes:
        raise DomainError("上传的 ZIP 文件不能为空。", status_code=400)

    try:
        archive = zipfile.ZipFile(BytesIO(raw_bytes))
    except zipfile.BadZipFile as error:
        raise DomainError("无法解析 ZIP 压缩包，请检查文件是否损坏。", status_code=400) from error

    try:
        infolist = archive.infolist()
        if len(infolist) > MAX_ZIP_ENTRIES:
            raise DomainError(f"ZIP 包内条目不能超过 {MAX_ZIP_ENTRIES} 个。", status_code=413)

        total_uncompressed = 0
        normalized_entries: dict[str, zipfile.ZipInfo] = {}
        for info in infolist:
            norm = _normalize_zip_entry_path(info.filename)
            if norm is None:
                continue
            if _is_zip_symlink(info):
                raise DomainError(f"ZIP 包内禁止包含符号链接：{norm}", status_code=422)
            if info.is_dir() or info.filename.endswith(("/", "\\")):
                continue
            total_uncompressed += info.file_size
            if total_uncompressed > MAX_ZIP_UNCOMPRESSED_BYTES:
                raise DomainError("ZIP 包解压后总大小不能超过 300MB。", status_code=413)
            if norm in normalized_entries:
                raise DomainError(f"ZIP 包中存在重复路径：{norm}", status_code=422)
            normalized_entries[norm] = info

        if not normalized_entries:
            raise DomainError("ZIP 压缩包中没有有效文件。", status_code=422)

        manifest_path, prefix = _locate_manifest_in_zip(normalized_entries)
        manifest_info = normalized_entries[manifest_path]
        if manifest_info.file_size > MAX_JSON_BYTES:
            raise DomainError("manifest.json 不能超过 20MB。", status_code=413)

        manifest_bytes = _read_zip_entry_bounded(archive, manifest_info, MAX_JSON_BYTES, "manifest.json")
        manifest_obj = _parse_json_bytes(manifest_bytes, "manifest.json")

        relative_entries: dict[str, zipfile.ZipInfo] = {}
        for full_path, info in normalized_entries.items():
            if full_path == manifest_path:
                continue
            rel = full_path[len(prefix):] if prefix else full_path
            if rel:
                relative_entries[rel] = info

        return manifest_obj, archive, relative_entries
    except Exception:
        archive.close()
        raise


def _validate_one_item(
    *,
    row_index: int,
    raw_item: Any,
    warehouse_by_key: dict[str, Warehouse],
    category_by_key: dict[str, tuple[Category, str]],
    root_category_names: set[str],
    existing_original_codes: set[str],
    batch_original_codes: set[str],
    zip_archive: zipfile.ZipFile,
    zip_entries: dict[str, zipfile.ZipInfo],
) -> tuple[
    _ValidatedImportItem | None,
    DataImportPreviewItemRead,
    list[DataImportIssueRead],
    list[DataImportIssueRead],
    str | None,
]:
    errors: list[DataImportIssueRead] = []
    warnings: list[DataImportIssueRead] = []

    def add_error(field: str, msg: str) -> None:
        errors.append(DataImportIssueRead(row_index=row_index, field=field, message=msg))

    def add_warning(field: str, msg: str) -> None:
        warnings.append(DataImportIssueRead(row_index=row_index, field=field, message=msg))

    if not isinstance(raw_item, dict):
        add_error("item", "商品条目必须是 JSON 对象。")
        return (
            None,
            DataImportPreviewItemRead(
                row_index=row_index,
                warehouse="",
                category="",
                original_product_code=None,
                size="",
                unit=None,
                price=None,
                remark=None,
                image=None,
                has_image=False,
                packagings=[],
                warnings=[],
                errors=[issue.message for issue in errors],
            ),
            errors,
            warnings,
            None,
        )

    extra_keys = set(raw_item.keys()) - ALLOWED_ITEM_KEYS
    if extra_keys:
        add_error("fields", f"包含未定义字段：{', '.join(sorted(extra_keys))}")

    # Warehouse
    raw_warehouse = raw_item.get("warehouse")
    warehouse_obj: Warehouse | None = None
    warehouse_display = str(raw_warehouse).strip() if isinstance(raw_warehouse, str) else ""
    if not isinstance(raw_warehouse, str) or not warehouse_display:
        add_error("warehouse", "仓库名称（warehouse）不能为空。")
    else:
        warehouse_obj = warehouse_by_key.get(warehouse_display.lower())
        if warehouse_obj is None:
            add_error("warehouse", f"仓库「{warehouse_display}」不存在。")
        else:
            warehouse_display = warehouse_obj.name

    # Category (Parent/Child)
    raw_category = raw_item.get("category")
    category_obj: Category | None = None
    category_display = str(raw_category).strip() if isinstance(raw_category, str) else ""
    if not isinstance(raw_category, str) or not category_display:
        add_error("category", "分类（category）不能为空，格式为「一级分类/二级分类」。")
    else:
        parts = [part.strip() for part in category_display.split("/")]
        if len(parts) != 2 or not parts[0] or not parts[1]:
            if category_display.lower() in root_category_names:
                add_error("category", f"「{category_display}」是一级分类，请填写「一级分类/二级分类」。")
            else:
                add_error("category", f"分类「{category_display}」格式须为「一级分类/二级分类」。")
        else:
            matched = category_by_key.get(f"{parts[0]}/{parts[1]}".lower())
            if matched is None:
                add_error("category", f"二级分类「{parts[0]}/{parts[1]}」不存在。")
            else:
                category_obj, category_display = matched

    # Original product code
    raw_orig_code = raw_item.get("original_product_code")
    original_product_code: str | None = None
    if raw_orig_code is not None:
        if not isinstance(raw_orig_code, str):
            add_error("original_product_code", "原货号（original_product_code）须为字符串或 null。")
        else:
            trimmed_orig = raw_orig_code.strip()
            if trimmed_orig:
                if len(trimmed_orig) > 100:
                    add_error("original_product_code", "原货号长度不能超过 100 个字符。")
                else:
                    original_product_code = trimmed_orig
                    orig_key = trimmed_orig.lower()
                    if orig_key in existing_original_codes:
                        add_warning("original_product_code", f"原货号「{trimmed_orig}」在库中已存在。")
                    elif orig_key in batch_original_codes:
                        add_warning("original_product_code", f"原货号「{trimmed_orig}」在本批次中重复。")
                    batch_original_codes.add(orig_key)

    # Size
    raw_size = raw_item.get("size")
    size = ""
    if raw_size is not None:
        if not isinstance(raw_size, str):
            add_error("size", "尺寸（size）须为字符串或 null。")
        else:
            trimmed_size = raw_size.strip()
            if len(trimmed_size) > 200:
                add_error("size", "尺寸长度不能超过 200 个字符。")
            else:
                size = trimmed_size

    # Unit
    raw_unit = raw_item.get("unit")
    unit: ProductUnit | None = None
    if raw_unit is not None:
        if not isinstance(raw_unit, str):
            add_error("unit", "单位（unit）须为 \"pcs\"、\"set\" 或 null。")
        else:
            trimmed_unit = raw_unit.strip().lower()
            if trimmed_unit in {"pcs", "set"}:
                unit = trimmed_unit  # type: ignore[assignment]
            elif trimmed_unit != "":
                add_error("unit", f"不支持的单位「{raw_unit}」，仅支持 \"pcs\"、\"set\" 或 null。")

    # Price
    price, price_error = _parse_price(raw_item.get("price"))
    if price_error is not None:
        add_error("price", price_error)

    # Remark
    raw_remark = raw_item.get("remark")
    remark: str | None = None
    if raw_remark is not None:
        if not isinstance(raw_remark, str):
            add_error("remark", "备注（remark）须为字符串或 null。")
        else:
            trimmed_remark = raw_remark.strip()
            if trimmed_remark:
                if len(trimmed_remark) > 2000:
                    add_error("remark", "备注长度不能超过 2000 个字符。")
                else:
                    remark = trimmed_remark

    # Packagings
    validated_packagings, pkg_errors = _parse_packagings(raw_item.get("packagings"))
    for msg in pkg_errors:
        add_error("packagings", msg)

    # Image (mandatory)
    raw_image = raw_item.get("image")
    image_rel_path: str | None = None
    image_bytes: bytes | None = None
    image_filename: str | None = None
    if raw_image is None:
        add_error("image", "图片路径（image）不能为空，每款商品必须提供有效图片。")
    elif not isinstance(raw_image, str):
        add_error("image", "图片路径（image）须为字符串。")
    else:
        trimmed_image = raw_image.strip()
        if not trimmed_image:
            add_error("image", "图片路径（image）不能为空，每款商品必须提供有效图片。")
        else:
            norm_img = _normalize_relative_image_path(trimmed_image)
            if norm_img is None:
                add_error("image", f"图片路径不合法：{trimmed_image}")
            else:
                image_rel_path = norm_img
                info = zip_entries.get(norm_img)
                if info is None:
                    add_error("image", f"ZIP 包中找不到图片：{norm_img}")
                else:
                    try:
                        if info.file_size > MAX_PRODUCT_IMAGE_BYTES:
                            raise DomainError("图片不能超过 10MB。", status_code=413)
                        image_filename = PurePosixPath(norm_img).name
                        candidate_bytes = _read_zip_entry_bounded(
                            zip_archive,
                            info,
                            MAX_PRODUCT_IMAGE_BYTES,
                            norm_img,
                        )
                        validate_product_image_bytes(candidate_bytes, image_filename)
                        image_bytes = candidate_bytes
                    except DomainError as exc:
                        add_error("image", f"图片 {norm_img} 无效：{exc.detail}")

    preview_item = DataImportPreviewItemRead(
        row_index=row_index,
        warehouse=warehouse_display,
        category=category_display,
        original_product_code=original_product_code,
        size=size,
        unit=unit,
        price=f"{price:.2f}" if price is not None else None,
        remark=remark,
        image=image_rel_path,
        has_image=image_bytes is not None,
        packagings=[
            DataImportPreviewPackagingRead(
                stock_unit_type=pkg.stock_unit_type,
                packing_qty=pkg.packing_qty,
                carton_count=pkg.carton_count,
                carton_length_cm=_format_dim_str(pkg.carton_length_cm),
                carton_width_cm=_format_dim_str(pkg.carton_width_cm),
                carton_height_cm=_format_dim_str(pkg.carton_height_cm),
            )
            for pkg in validated_packagings
        ],
        warnings=[issue.message for issue in warnings],
        errors=[issue.message for issue in errors],
    )

    if errors or warehouse_obj is None or category_obj is None or image_bytes is None:
        return None, preview_item, errors, warnings, image_rel_path

    return (
        _ValidatedImportItem(
            row_index=row_index,
            warehouse_id=warehouse_obj.id,
            warehouse_name=warehouse_obj.name,
            category_id=category_obj.id,
            category_path=category_display,
            original_product_code=original_product_code,
            size=size,
            unit=unit,
            price=price,
            remark=remark,
            image_rel_path=image_rel_path,
            image_bytes=image_bytes,
            image_filename=image_filename,
            packagings=tuple(validated_packagings),
        ),
        preview_item,
        errors,
        warnings,
        image_rel_path,
    )


def _parse_price(raw_price: Any) -> tuple[Decimal | None, str | None]:
    if raw_price is None:
        return None, None
    if isinstance(raw_price, bool):
        return None, "单价（price）不能为布尔值。"
    if isinstance(raw_price, str):
        text = raw_price.strip()
        if not text:
            return None, None
    elif isinstance(raw_price, (int, float)):
        text = str(raw_price)
    else:
        return None, "单价（price）须为数字、数字字符串或 null。"

    try:
        value = Decimal(text)
    except InvalidOperation:
        return None, f"单价格式无效：{raw_price!r}。"
    if not value.is_finite():
        return None, "单价必须是有效数字。"
    if value < 0:
        return None, "单价不能为负数。"
    quantized = value.quantize(Decimal("0.01"))
    if value != quantized:
        return None, f"单价「{text}」最多支持两位小数。"
    if quantized >= Decimal("10000000000"):
        return None, "单价超出允许范围（最多 10 位整数）。"
    return quantized, None


def _format_dim_str(value: Decimal | None) -> str | None:
    if value is None:
        return None
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def _parse_dimension_cm(raw_val: Any, label: str) -> tuple[Decimal | None, str | None]:
    if raw_val is None:
        return None, None
    if isinstance(raw_val, bool):
        return None, f"{label}不能为布尔值。"
    if isinstance(raw_val, str):
        text = raw_val.strip()
        if not text:
            return None, None
    elif isinstance(raw_val, (int, float)):
        text = str(raw_val)
    else:
        return None, f"{label}须为正数、数字字符串或 null。"

    try:
        value = Decimal(text)
    except InvalidOperation:
        return None, f"{label}格式无效：{raw_val!r}。"
    if not value.is_finite():
        return None, f"{label}必须是有效数字。"
    if value <= 0:
        return None, f"{label}必须大于 0。"
    quantized = value.quantize(Decimal("0.01"))
    if value != quantized:
        return None, f"{label}「{text}」最多支持两位小数。"
    if quantized >= Decimal("1000000"):
        return None, f"{label}超出允许范围（须小于 1000000 cm）。"
    return quantized, None


def _parse_packagings(raw_packagings: Any) -> tuple[list[_ValidatedPackaging], list[str]]:
    if not isinstance(raw_packagings, list) or len(raw_packagings) == 0:
        return [], ["包装规格（packagings）须为非空数组，至少包含 1 个规格。"]

    parsed: list[_ValidatedPackaging] = []
    errors: list[str] = []
    for idx, entry in enumerate(raw_packagings, start=1):
        if not isinstance(entry, dict):
            errors.append(f"第 {idx} 个包装规格必须是对象。")
            continue
        extra = set(entry.keys()) - ALLOWED_PACKAGING_KEYS
        if extra:
            errors.append(f"第 {idx} 个包装规格包含未定义字段：{', '.join(sorted(extra))}。")
            continue

        raw_unit_type = entry.get("stock_unit_type", "carton")
        if raw_unit_type is None:
            stock_unit_type: StockUnitType = "carton"
        elif raw_unit_type in {"carton", "loose"}:
            stock_unit_type = raw_unit_type  # type: ignore[assignment]
        else:
            errors.append(f"第 {idx} 个包装的 stock_unit_type 仅支持 \"carton\" 或 \"loose\"。")
            continue

        raw_qty = entry.get("packing_qty")
        packing_qty: int | None
        if raw_qty is None:
            packing_qty = None
        elif isinstance(raw_qty, bool) or not isinstance(raw_qty, int) or raw_qty <= 0:
            errors.append(f"第 {idx} 个包装的 packing_qty 须为正整数或 null。")
            continue
        elif stock_unit_type == "loose":
            errors.append(f"第 {idx} 个散件规格的 packing_qty 必须为 null。")
            continue
        else:
            packing_qty = raw_qty

        raw_carton = entry.get("carton_count", 0)
        if raw_carton is None:
            carton_count = 0
        elif isinstance(raw_carton, bool) or not isinstance(raw_carton, int) or raw_carton < 0:
            errors.append(f"第 {idx} 个包装的 carton_count 须为非负整数。")
            continue
        else:
            carton_count = raw_carton

        dim_values: list[Decimal | None] = []
        dim_failed = False
        for dim_key, dim_label in (
            ("carton_length_cm", "外箱长"),
            ("carton_width_cm", "外箱宽"),
            ("carton_height_cm", "外箱高"),
        ):
            parsed_dim, dim_err = _parse_dimension_cm(
                entry.get(dim_key), f"第 {idx} 个包装的{dim_label}（{dim_key}）"
            )
            if dim_err is not None:
                errors.append(dim_err)
                dim_failed = True
                break
            dim_values.append(parsed_dim)
        if dim_failed:
            continue

        length_cm, width_cm, height_cm = dim_values
        if stock_unit_type == "loose" and any(v is not None for v in dim_values):
            errors.append(f"第 {idx} 个散件规格不能填写外箱尺寸。")
            continue
        if any(v is not None for v in dim_values) and any(v is None for v in dim_values):
            errors.append(f"第 {idx} 个包装的外箱长、宽、高须同时填写或同时留空。")
            continue

        parsed.append(
            _ValidatedPackaging(
                stock_unit_type=stock_unit_type,
                packing_qty=packing_qty,
                carton_count=carton_count,
                carton_length_cm=length_cm,
                carton_width_cm=width_cm,
                carton_height_cm=height_cm,
            )
        )

    if errors:
        return parsed, errors

    loose_pkgs = [pkg for pkg in parsed if pkg.stock_unit_type == "loose"]
    if len(loose_pkgs) > 1:
        errors.append("同一商品最多只能包含 1 条散件规格（stock_unit_type=\"loose\"）。")
    carton_quantities = [pkg.packing_qty for pkg in parsed if pkg.stock_unit_type == "carton"]
    if len(carton_quantities) > 1 and any(qty is None for qty in carton_quantities):
        errors.append("多包装规格的每箱装箱数（packing_qty）不能为空。")
    if len(carton_quantities) != len(set(carton_quantities)):
        errors.append("同一商品的包装规格不能包含重复的装箱数。")
    return parsed, errors


def _parse_json_bytes(raw_bytes: bytes, label: str) -> Any:
    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise DomainError(f"{label} 必须为 UTF-8 编码。", status_code=422) from error
    try:
        return json.loads(text)
    except json.JSONDecodeError as error:
        raise DomainError(f"{label} 格式错误（第 {error.lineno} 行）：{error.msg}", status_code=422) from error


def _normalize_zip_entry_path(raw_name: str) -> str | None:
    normalized = raw_name.replace("\\", "/")
    if not normalized or normalized.startswith("__MACOSX/") or normalized == "__MACOSX":
        return None
    if normalized.startswith("/") or ":" in normalized or "\x00" in normalized:
        raise DomainError(f"ZIP 包内存在不安全路径：{raw_name}", status_code=422)
    parts = [part for part in normalized.split("/") if part not in {"", "."}]
    if not parts:
        return None
    if any(part == ".." for part in parts):
        raise DomainError(f"ZIP 包内存在非法上级路径：{raw_name}", status_code=422)
    if parts[-1] == ".DS_Store":
        return None
    return "/".join(parts)


def _normalize_relative_image_path(raw_path: str) -> str | None:
    normalized = raw_path.strip().replace("\\", "/")
    while normalized.startswith("./"):
        normalized = normalized[2:]
    if (
        not normalized
        or normalized.lower().startswith("data:")
        or normalized.startswith("/")
        or ":" in normalized
        or "\x00" in normalized
    ):
        return None
    parts = [part for part in normalized.split("/") if part not in {"", "."}]
    if not parts or any(part == ".." for part in parts):
        return None
    return "/".join(parts)


def _is_zip_symlink(info: zipfile.ZipInfo) -> bool:
    return ((info.external_attr >> 16) & 0o170000) == 0o120000


def _locate_manifest_in_zip(entries: dict[str, zipfile.ZipInfo]) -> tuple[str, str]:
    if "manifest.json" in entries:
        return "manifest.json", ""
    top_dirs = {path.split("/", 1)[0] for path in entries if "/" in path}
    if len(top_dirs) == 1 and all("/" in path for path in entries):
        root_dir = next(iter(top_dirs))
        candidate = f"{root_dir}/manifest.json"
        if candidate in entries:
            return candidate, f"{root_dir}/"
    raise DomainError("ZIP 压缩包根目录（或唯一顶层目录）下必须包含 manifest.json。", status_code=422)


def _read_zip_entry_bounded(
    archive: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    max_bytes: int,
    label: str,
) -> bytes:
    with archive.open(info, "r") as stream:
        data = stream.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise DomainError(f"ZIP 内文件 {label} 体积超出限制。", status_code=413)
    return data


def _build_category_path_list(categories: list[Category]) -> list[str]:
    roots = [cat for cat in categories if cat.parent_id is None]
    children_by_parent: dict[int, list[Category]] = {}
    for cat in categories:
        if cat.parent_id is not None:
            children_by_parent.setdefault(cat.parent_id, []).append(cat)

    paths: list[str] = []
    for root in sorted(roots, key=lambda item: (item.sort_order, item.id)):
        for child in sorted(
            children_by_parent.get(root.id, []),
            key=lambda item: (item.sort_order, item.id),
        ):
            paths.append(f"{root.name}/{child.name}")
    return paths


def _build_category_lookup(
    categories: list[Category],
) -> tuple[dict[str, tuple[Category, str]], set[str]]:
    by_id = {cat.id: cat for cat in categories}
    root_names = {cat.name.strip().lower() for cat in categories if cat.parent_id is None}
    lookup: dict[str, tuple[Category, str]] = {}
    for cat in categories:
        if cat.parent_id is None:
            continue
        parent = by_id.get(cat.parent_id)
        if parent is None:
            continue
        display_path = f"{parent.name}/{cat.name}"
        key = f"{parent.name.strip()}/{cat.name.strip()}".lower()
        lookup[key] = (cat, display_path)
    return lookup, root_names


def _build_category_path_map(categories: list[Category]) -> dict[int, str]:
    by_id = {cat.id: cat for cat in categories}
    mapping: dict[int, str] = {}
    for cat in categories:
        if cat.parent_id is None:
            mapping[cat.id] = cat.name
        else:
            parent = by_id.get(cat.parent_id)
            mapping[cat.id] = f"{parent.name}/{cat.name}" if parent is not None else cat.name
    return mapping


def _resolve_existing_image(uploads_root: Path, image_path: str | None) -> Path | None:
    if not image_path:
        return None
    normalized = image_path.strip().replace("\\", "/")
    rel = PurePosixPath(normalized)
    if (
        not normalized
        or rel.is_absolute()
        or ":" in normalized
        or any(part == ".." for part in rel.parts)
    ):
        return None
    candidate = (uploads_root / Path(*rel.parts)).resolve()
    if not candidate.is_relative_to(uploads_root) or not candidate.is_file():
        return None
    return candidate


def _allocate_image_arcname(
    product: Product,
    disk_path: Path,
    used_arcnames: set[str],
) -> str:
    ext = disk_path.suffix.lower() or ".webp"
    base = (product.product_code or f"product_{product.id}").strip() or f"product_{product.id}"
    candidate = f"images/{base}{ext}"
    if candidate not in used_arcnames:
        used_arcnames.add(candidate)
        return candidate
    suffix_idx = 2
    while True:
        alt = f"images/{base}_{suffix_idx}{ext}"
        if alt not in used_arcnames:
            used_arcnames.add(alt)
            return alt
        suffix_idx += 1


def _to_beijing_iso(dt: datetime) -> str:
    aware = dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt
    return aware.astimezone(BEIJING).isoformat(timespec="seconds")


def _zip_timestamp() -> tuple[int, int, int, int, int, int]:
    now = datetime.now(BEIJING)
    year = max(1980, now.year)
    return (year, now.month, now.day, now.hour, now.minute, now.second)


def _cleanup_saved_images(product_images_dir: Path, saved_rel_paths: list[str]) -> None:
    uploads_root = product_images_dir.parent.resolve()
    for rel_path in saved_rel_paths:
        target = (uploads_root / rel_path).resolve()
        if target.is_relative_to(uploads_root):
            target.unlink(missing_ok=True)
