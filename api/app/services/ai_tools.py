"""Read/write tool definitions, preview builders, and commit handlers for the AI assistant."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload, selectinload

from app.config import Settings
from app.errors import DomainError
from app.models import Category, Product, ProductPackaging, Warehouse
from app.schemas import (
    BatchStockOutCommitRequest,
    BatchStockOutItem,
    CategoryTreeNode,
    ProductBatchCategoryRequest,
    ProductBatchIdsRequest,
    ProductCreate,
    ProductPackagingCreate,
    ProductPackagingUpdate,
    ProductUpdate,
    StockAdjustmentCreate,
    StockMovementCreate,
)
from app.services import (
    categories as category_service,
    dashboard as dashboard_service,
    inventory as inventory_service,
    products as product_service,
    warehouses as warehouse_service,
)
from app.services.product_codes import BEIJING


READ_TOOL_NAMES = frozenset(
    {
        "get_dashboard_summary",
        "list_warehouses_and_categories",
        "search_products",
        "get_product_detail",
        "list_inventory_movements",
    }
)

WRITE_TOOL_TO_ACTION = {
    "propose_stock_in": "stock_in",
    "propose_stock_out": "stock_out",
    "propose_stock_adjust": "stock_adjust",
    "propose_batch_stock_out": "batch_stock_out",
    "propose_create_product": "create_product",
    "propose_update_product": "update_product",
    "propose_batch_update_category": "batch_update_category",
    "propose_set_product_active": "set_product_active",
}

TOOL_LABELS = {
    "get_dashboard_summary": "库存概览",
    "list_warehouses_and_categories": "仓库与分类",
    "search_products": "商品库存",
    "get_product_detail": "商品详情",
    "list_inventory_movements": "库存流水",
}


@dataclass(frozen=True)
class ActionProposal:
    action_type: str
    title: str
    tone: str
    summary_lines: list[str]
    warnings: list[str]
    payload: dict[str, Any]
    snapshots: list[dict[str, int]]
    image_path: str | None = None
    product_previews: list[dict[str, str | None]] = field(default_factory=list)


TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "get_dashboard_summary",
            "description": "获取库存系统总览：在用商品数、总库存箱数、零库存商品数、按大类和仓库的分布。",
            "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_warehouses_and_categories",
            "description": "列出所有仓库（含商品数和箱数）及两级分类树，用于将中文仓库名或分类名映射为准确 ID。",
            "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_products",
            "description": "按关键词（系统货号/原货号/尺寸/备注）、仓库、分类、启停状态或箱数范围查询商品及各包装规格。",
            "parameters": {
                "type": "object",
                "properties": {
                    "search": {"type": "string", "description": "搜索关键词，匹配货号、原货号、尺寸或备注。"},
                    "category_id": {"type": "integer", "minimum": 1, "description": "一级或二级分类 ID。"},
                    "warehouse_id": {"type": "integer", "minimum": 1, "description": "仓库 ID。"},
                    "status": {
                        "type": "string",
                        "enum": ["active", "inactive", "all"],
                        "description": "商品状态，默认 active。",
                    },
                    "stock_status": {
                        "type": "string",
                        "enum": ["all", "in_stock", "zero"],
                        "description": "库存状态筛选，默认 all。",
                    },
                    "stock_min": {"type": "integer", "description": "最小总箱数。"},
                    "stock_max": {"type": "integer", "description": "最大总箱数。"},
                    "page": {"type": "integer", "minimum": 1, "default": 1},
                    "page_size": {"type": "integer", "minimum": 1, "maximum": 50, "default": 20},
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_product_detail",
            "description": "根据商品系统编号（如 251110、261201）获取单个商品的完整属性、仓库/分类名称及全部包装规格明细。",
            "parameters": {
                "type": "object",
                "properties": {
                    "product_code": {"type": "string", "description": "商品系统编号，如 251110。"},
                },
                "required": ["product_code"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_inventory_movements",
            "description": "查询库存流水（入库 IN、出库 OUT、盘点 ADJUST），支持按货号、类型、仓库和北京时间日期范围筛选。",
            "parameters": {
                "type": "object",
                "properties": {
                    "search": {"type": "string", "description": "按系统货号或原货号模糊搜索。"},
                    "product_code": {"type": "string", "description": "精确筛选指定系统编号的流水。"},
                    "movement_type": {"type": "string", "enum": ["IN", "OUT", "ADJUST"]},
                    "warehouse_id": {"type": "integer", "minimum": 1},
                    "start_date": {"type": "string", "description": "开始日期 YYYY-MM-DD（北京时间）。"},
                    "end_date": {"type": "string", "description": "结束日期 YYYY-MM-DD（北京时间）。"},
                    "page": {"type": "integer", "minimum": 1, "default": 1},
                    "page_size": {"type": "integer", "minimum": 1, "maximum": 50, "default": 20},
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "propose_stock_in",
            "description": "生成【商品入库】待确认操作卡片（不会直接改库）。必须传入准确的系统编号 product_code；单包装可省略 packing_qty，多包装或新增包装需填写装箱数。",
            "parameters": {
                "type": "object",
                "properties": {
                    "product_code": {"type": "string", "description": "商品系统编号，如 251110。"},
                    "quantity": {"type": "integer", "minimum": 1, "description": "入库数量（箱数或散件个数），正整数。"},
                    "stock_unit_type": {
                        "type": "string",
                        "enum": ["carton", "loose"],
                        "description": "库存单位类型：carton(按箱，默认) 或 loose(按散件 pcs/set 个数)。",
                    },
                    "packing_qty": {"type": "integer", "minimum": 1, "description": "每箱装箱数（按箱入库且多包装或新增包装时填写；散件入库勿填）。"},
                    "remark": {"type": "string", "description": "入库备注。"},
                },
                "required": ["product_code", "quantity"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "propose_stock_out",
            "description": "生成【商品出库】待确认操作卡片（不会直接改库）。必须传入准确的系统编号 product_code；多包装商品需指定 packing_qty。",
            "parameters": {
                "type": "object",
                "properties": {
                    "product_code": {"type": "string", "description": "商品系统编号，如 251110。"},
                    "quantity": {"type": "integer", "minimum": 1, "description": "出库数量（箱数或散件个数），正整数。"},
                    "stock_unit_type": {
                        "type": "string",
                        "enum": ["carton", "loose"],
                        "description": "库存单位类型：carton(按箱) 或 loose(按散件 pcs/set)；单规格可省略。",
                    },
                    "packing_qty": {"type": "integer", "minimum": 1, "description": "每箱装箱数（多包装商品必填，散件勿填）。"},
                    "remark": {"type": "string", "description": "出库备注。"},
                },
                "required": ["product_code", "quantity"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "propose_stock_adjust",
            "description": "生成【盘点调整】待确认操作卡片（不会直接改库），将指定商品的包装库存调整为实盘箱数，必须填写调整原因。",
            "parameters": {
                "type": "object",
                "properties": {
                    "product_code": {"type": "string", "description": "商品系统编号，如 251110。"},
                    "actual_carton_count": {"type": "integer", "description": "盘点后的实际数量（整箱为箱数，散件为 pcs/set 个数，可为 0 或负数）。"},
                    "remark": {"type": "string", "description": "盘点调整原因（必填）。"},
                    "stock_unit_type": {
                        "type": "string",
                        "enum": ["carton", "loose"],
                        "description": "库存单位类型：carton(按箱) 或 loose(按散件)；单规格可省略。",
                    },
                    "packing_qty": {"type": "integer", "minimum": 1, "description": "每箱装箱数（多包装商品必填，散件勿填）。"},
                },
                "required": ["product_code", "actual_carton_count", "remark"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "propose_batch_stock_out",
            "description": "生成【批量出库】待确认操作卡片（不会直接改库），原子扣减多个商品/包装库存。",
            "parameters": {
                "type": "object",
                "properties": {
                    "items": {
                        "type": "array",
                        "minItems": 1,
                        "items": {
                            "type": "object",
                            "properties": {
                                "product_code": {"type": "string", "description": "商品系统编号。"},
                                "stock_unit_type": {
                                    "type": "string",
                                    "enum": ["carton", "loose"],
                                    "description": "可选，指定 carton(按箱) 或 loose(按散件)。",
                                },
                                "packing_qty": {"type": "integer", "minimum": 1, "description": "每箱装箱数（多包装必填，散件勿填）。"},
                                "quantity": {"type": "integer", "minimum": 1},
                            },
                            "required": ["product_code", "quantity"],
                            "additionalProperties": False,
                        },
                    },
                    "remark": {"type": "string", "description": "统一出库备注。"},
                },
                "required": ["items"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "propose_create_product",
            "description": "生成【新建商品】待确认操作卡片（不会直接建档）。商品必须归属二级分类，建档后初始库存为 0 箱并自动生成系统编号。",
            "parameters": {
                "type": "object",
                "properties": {
                    "category_id": {"type": "integer", "minimum": 1, "description": "二级分类 ID。"},
                    "warehouse_id": {"type": "integer", "minimum": 1, "description": "仓库 ID。"},
                    "original_product_code": {"type": ["string", "null"]},
                    "size": {"type": "string"},
                    "unit": {"type": ["string", "null"], "enum": ["pcs", "set", None]},
                    "price": {"type": ["number", "string", "null"], "description": "单价，非负数，最多两位小数。"},
                    "remark": {"type": ["string", "null"]},
                    "stock_unit_type": {
                        "type": "string",
                        "enum": ["carton", "loose"],
                        "description": "默认规格类型：carton(整箱，默认) 或 loose(散件按 pcs/set)。",
                    },
                    "packing_qtys": {
                        "type": "array",
                        "items": {"type": ["integer", "null"], "minimum": 1},
                        "description": "各包装规格每箱装箱数；单包装留空可传 [null] 或省略；stock_unit_type=loose 时请省略。",
                    },
                    "carton_length_cm": {
                        "type": ["number", "string", "null"],
                        "description": "单整箱建档时的外箱长(cm)，需与宽高同填或同空。",
                    },
                    "carton_width_cm": {
                        "type": ["number", "string", "null"],
                        "description": "单整箱建档时的外箱宽(cm)。",
                    },
                    "carton_height_cm": {
                        "type": ["number", "string", "null"],
                        "description": "单整箱建档时的外箱高(cm)。",
                    },
                    "packagings": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "stock_unit_type": {"type": "string", "enum": ["carton", "loose"]},
                                "packing_qty": {"type": ["integer", "null"], "minimum": 1},
                                "carton_length_cm": {"type": ["number", "string", "null"]},
                                "carton_width_cm": {"type": ["number", "string", "null"]},
                                "carton_height_cm": {"type": ["number", "string", "null"]},
                            },
                            "additionalProperties": False,
                        },
                        "description": "完整包装规格对象列表（可同时指定多个规格各自的外箱长宽高 cm）；传入时优先于 packing_qtys。",
                    },
                },
                "required": ["category_id", "warehouse_id"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "propose_update_product",
            "description": "生成【修改商品资料】待确认操作卡片（不会直接修改）。仅传入需要更改的字段，不可直接修改库存箱数。",
            "parameters": {
                "type": "object",
                "properties": {
                    "product_code": {"type": "string", "description": "商品系统编号，如 251110。"},
                    "category_id": {"type": "integer", "minimum": 1, "description": "二级分类 ID。"},
                    "warehouse_id": {"type": "integer", "minimum": 1},
                    "original_product_code": {"type": ["string", "null"]},
                    "size": {"type": "string"},
                    "unit": {"type": ["string", "null"], "enum": ["pcs", "set", None]},
                    "price": {"type": ["number", "string", "null"]},
                    "remark": {"type": ["string", "null"]},
                    "packaging_dimensions": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "packing_qty": {
                                    "type": ["integer", "null"],
                                    "minimum": 1,
                                    "description": "整箱每箱装箱数；仅 1 个整箱规格时可省略。",
                                },
                                "carton_length_cm": {"type": ["number", "string", "null"]},
                                "carton_width_cm": {"type": ["number", "string", "null"]},
                                "carton_height_cm": {"type": ["number", "string", "null"]},
                            },
                            "required": ["carton_length_cm", "carton_width_cm", "carton_height_cm"],
                            "additionalProperties": False,
                        },
                        "description": "修改或清空指定整箱规格的外箱长宽高（单位 cm；全部传 null 表示清空，散件不支持）。",
                    },
                },
                "required": ["product_code"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "propose_batch_update_category",
            "description": "生成【批量修改分类】待确认操作卡片（不会直接修改），将多个商品批量归入指定二级分类。",
            "parameters": {
                "type": "object",
                "properties": {
                    "product_codes": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 100,
                        "items": {"type": "string"},
                        "description": "要修改分类的商品系统编号列表。",
                    },
                    "category_id": {"type": "integer", "minimum": 1, "description": "目标二级分类 ID。"},
                },
                "required": ["product_codes", "category_id"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "propose_set_product_active",
            "description": "生成【启用或停用商品】待确认操作卡片（不会直接修改）。支持单个或批量操作。",
            "parameters": {
                "type": "object",
                "properties": {
                    "product_codes": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 100,
                        "items": {"type": "string"},
                        "description": "要启用或停用的商品系统编号列表。",
                    },
                    "is_active": {"type": "boolean", "description": "true 为启用，false 为停用。"},
                },
                "required": ["product_codes", "is_active"],
                "additionalProperties": False,
            },
        },
    },
]


def _require_product_code(value: Any, field_name: str = "product_code") -> str:
    if not isinstance(value, str) or not value.strip():
        raise DomainError(f"参数 {field_name} 必须是非空商品编号字符串。", status_code=422)
    return value.strip()


def _require_strict_int(value: Any, field_name: str, *, minimum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise DomainError(f"参数 {field_name} 必须是整数。", status_code=422)
    if minimum is not None and value < minimum:
        raise DomainError(f"参数 {field_name} 不能小于 {minimum}。", status_code=422)
    return value


def _optional_strict_int(value: Any, field_name: str, *, minimum: int | None = None) -> int | None:
    if value is None:
        return None
    return _require_strict_int(value, field_name, minimum=minimum)


def _require_bool(value: Any, field_name: str) -> bool:
    if not isinstance(value, bool):
        raise DomainError(f"参数 {field_name} 必须是布尔值。", status_code=422)
    return value


def _parse_iso_date(value: Any, field_name: str) -> date | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise DomainError(f"参数 {field_name} 必须是 YYYY-MM-DD 日期字符串。", status_code=422)
    try:
        return date.fromisoformat(value.strip())
    except ValueError as exc:
        raise DomainError(f"参数 {field_name} 日期格式无效，应为 YYYY-MM-DD。", status_code=422) from exc


def _parse_price(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise DomainError("单价格式无效。", status_code=422)
    try:
        parsed = Decimal(str(value).strip())
    except InvalidOperation as exc:
        raise DomainError("单价格式无效。", status_code=422) from exc
    if not parsed.is_finite():
        raise DomainError("单价格式无效。", status_code=422)
    return parsed


def _format_dim_str(value: Decimal | None) -> str | None:
    if value is None:
        return None
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def _format_carton_size_text(
    length_cm: Decimal | None,
    width_cm: Decimal | None,
    height_cm: Decimal | None,
) -> str | None:
    if length_cm is None or width_cm is None or height_cm is None:
        return None
    return f"{_format_dim_str(length_cm)}×{_format_dim_str(width_cm)}×{_format_dim_str(height_cm)} cm"


def _parse_dimension_cm(value: Any, field_name: str) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise DomainError(f"{field_name} 不能为布尔值。", status_code=422)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
    elif isinstance(value, (int, float, Decimal)):
        text = str(value)
    else:
        raise DomainError(f"{field_name} 格式无效。", status_code=422)
    try:
        parsed = Decimal(text)
    except InvalidOperation as exc:
        raise DomainError(f"{field_name} 格式无效。", status_code=422) from exc
    if not parsed.is_finite() or parsed <= 0:
        raise DomainError(f"{field_name} 必须是大于 0 的数字。", status_code=422)
    return parsed


def _format_validation_error(exc: ValidationError) -> str:
    messages = []
    for err in exc.errors():
        msg = err.get("msg", "参数校验失败")
        loc = ".".join(str(part) for part in err.get("loc", ()))
        messages.append(f"{loc}: {msg}" if loc else msg)
    return "；".join(messages) or "参数校验失败。"


def _format_product_label(product: Product) -> str:
    code = product.product_code or f"#{product.id}"
    if product.original_product_code:
        return f"{code}（原货号 {product.original_product_code}）"
    return code


def _optional_stock_unit_type(value: Any, field_name: str = "stock_unit_type") -> str | None:
    if value is None:
        return None
    if value not in {"carton", "loose"}:
        raise DomainError(f"参数 {field_name} 仅支持 'carton' 或 'loose'。", status_code=422)
    return str(value)


def _format_stock_unit(stock_unit_type: str, unit: str | None) -> str:
    return (unit or "pcs") if stock_unit_type == "loose" else "箱"


def _format_packaging_label(
    packing_qty: int | None,
    unit: str | None,
    stock_unit_type: str = "carton",
) -> str:
    if stock_unit_type == "loose":
        return f"散件（按 {unit or 'pcs'}）"
    if packing_qty is None:
        return "单包装（未填装箱数）"
    unit_suffix = f" {unit}" if unit else ""
    return f"{packing_qty}{unit_suffix}/箱"


def _format_beijing_time(dt: datetime) -> str:
    aware = dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt
    return aware.astimezone(BEIJING).strftime("%Y-%m-%d %H:%M:%S")


def _serialize_category_node(node: CategoryTreeNode) -> dict[str, Any]:
    return {
        "id": node.id,
        "name": node.name,
        "parent_id": node.parent_id,
        "children": [_serialize_category_node(child) for child in node.children],
    }


def _build_lookup_maps(db: Session) -> tuple[dict[int, str], dict[int, str]]:
    warehouse_names = {row.id: row.name for row in db.scalars(select(Warehouse)).all()}
    categories = list(db.scalars(select(Category)).all())
    by_id = {cat.id: cat for cat in categories}
    category_paths: dict[int, str] = {}
    for cat in categories:
        if cat.parent_id is not None and cat.parent_id in by_id:
            category_paths[cat.id] = f"{by_id[cat.parent_id].name} / {cat.name}"
        else:
            category_paths[cat.id] = cat.name
    return warehouse_names, category_paths


def _serialize_product(
    product: Product,
    *,
    warehouse_names: dict[int, str],
    category_paths: dict[int, str],
) -> dict[str, Any]:
    return {
        "product_code": product.product_code,
        "original_product_code": product.original_product_code,
        "is_active": product.is_active,
        "category_id": product.category_id,
        "category_name": (
            category_paths.get(product.category_id)
            if product.category_id is not None
            else None
        ),
        "warehouse_id": product.warehouse_id,
        "warehouse_name": (
            warehouse_names.get(product.warehouse_id)
            if product.warehouse_id is not None
            else None
        ),
        "size": product.size,
        "unit": product.unit,
        "price": str(product.price) if product.price is not None else None,
        "remark": product.remark,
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
            for pkg in product.packagings
        ],
    }


def _make_product_preview(product: Product) -> dict[str, str | None]:
    return {
        "product_code": product.product_code or f"#{product.id}",
        "image_path": product.image_path,
    }


def _serialize_product_card(
    product: Product,
    *,
    warehouse_names: dict[int, str],
    category_paths: dict[int, str],
) -> dict[str, Any]:
    return {
        "id": product.id,
        "product_code": product.product_code,
        "original_product_code": product.original_product_code,
        "is_active": product.is_active,
        "image_path": product.image_path,
        "warehouse_name": (
            warehouse_names.get(product.warehouse_id)
            if product.warehouse_id is not None
            else None
        ),
        "category_name": (
            category_paths.get(product.category_id)
            if product.category_id is not None
            else None
        ),
        "size": product.size,
        "unit": product.unit,
        "price": str(product.price) if product.price is not None else None,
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
            for pkg in product.packagings
        ],
    }


def _load_product_by_code(db: Session, product_code: str) -> Product:
    code = product_code.strip()
    product = db.scalar(
        select(Product)
        .options(
            selectinload(Product.packagings),
            joinedload(Product.warehouse),
            joinedload(Product.category),
        )
        .where(Product.product_code == code)
    )
    if product is None:
        raise DomainError(
            f"商品编号 {code} 不存在，请先调用 search_products 核实准确的系统编号。",
            status_code=404,
        )
    return product


def _load_products_by_codes(db: Session, product_codes: list[str]) -> list[Product]:
    unique_codes = list(dict.fromkeys(code.strip() for code in product_codes))
    products = list(
        db.scalars(
            select(Product)
            .options(
                selectinload(Product.packagings),
                joinedload(Product.warehouse),
                joinedload(Product.category),
            )
            .where(Product.product_code.in_(unique_codes))
            .order_by(*product_service.product_codes.product_code_ordering())
        ).all()
    )
    found_codes = {product.product_code for product in products if product.product_code}
    missing = [code for code in unique_codes if code not in found_codes]
    if missing:
        raise DomainError(
            f"以下商品编号不存在：{', '.join(missing)}",
            status_code=404,
        )
    return products


def _describe_packagings(product: Product) -> str:
    if not product.packagings:
        return "暂无包装规格"
    parts = []
    for pkg in product.packagings:
        dim_text = _format_carton_size_text(
            pkg.carton_length_cm, pkg.carton_width_cm, pkg.carton_height_cm
        )
        dim_suffix = f"，外箱 {dim_text}" if dim_text else ""
        parts.append(
            f"{_format_packaging_label(pkg.packing_qty, product.unit, pkg.stock_unit_type)}"
            f"（当前 {pkg.carton_count} {_format_stock_unit(pkg.stock_unit_type, product.unit)}{dim_suffix}）"
        )
    return "、".join(parts)


def _resolve_existing_packaging(
    product: Product,
    *,
    packing_qty: int | None,
    stock_unit_type: str | None = None,
) -> ProductPackaging:
    if stock_unit_type == "loose":
        if packing_qty is not None:
            raise DomainError("散件库存操作不能指定每箱装箱数 packing_qty。", status_code=422)
        match = next((row for row in product.packagings if row.stock_unit_type == "loose"), None)
        if match is None:
            raise DomainError(
                f"商品 {_format_product_label(product)} 尚未建立散件库存。可选规格：{_describe_packagings(product)}",
                status_code=422,
            )
        return match
    if packing_qty is not None:
        match = next(
            (
                row
                for row in product.packagings
                if row.stock_unit_type == "carton" and row.packing_qty == packing_qty
            ),
            None,
        )
        if match is None:
            raise DomainError(
                f"商品 {_format_product_label(product)} 不存在装箱数为 {packing_qty} 的包装规格。"
                f"可选包装：{_describe_packagings(product)}",
                status_code=422,
            )
        return match
    if stock_unit_type == "carton":
        carton_rows = [row for row in product.packagings if row.stock_unit_type == "carton"]
        if len(carton_rows) == 1:
            return carton_rows[0]
        if not carton_rows:
            raise DomainError(f"商品 {_format_product_label(product)} 暂无整箱包装规格。", status_code=409)
        raise DomainError(
            f"商品 {_format_product_label(product)} 有多个整箱包装规格，请先确认要操作哪一个（传 packing_qty）："
            f"{_describe_packagings(product)}",
            status_code=422,
        )
    if len(product.packagings) == 1:
        return product.packagings[0]
    if not product.packagings:
        raise DomainError(f"商品 {_format_product_label(product)} 暂无任何包装规格。", status_code=409)
    raise DomainError(
        f"商品 {_format_product_label(product)} 有多个库存规格，请先确认要操作哪一个（传 stock_unit_type 或 packing_qty）："
        f"{_describe_packagings(product)}",
        status_code=422,
    )


def _category_display_name(db: Session, category_id: int) -> str:
    category = db.get(Category, category_id)
    if category is None:
        raise DomainError("所选分类不存在。", status_code=422)
    if category.parent_id is None:
        raise DomainError("商品必须关联到二级分类，不能直接选择一级分类。", status_code=422)
    parent = db.get(Category, category.parent_id)
    return f"{parent.name} / {category.name}" if parent is not None else category.name


def _warehouse_display_name(db: Session, warehouse_id: int) -> str:
    warehouse = db.get(Warehouse, warehouse_id)
    if warehouse is None:
        raise DomainError("所选仓库不存在。", status_code=422)
    return warehouse.name


def _record_product_card(
    product_cards: dict[str, dict[str, Any]] | None,
    product: Product,
    *,
    warehouse_names: dict[int, str],
    category_paths: dict[int, str],
) -> None:
    if product_cards is None:
        return
    key = product.product_code or f"#{product.id}"
    product_cards[key] = _serialize_product_card(
        product,
        warehouse_names=warehouse_names,
        category_paths=category_paths,
    )


def execute_read_tool(
    db: Session,
    name: str,
    args: dict[str, Any],
    *,
    product_cards: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Execute one whitelisted read-only tool against existing service functions."""
    if name == "get_dashboard_summary":
        summary = dashboard_service.get_dashboard_summary(db)
        return summary.model_dump(mode="json")

    if name == "list_warehouses_and_categories":
        warehouses = warehouse_service.list_warehouse_summaries(db)
        categories = category_service.list_categories(db)
        return {
            "warehouses": [item.model_dump(mode="json") for item in warehouses],
            "categories": [_serialize_category_node(node) for node in categories],
        }

    if name == "search_products":
        page = _optional_strict_int(args.get("page"), "page", minimum=1) or 1
        page_size = min(_optional_strict_int(args.get("page_size"), "page_size", minimum=1) or 20, 50)
        status = args.get("status", "active")
        if status not in {"active", "inactive", "all"}:
            raise DomainError("status 参数无效。", status_code=422)
        stock_status = args.get("stock_status", "all")
        if stock_status not in {"all", "in_stock", "zero"}:
            raise DomainError("stock_status 参数无效。", status_code=422)

        result = product_service.list_products(
            db,
            page=page,
            page_size=page_size,
            search=args.get("search"),
            category_id=_optional_strict_int(args.get("category_id"), "category_id", minimum=1),
            warehouse_id=_optional_strict_int(args.get("warehouse_id"), "warehouse_id", minimum=1),
            product_status=status,
            stock_status=stock_status,
            stock_min=_optional_strict_int(args.get("stock_min"), "stock_min"),
            stock_max=_optional_strict_int(args.get("stock_max"), "stock_max"),
        )
        warehouse_names, category_paths = _build_lookup_maps(db)
        for item in result.items:
            _record_product_card(
                product_cards,
                item,
                warehouse_names=warehouse_names,
                category_paths=category_paths,
            )
        return {
            "total": result.total,
            "page": result.page,
            "page_size": result.page_size,
            "items": [
                _serialize_product(
                    item,
                    warehouse_names=warehouse_names,
                    category_paths=category_paths,
                )
                for item in result.items
            ],
        }

    if name == "get_product_detail":
        product_code = _require_product_code(args.get("product_code"))
        product = _load_product_by_code(db, product_code)
        warehouse_names, category_paths = _build_lookup_maps(db)
        _record_product_card(
            product_cards,
            product,
            warehouse_names=warehouse_names,
            category_paths=category_paths,
        )
        return _serialize_product(
            product,
            warehouse_names=warehouse_names,
            category_paths=category_paths,
        )

    if name == "list_inventory_movements":
        page = _optional_strict_int(args.get("page"), "page", minimum=1) or 1
        page_size = min(_optional_strict_int(args.get("page_size"), "page_size", minimum=1) or 20, 50)
        movement_type = args.get("movement_type")
        if movement_type is not None and movement_type not in {"IN", "OUT", "ADJUST"}:
            raise DomainError("movement_type 参数无效。", status_code=422)

        resolved_product_id: int | None = None
        if args.get("product_code") is not None:
            resolved_product_id = _load_product_by_code(
                db, _require_product_code(args.get("product_code"))
            ).id

        result = inventory_service.list_inventory_movements(
            db,
            page=page,
            page_size=page_size,
            product_id=resolved_product_id,
            movement_type=movement_type,
            search=args.get("search"),
            warehouse_id=_optional_strict_int(args.get("warehouse_id"), "warehouse_id", minimum=1),
            start_date=_parse_iso_date(args.get("start_date"), "start_date"),
            end_date=_parse_iso_date(args.get("end_date"), "end_date"),
        )
        if product_cards is not None and result.items:
            mv_product_ids = list(dict.fromkeys(item.product_id for item in result.items))[:10]
            mv_products = list(
                db.scalars(
                    select(Product)
                    .options(selectinload(Product.packagings))
                    .where(Product.id.in_(mv_product_ids))
                ).all()
            )
            by_id = {prod.id: prod for prod in mv_products}
            warehouse_names, category_paths = _build_lookup_maps(db)
            for pid in mv_product_ids:
                prod = by_id.get(pid)
                if prod is not None:
                    _record_product_card(
                        product_cards,
                        prod,
                        warehouse_names=warehouse_names,
                        category_paths=category_paths,
                    )
        return {
            "total": result.total,
            "page": result.page,
            "page_size": result.page_size,
            "items": [
                {
                    "id": item.id,
                    "product_code": item.product_code,
                    "original_product_code": item.original_product_code,
                    "warehouse_id": item.warehouse_id,
                    "warehouse_name": item.warehouse_name,
                    "movement_type": item.movement_type,
                    "quantity": item.quantity,
                    "before_carton_count": item.before_carton_count,
                    "after_carton_count": item.after_carton_count,
                    "packing_qty_snapshot": item.packing_qty_snapshot,
                    "stock_unit_type_snapshot": item.stock_unit_type_snapshot,
                    "unit_snapshot": item.unit_snapshot,
                    "remark": item.remark,
                    "created_at_beijing": _format_beijing_time(item.created_at),
                }
                for item in result.items
            ],
        }

    raise DomainError(f"未知的只读工具：{name}", status_code=400)


def build_action_proposal(db: Session, name: str, args: dict[str, Any]) -> ActionProposal:
    """Validate a write-tool request in read-only mode and build a signed confirmation preview."""
    if name == "propose_stock_in":
        return _propose_stock_in(db, args)
    if name == "propose_stock_out":
        return _propose_stock_out(db, args)
    if name == "propose_stock_adjust":
        return _propose_stock_adjust(db, args)
    if name == "propose_batch_stock_out":
        return _propose_batch_stock_out(db, args)
    if name == "propose_create_product":
        return _propose_create_product(db, args)
    if name == "propose_update_product":
        return _propose_update_product(db, args)
    if name == "propose_batch_update_category":
        return _propose_batch_update_category(db, args)
    if name == "propose_set_product_active":
        return _propose_set_product_active(db, args)
    raise DomainError(f"未知的写操作工具：{name}", status_code=400)


def _propose_stock_in(db: Session, args: dict[str, Any]) -> ActionProposal:
    product_code = _require_product_code(args.get("product_code"))
    quantity = _require_strict_int(args.get("quantity"), "quantity", minimum=1)
    stock_unit_type = _optional_stock_unit_type(args.get("stock_unit_type"))
    packing_qty = _optional_strict_int(args.get("packing_qty"), "packing_qty", minimum=1)
    remark = args.get("remark")

    try:
        validated = StockMovementCreate(
            stock_unit_type=stock_unit_type,
            packing_qty=packing_qty,
            quantity=quantity,
            remark=remark,
        )
    except ValidationError as exc:
        raise DomainError(_format_validation_error(exc), status_code=422) from exc

    product = _load_product_by_code(db, product_code)
    if not product.is_active:
        raise DomainError("已停用商品不能进行入库或出库。", status_code=409)

    is_new_packaging = False
    target_unit_type = "carton"
    if validated.stock_unit_type == "loose":
        target_unit_type = "loose"
        existing_loose = next(
            (row for row in product.packagings if row.stock_unit_type == "loose"),
            None,
        )
        if existing_loose is not None:
            payload_data = {
                "product_id": product.id,
                "product_packaging_id": existing_loose.id,
                "stock_unit_type": "loose",
                "packing_qty": None,
                "quantity": validated.quantity,
                "remark": validated.remark,
            }
            before = existing_loose.carton_count
            pkg_label = _format_packaging_label(None, product.unit, "loose")
        else:
            is_new_packaging = True
            payload_data = {
                "product_id": product.id,
                "product_packaging_id": None,
                "stock_unit_type": "loose",
                "packing_qty": None,
                "quantity": validated.quantity,
                "remark": validated.remark,
            }
            before = 0
            pkg_label = f"{_format_packaging_label(None, product.unit, 'loose')}（将新增散件规格）"
    elif validated.packing_qty is not None:
        existing = next(
            (
                row
                for row in product.packagings
                if row.stock_unit_type == "carton" and row.packing_qty == validated.packing_qty
            ),
            None,
        )
        if existing is not None:
            payload_data = {
                "product_id": product.id,
                "product_packaging_id": existing.id,
                "stock_unit_type": "carton",
                "packing_qty": None,
                "quantity": validated.quantity,
                "remark": validated.remark,
            }
            before = existing.carton_count
            pkg_label = _format_packaging_label(existing.packing_qty, product.unit, "carton")
        else:
            is_new_packaging = True
            payload_data = {
                "product_id": product.id,
                "product_packaging_id": None,
                "stock_unit_type": "carton",
                "packing_qty": validated.packing_qty,
                "quantity": validated.quantity,
                "remark": validated.remark,
            }
            before = 0
            pkg_label = f"{_format_packaging_label(validated.packing_qty, product.unit, 'carton')}（将新增该包装规格）"
    else:
        packaging = _resolve_existing_packaging(
            product,
            packing_qty=None,
            stock_unit_type=validated.stock_unit_type,
        )
        target_unit_type = packaging.stock_unit_type
        payload_data = {
            "product_id": product.id,
            "product_packaging_id": packaging.id,
            "stock_unit_type": packaging.stock_unit_type,
            "packing_qty": None,
            "quantity": validated.quantity,
            "remark": validated.remark,
        }
        before = packaging.carton_count
        pkg_label = _format_packaging_label(packaging.packing_qty, product.unit, packaging.stock_unit_type)

    after = before + validated.quantity
    unit_label = _format_stock_unit(target_unit_type, product.unit)
    lines = [
        f"商品：{_format_product_label(product)}",
        f"仓库：{product.warehouse_name or '未指定'}",
        f"包装规格：{pkg_label}",
        f"库存变动：{before} {unit_label} → {after} {unit_label}（入库 +{validated.quantity} {unit_label}）",
    ]
    if validated.remark:
        lines.append(f"备注：{validated.remark}")
    warnings = ["确认后将自动为该商品新增一条库存规格。"] if is_new_packaging else []

    return ActionProposal(
        action_type="stock_in",
        title="商品入库",
        tone="primary",
        summary_lines=lines,
        warnings=warnings,
        payload=payload_data,
        snapshots=[],
        image_path=product.image_path,
        product_previews=[_make_product_preview(product)],
    )


def _propose_stock_out(db: Session, args: dict[str, Any]) -> ActionProposal:
    product_code = _require_product_code(args.get("product_code"))
    quantity = _require_strict_int(args.get("quantity"), "quantity", minimum=1)
    stock_unit_type = _optional_stock_unit_type(args.get("stock_unit_type"))
    packing_qty = _optional_strict_int(args.get("packing_qty"), "packing_qty", minimum=1)
    remark = args.get("remark")

    try:
        validated = StockMovementCreate(
            stock_unit_type=stock_unit_type,
            packing_qty=packing_qty,
            quantity=quantity,
            remark=remark,
        )
    except ValidationError as exc:
        raise DomainError(_format_validation_error(exc), status_code=422) from exc

    product = _load_product_by_code(db, product_code)
    if not product.is_active:
        raise DomainError("已停用商品不能进行入库或出库。", status_code=409)

    packaging = _resolve_existing_packaging(
        product,
        packing_qty=validated.packing_qty,
        stock_unit_type=validated.stock_unit_type,
    )
    unit_label = _format_stock_unit(packaging.stock_unit_type, product.unit)
    before = packaging.carton_count
    after = before - validated.quantity
    lines = [
        f"商品：{_format_product_label(product)}",
        f"仓库：{product.warehouse_name or '未指定'}",
        f"包装规格：{_format_packaging_label(packaging.packing_qty, product.unit, packaging.stock_unit_type)}",
        f"库存变动：{before} {unit_label} → {after} {unit_label}（出库 -{validated.quantity} {unit_label}）",
    ]
    if validated.remark:
        lines.append(f"备注：{validated.remark}")

    warnings = []
    if after < 0:
        warnings.append(f"出库后库存将变为负值（{after} {unit_label}），请确认实物库存无误后再执行。")

    return ActionProposal(
        action_type="stock_out",
        title="商品出库",
        tone="warning",
        summary_lines=lines,
        warnings=warnings,
        payload={
            "product_id": product.id,
            "product_packaging_id": packaging.id,
            "quantity": validated.quantity,
            "remark": validated.remark,
        },
        snapshots=[
            {
                "product_id": product.id,
                "product_packaging_id": packaging.id,
                "expected_carton_count": before,
            }
        ],
        image_path=product.image_path,
        product_previews=[_make_product_preview(product)],
    )


def _propose_stock_adjust(db: Session, args: dict[str, Any]) -> ActionProposal:
    product_code = _require_product_code(args.get("product_code"))
    actual_carton_count = _require_strict_int(args.get("actual_carton_count"), "actual_carton_count")
    stock_unit_type = _optional_stock_unit_type(args.get("stock_unit_type"))
    packing_qty = _optional_strict_int(args.get("packing_qty"), "packing_qty", minimum=1)
    remark_raw = args.get("remark")
    if not isinstance(remark_raw, str) or not remark_raw.strip():
        raise DomainError("盘点调整必须填写调整原因。", status_code=422)

    product = _load_product_by_code(db, product_code)
    packaging = _resolve_existing_packaging(
        product,
        packing_qty=packing_qty,
        stock_unit_type=stock_unit_type,
    )

    try:
        validated = StockAdjustmentCreate(
            product_packaging_id=packaging.id,
            actual_carton_count=actual_carton_count,
            remark=remark_raw,
        )
    except ValidationError as exc:
        raise DomainError(_format_validation_error(exc), status_code=422) from exc

    before = packaging.carton_count
    after = validated.actual_carton_count
    if before == after:
        raise DomainError("实际库存与当前库存一致，无需调整。", status_code=409)

    unit_label = _format_stock_unit(packaging.stock_unit_type, product.unit)
    diff = after - before
    diff_text = f"+{diff}" if diff > 0 else str(diff)
    lines = [
        f"商品：{_format_product_label(product)}",
        f"仓库：{product.warehouse_name or '未指定'}",
        f"包装规格：{_format_packaging_label(packaging.packing_qty, product.unit, packaging.stock_unit_type)}",
        f"盘点变动：{before} {unit_label} → {after} {unit_label}（差异 {diff_text} {unit_label}）",
        f"调整原因：{validated.remark}",
    ]
    warnings = []
    if after < 0:
        warnings.append(f"调整后库存为负值（{after} {unit_label}），请确认是否录错。")

    return ActionProposal(
        action_type="stock_adjust",
        title="盘点调整",
        tone="warning",
        summary_lines=lines,
        warnings=warnings,
        payload={
            "product_id": product.id,
            "product_packaging_id": packaging.id,
            "actual_carton_count": after,
            "remark": validated.remark,
        },
        snapshots=[
            {
                "product_id": product.id,
                "product_packaging_id": packaging.id,
                "expected_carton_count": before,
            }
        ],
        image_path=product.image_path,
        product_previews=[_make_product_preview(product)],
    )


def _propose_batch_stock_out(db: Session, args: dict[str, Any]) -> ActionProposal:
    raw_items = args.get("items")
    if not isinstance(raw_items, list) or not raw_items:
        raise DomainError("批量出库明细不能为空。", status_code=422)
    if len(raw_items) > 1000:
        raise DomainError("单次批量出库最多支持 1000 行明细。", status_code=422)

    remark = args.get("remark")
    if remark is not None and not isinstance(remark, str):
        raise DomainError("备注必须是文本。", status_code=422)

    resolved_items: list[dict[str, int]] = []
    seen_pairs: set[tuple[int, int]] = set()
    product_cache: dict[str, Product] = {}
    lines: list[str] = []
    warnings: list[str] = []
    snapshots: list[dict[str, int]] = []
    total_cartons = 0
    total_loose_qty = 0

    for idx, entry in enumerate(raw_items, start=1):
        if not isinstance(entry, dict):
            raise DomainError(f"第 {idx} 行明细格式无效。", status_code=422)
        product_code = _require_product_code(entry.get("product_code"), f"items[{idx}].product_code")
        quantity = _require_strict_int(entry.get("quantity"), f"items[{idx}].quantity", minimum=1)
        stock_unit_type = _optional_stock_unit_type(
            entry.get("stock_unit_type"),
            f"items[{idx}].stock_unit_type",
        )
        packing_qty = _optional_strict_int(
            entry.get("packing_qty"),
            f"items[{idx}].packing_qty",
            minimum=1,
        )

        product = product_cache.get(product_code)
        if product is None:
            product = _load_product_by_code(db, product_code)
            if not product.is_active:
                raise DomainError(f"商品 {_format_product_label(product)} 已停用，不能出库。", status_code=409)
            product_cache[product_code] = product

        packaging = _resolve_existing_packaging(
            product,
            packing_qty=packing_qty,
            stock_unit_type=stock_unit_type,
        )
        pair = (product.id, packaging.id)
        if pair in seen_pairs:
            raise DomainError(f"商品 {_format_product_label(product)} 的同一包装规格重复出现。", status_code=422)
        seen_pairs.add(pair)

        before = packaging.carton_count
        after = before - quantity
        if packaging.stock_unit_type == "loose":
            total_loose_qty += quantity
        else:
            total_cartons += quantity
        unit_label = _format_stock_unit(packaging.stock_unit_type, product.unit)
        resolved_items.append(
            {
                "product_id": product.id,
                "product_packaging_id": packaging.id,
                "quantity": quantity,
            }
        )
        snapshots.append(
            {
                "product_id": product.id,
                "product_packaging_id": packaging.id,
                "expected_carton_count": before,
            }
        )
        lines.append(
            f"{idx}. {_format_product_label(product)} · "
            f"{_format_packaging_label(packaging.packing_qty, product.unit, packaging.stock_unit_type)}："
            f"{before} → {after} {unit_label}（-{quantity} {unit_label}）"
        )
        if after < 0:
            warnings.append(f"{_format_product_label(product)} 出库后将变为 {after} {unit_label}。")

    try:
        validated = BatchStockOutCommitRequest(
            items=[BatchStockOutItem(**item) for item in resolved_items],
            remark=remark,
        )
    except ValidationError as exc:
        raise DomainError(_format_validation_error(exc), status_code=422) from exc

    total_parts: list[str] = []
    if total_cartons > 0:
        total_parts.append(f"{total_cartons} 箱")
    if total_loose_qty > 0:
        total_parts.append(f"{total_loose_qty} 散件")
    summary_lines = [
        f"共 {len(validated.items)} 项出库明细，合计出库 {' + '.join(total_parts)}：",
        *lines,
    ]
    if validated.remark:
        summary_lines.append(f"统一备注：{validated.remark}")

    unique_products = list(product_cache.values())
    return ActionProposal(
        action_type="batch_stock_out",
        title="批量出库",
        tone="warning",
        summary_lines=summary_lines,
        warnings=warnings,
        payload={
            "items": [item.model_dump() for item in validated.items],
            "remark": validated.remark,
        },
        snapshots=snapshots,
        image_path=unique_products[0].image_path if len(unique_products) == 1 else None,
        product_previews=[_make_product_preview(prod) for prod in unique_products],
    )


def _propose_create_product(db: Session, args: dict[str, Any]) -> ActionProposal:
    category_id = _require_strict_int(args.get("category_id"), "category_id", minimum=1)
    warehouse_id = _require_strict_int(args.get("warehouse_id"), "warehouse_id", minimum=1)
    stock_unit_type = _optional_stock_unit_type(args.get("stock_unit_type")) or "carton"

    raw_packagings = args.get("packagings")
    packaging_inputs: list[ProductPackagingCreate] = []
    if raw_packagings is not None:
        if not isinstance(raw_packagings, list) or not raw_packagings:
            raise DomainError("packagings 必须是非空数组。", status_code=422)
        for idx, entry in enumerate(raw_packagings, start=1):
            if not isinstance(entry, dict):
                raise DomainError(f"第 {idx} 个包装规格必须是对象。", status_code=422)
            unit_type = _optional_stock_unit_type(entry.get("stock_unit_type")) or "carton"
            qty = _optional_strict_int(entry.get("packing_qty"), f"packagings[{idx}].packing_qty", minimum=1)
            l_cm = _parse_dimension_cm(entry.get("carton_length_cm"), f"packagings[{idx}].carton_length_cm")
            w_cm = _parse_dimension_cm(entry.get("carton_width_cm"), f"packagings[{idx}].carton_width_cm")
            h_cm = _parse_dimension_cm(entry.get("carton_height_cm"), f"packagings[{idx}].carton_height_cm")
            try:
                packaging_inputs.append(
                    ProductPackagingCreate(
                        stock_unit_type=unit_type,  # type: ignore[arg-type]
                        packing_qty=qty,
                        carton_count=0,
                        carton_length_cm=l_cm,
                        carton_width_cm=w_cm,
                        carton_height_cm=h_cm,
                    )
                )
            except ValidationError as exc:
                raise DomainError(_format_validation_error(exc), status_code=422) from exc
    else:
        raw_packing_qtys = args.get("packing_qtys")
        if stock_unit_type == "loose":
            if raw_packing_qtys not in (None, [], [None]):
                raise DomainError("散件商品建档不能填写装箱数 packing_qtys。", status_code=422)
            packing_qtys: list[int | None] = [None]
        elif raw_packing_qtys is None or raw_packing_qtys == []:
            packing_qtys = [None]
        else:
            if not isinstance(raw_packing_qtys, list):
                raise DomainError("packing_qtys 必须是数组。", status_code=422)
            packing_qtys = [
                _optional_strict_int(item, "packing_qtys[]", minimum=1)
                for item in raw_packing_qtys
            ]

        top_dims = (
            _parse_dimension_cm(args.get("carton_length_cm"), "carton_length_cm"),
            _parse_dimension_cm(args.get("carton_width_cm"), "carton_width_cm"),
            _parse_dimension_cm(args.get("carton_height_cm"), "carton_height_cm"),
        )
        if any(v is not None for v in top_dims) and len(packing_qtys) > 1:
            raise DomainError("多包装建档同时设置外箱尺寸时，请使用 packagings 对象数组。", status_code=422)

        for qty in packing_qtys:
            try:
                packaging_inputs.append(
                    ProductPackagingCreate(
                        stock_unit_type=stock_unit_type,  # type: ignore[arg-type]
                        packing_qty=qty,
                        carton_count=0,
                        carton_length_cm=top_dims[0],
                        carton_width_cm=top_dims[1],
                        carton_height_cm=top_dims[2],
                    )
                )
            except ValidationError as exc:
                raise DomainError(_format_validation_error(exc), status_code=422) from exc

    price_val = _parse_price(args.get("price"))
    try:
        validated = ProductCreate(
            category_id=category_id,
            warehouse_id=warehouse_id,
            original_product_code=args.get("original_product_code"),
            size=args.get("size") or "",
            unit=args.get("unit"),
            price=price_val,
            remark=args.get("remark"),
            packagings=packaging_inputs,
        )
    except ValidationError as exc:
        raise DomainError(_format_validation_error(exc), status_code=422) from exc

    category_label = _category_display_name(db, validated.category_id)
    warehouse_label = _warehouse_display_name(db, validated.warehouse_id)

    pkg_parts: list[str] = []
    for pkg in validated.packagings:
        base_label = _format_packaging_label(pkg.packing_qty, validated.unit, pkg.stock_unit_type)
        dim_text = _format_carton_size_text(
            pkg.carton_length_cm, pkg.carton_width_cm, pkg.carton_height_cm
        )
        pkg_parts.append(f"{base_label}（外箱 {dim_text}）" if dim_text else base_label)
    pkg_text = "、".join(pkg_parts)
    has_only_loose = all(pkg.stock_unit_type == "loose" for pkg in validated.packagings)
    init_unit = _format_stock_unit("loose" if has_only_loose else "carton", validated.unit)
    lines = [
        f"仓库：{warehouse_label}",
        f"分类：{category_label}",
        f"库存规格：{pkg_text}（初始库存均为 0 {init_unit}）",
    ]
    if validated.original_product_code:
        lines.append(f"原货号：{validated.original_product_code}")
    if validated.size:
        lines.append(f"尺寸：{validated.size}")
    if validated.unit:
        lines.append(f"单位：{validated.unit}")
    if validated.price is not None:
        lines.append(f"单价：{validated.price}")
    if validated.remark:
        lines.append(f"备注：{validated.remark}")
    lines.append("系统编号：确认建档后自动按当月顺序分配")

    return ActionProposal(
        action_type="create_product",
        title="新建商品",
        tone="primary",
        summary_lines=lines,
        warnings=[],
        payload={
            "category_id": validated.category_id,
            "warehouse_id": validated.warehouse_id,
            "original_product_code": validated.original_product_code,
            "size": validated.size,
            "unit": validated.unit,
            "price": str(validated.price) if validated.price is not None else None,
            "remark": validated.remark,
            "stock_unit_type": validated.packagings[0].stock_unit_type,
            "packing_qtys": [pkg.packing_qty for pkg in validated.packagings],
            "packagings": [
                {
                    "stock_unit_type": pkg.stock_unit_type,
                    "packing_qty": pkg.packing_qty,
                    "carton_length_cm": _format_dim_str(pkg.carton_length_cm),
                    "carton_width_cm": _format_dim_str(pkg.carton_width_cm),
                    "carton_height_cm": _format_dim_str(pkg.carton_height_cm),
                }
                for pkg in validated.packagings
            ],
        },
        snapshots=[],
    )


def _propose_update_product(db: Session, args: dict[str, Any]) -> ActionProposal:
    product_code = _require_product_code(args.get("product_code"))
    product = _load_product_by_code(db, product_code)

    editable_keys = (
        "category_id",
        "warehouse_id",
        "original_product_code",
        "size",
        "unit",
        "price",
        "remark",
    )
    raw_updates: dict[str, Any] = {}
    for key in editable_keys:
        if key not in args:
            continue
        val = args[key]
        if key in {"category_id", "warehouse_id"}:
            raw_updates[key] = _require_strict_int(val, key, minimum=1)
        elif key == "price":
            raw_updates[key] = _parse_price(val)
        else:
            raw_updates[key] = val

    raw_pkg_dims = args.get("packaging_dimensions")
    if not raw_updates and raw_pkg_dims is None:
        raise DomainError("请至少指定一个要修改的字段。", status_code=422)

    try:
        validated = ProductUpdate(**raw_updates) if raw_updates else None
    except ValidationError as exc:
        raise DomainError(_format_validation_error(exc), status_code=422) from exc

    diff_lines: list[str] = []
    effective_payload: dict[str, Any] = {}

    if validated is not None:
        if "category_id" in raw_updates and validated.category_id is not None:
            new_cat_label = _category_display_name(db, validated.category_id)
            if validated.category_id != product.category_id:
                old_cat_label = product.category_name or "未分类"
                diff_lines.append(f"分类：{old_cat_label} → {new_cat_label}")
                effective_payload["category_id"] = validated.category_id

        if "warehouse_id" in raw_updates and validated.warehouse_id is not None:
            new_wh_label = _warehouse_display_name(db, validated.warehouse_id)
            if validated.warehouse_id != product.warehouse_id:
                old_wh_label = product.warehouse_name or "未指定"
                diff_lines.append(f"仓库：{old_wh_label} → {new_wh_label}")
                effective_payload["warehouse_id"] = validated.warehouse_id

        simple_labels = {
            "original_product_code": "原货号",
            "size": "尺寸",
            "unit": "单位",
            "price": "单价",
            "remark": "备注",
        }
        for key, label in simple_labels.items():
            if key not in raw_updates:
                continue
            new_val = getattr(validated, key)
            old_val = getattr(product, key)
            if new_val != old_val:
                old_str = str(old_val) if old_val not in (None, "") else "（空）"
                new_str = str(new_val) if new_val not in (None, "") else "（空）"
                diff_lines.append(f"{label}：{old_str} → {new_str}")
                effective_payload[key] = str(new_val) if isinstance(new_val, Decimal) else new_val

    if raw_pkg_dims is not None:
        if not isinstance(raw_pkg_dims, list) or not raw_pkg_dims:
            raise DomainError("packaging_dimensions 必须是非空数组。", status_code=422)
        carton_rows = [row for row in product.packagings if row.stock_unit_type == "carton"]
        if not carton_rows:
            raise DomainError("该商品没有整箱包装规格，无法设置外箱尺寸。", status_code=422)

        dims_by_id: dict[int, tuple[Decimal | None, Decimal | None, Decimal | None]] = {
            row.id: (row.carton_length_cm, row.carton_width_cm, row.carton_height_cm)
            for row in product.packagings
        }
        updated_ids: set[int] = set()
        dims_changed = False
        for idx, entry in enumerate(raw_pkg_dims, start=1):
            if not isinstance(entry, dict):
                raise DomainError(f"packaging_dimensions[{idx}] 必须是对象。", status_code=422)
            if "packing_qty" in entry:
                target_qty = _optional_strict_int(
                    entry.get("packing_qty"), f"packaging_dimensions[{idx}].packing_qty", minimum=1
                )
                target_row = next((row for row in carton_rows if row.packing_qty == target_qty), None)
                if target_row is None:
                    raise DomainError(
                        f"商品 {_format_product_label(product)} 不存在装箱数为 {target_qty} 的整箱规格。可选规格：{_describe_packagings(product)}",
                        status_code=422,
                    )
            else:
                if len(carton_rows) > 1:
                    raise DomainError(
                        f"商品 {_format_product_label(product)} 有多个整箱规格，请指定 packing_qty。可选规格：{_describe_packagings(product)}",
                        status_code=422,
                    )
                target_row = carton_rows[0]

            if target_row.id in updated_ids:
                raise DomainError("packaging_dimensions 中包含重复的包装规格。", status_code=422)
            updated_ids.add(target_row.id)

            l_cm = _parse_dimension_cm(
                entry.get("carton_length_cm"), f"packaging_dimensions[{idx}].carton_length_cm"
            )
            w_cm = _parse_dimension_cm(
                entry.get("carton_width_cm"), f"packaging_dimensions[{idx}].carton_width_cm"
            )
            h_cm = _parse_dimension_cm(
                entry.get("carton_height_cm"), f"packaging_dimensions[{idx}].carton_height_cm"
            )
            next_dims = (l_cm, w_cm, h_cm)
            if any(v is not None for v in next_dims) and any(v is None for v in next_dims):
                raise DomainError("外箱长、宽、高需同时填写或同时留空。", status_code=422)

            old_dims = dims_by_id[target_row.id]
            if next_dims != old_dims:
                pkg_label = _format_packaging_label(
                    target_row.packing_qty, product.unit, target_row.stock_unit_type
                )
                old_str = _format_carton_size_text(*old_dims) or "（空）"
                new_str = _format_carton_size_text(*next_dims) or "（空）"
                diff_lines.append(f"外箱尺寸（{pkg_label}）：{old_str} → {new_str}")
                dims_by_id[target_row.id] = next_dims
                dims_changed = True

        if dims_changed:
            packaging_payload = [
                ProductPackagingUpdate(
                    id=row.id,
                    stock_unit_type=row.stock_unit_type,  # type: ignore[arg-type]
                    packing_qty=row.packing_qty,
                    carton_length_cm=dims_by_id[row.id][0],
                    carton_width_cm=dims_by_id[row.id][1],
                    carton_height_cm=dims_by_id[row.id][2],
                )
                for row in product.packagings
            ]
            try:
                ProductUpdate(packagings=packaging_payload)
            except ValidationError as exc:
                raise DomainError(_format_validation_error(exc), status_code=422) from exc
            effective_payload["packagings"] = [
                {
                    "id": row.id,
                    "stock_unit_type": row.stock_unit_type,
                    "packing_qty": row.packing_qty,
                    "carton_length_cm": _format_dim_str(dims_by_id[row.id][0]),
                    "carton_width_cm": _format_dim_str(dims_by_id[row.id][1]),
                    "carton_height_cm": _format_dim_str(dims_by_id[row.id][2]),
                }
                for row in product.packagings
            ]

    if not effective_payload:
        raise DomainError("修改后的字段值与当前商品资料一致，无需更新。", status_code=409)

    return ActionProposal(
        action_type="update_product",
        title="修改商品资料",
        tone="primary",
        summary_lines=[f"商品：{_format_product_label(product)}", *diff_lines],
        warnings=[],
        payload={"product_id": product.id, "updates": effective_payload},
        snapshots=[],
        image_path=product.image_path,
        product_previews=[_make_product_preview(product)],
    )


def _propose_batch_update_category(db: Session, args: dict[str, Any]) -> ActionProposal:
    raw_codes = args.get("product_codes")
    if not isinstance(raw_codes, list) or not raw_codes:
        raise DomainError("product_codes 不能为空。", status_code=422)
    product_codes = list(
        dict.fromkeys(_require_product_code(code, "product_codes[]") for code in raw_codes)
    )
    category_id = _require_strict_int(args.get("category_id"), "category_id", minimum=1)

    products = _load_products_by_codes(db, product_codes)
    product_ids = [item.id for item in products]

    try:
        validated = ProductBatchCategoryRequest(product_ids=product_ids, category_id=category_id)
    except ValidationError as exc:
        raise DomainError(_format_validation_error(exc), status_code=422) from exc

    category_label = _category_display_name(db, validated.category_id)
    codes = "、".join(_format_product_label(item) for item in products[:8])
    if len(products) > 8:
        codes += f" 等共 {len(products)} 款"

    return ActionProposal(
        action_type="batch_update_category",
        title="批量修改分类",
        tone="primary",
        summary_lines=[
            f"目标二级分类：{category_label}",
            f"涉及商品（{len(products)} 款）：{codes}",
        ],
        warnings=[],
        payload={"product_ids": validated.product_ids, "category_id": validated.category_id},
        snapshots=[],
        image_path=products[0].image_path if len(products) == 1 else None,
        product_previews=[_make_product_preview(prod) for prod in products],
    )


def _propose_set_product_active(db: Session, args: dict[str, Any]) -> ActionProposal:
    raw_codes = args.get("product_codes")
    if not isinstance(raw_codes, list) or not raw_codes:
        raise DomainError("product_codes 不能为空。", status_code=422)
    product_codes = list(
        dict.fromkeys(_require_product_code(code, "product_codes[]") for code in raw_codes)
    )
    is_active = _require_bool(args.get("is_active"), "is_active")

    products = _load_products_by_codes(db, product_codes)
    product_ids = [item.id for item in products]

    try:
        validated = ProductBatchIdsRequest(product_ids=product_ids)
    except ValidationError as exc:
        raise DomainError(_format_validation_error(exc), status_code=422) from exc

    invalid = [item for item in products if item.is_active == is_active]
    action_word = "启用" if is_active else "停用"
    if invalid:
        bad_codes = "、".join(_format_product_label(item) for item in invalid[:5])
        expected = "已停用" if is_active else "在用"
        raise DomainError(
            f"批量{action_word}要求所选商品全部为{expected}状态，以下商品不符合：{bad_codes}",
            status_code=409,
        )

    codes = "、".join(_format_product_label(item) for item in products[:8])
    if len(products) > 8:
        codes += f" 等共 {len(products)} 款"

    return ActionProposal(
        action_type="set_product_active",
        title=f"{action_word}商品",
        tone="primary" if is_active else "warning",
        summary_lines=[
            f"操作：将 {len(products)} 款商品设为「{'在用' if is_active else '已停用'}」",
            f"涉及商品：{codes}",
        ],
        warnings=["停用后商品不能再进行入库或出库操作，但仍可盘点或重新启用。"] if not is_active else [],
        payload={"product_ids": validated.product_ids, "is_active": is_active},
        snapshots=[],
        image_path=products[0].image_path if len(products) == 1 else None,
        product_previews=[_make_product_preview(prod) for prod in products],
    )


def verify_stock_snapshots(db: Session, snapshots: list[dict[str, Any]]) -> None:
    """Reject execution if any packaging stock changed since the proposal card was generated."""
    for snapshot in snapshots:
        product_id = snapshot.get("product_id")
        packaging_id = snapshot.get("product_packaging_id")
        expected = snapshot.get("expected_carton_count")
        packaging = db.get(ProductPackaging, packaging_id)
        if (
            packaging is None
            or packaging.product_id != product_id
            or packaging.carton_count != expected
        ):
            raise DomainError(
                "相关商品库存已发生变化，操作未执行，请重新让助手生成确认卡片。",
                status_code=409,
            )


def commit_action(
    db: Session,
    *,
    action_type: str,
    payload: dict[str, Any],
    snapshots: list[dict[str, Any]],
    settings: Settings,
) -> tuple[str, dict[str, Any]]:
    """Verify stock snapshots and execute one approved action through existing services."""
    verify_stock_snapshots(db, snapshots)

    if action_type == "stock_in":
        movement = inventory_service.create_stock_movement(
            db,
            product_id=payload["product_id"],
            direction="IN",
            payload=StockMovementCreate(
                product_packaging_id=payload.get("product_packaging_id"),
                stock_unit_type=payload.get("stock_unit_type"),
                packing_qty=payload.get("packing_qty"),
                quantity=payload["quantity"],
                remark=payload.get("remark"),
            ),
        )
        code = movement.product_code or f"#{movement.product_id}"
        unit_label = _format_stock_unit(movement.stock_unit_type_snapshot, movement.unit_snapshot)
        summary = (
            f"已完成入库：{code}，{movement.before_carton_count} → {movement.after_carton_count} {unit_label}"
        )
        return summary, {"movement_id": movement.id, "after_carton_count": movement.after_carton_count}

    if action_type == "stock_out":
        movement = inventory_service.create_stock_movement(
            db,
            product_id=payload["product_id"],
            direction="OUT",
            payload=StockMovementCreate(
                product_packaging_id=payload["product_packaging_id"],
                quantity=payload["quantity"],
                remark=payload.get("remark"),
            ),
        )
        code = movement.product_code or f"#{movement.product_id}"
        unit_label = _format_stock_unit(movement.stock_unit_type_snapshot, movement.unit_snapshot)
        summary = (
            f"已完成出库：{code}，{movement.before_carton_count} → {movement.after_carton_count} {unit_label}"
        )
        return summary, {"movement_id": movement.id, "after_carton_count": movement.after_carton_count}

    if action_type == "stock_adjust":
        movement = inventory_service.create_stock_adjustment(
            db,
            product_id=payload["product_id"],
            payload=StockAdjustmentCreate(
                product_packaging_id=payload["product_packaging_id"],
                actual_carton_count=payload["actual_carton_count"],
                remark=payload["remark"],
            ),
        )
        code = movement.product_code or f"#{movement.product_id}"
        unit_label = _format_stock_unit(movement.stock_unit_type_snapshot, movement.unit_snapshot)
        summary = (
            f"已完成盘点调整：{code}，{movement.before_carton_count} → {movement.after_carton_count} {unit_label}"
        )
        return summary, {"movement_id": movement.id, "after_carton_count": movement.after_carton_count}

    if action_type == "batch_stock_out":
        result = inventory_service.commit_batch_stock_out(
            db,
            payload=BatchStockOutCommitRequest(
                items=[BatchStockOutItem(**item) for item in payload["items"]],
                remark=payload.get("remark"),
            ),
        )
        total_parts: list[str] = []
        if result.total_cartons > 0:
            total_parts.append(f"{result.total_cartons} 箱")
        if result.total_loose_qty > 0:
            total_parts.append(f"{result.total_loose_qty} 散件")
        summary = f"已完成批量出库：{result.movement_count} 项明细，共 {' + '.join(total_parts)}"
        return summary, result.model_dump()

    if action_type == "create_product":
        if payload.get("packagings"):
            packaging_creates = [
                ProductPackagingCreate(
                    stock_unit_type=item.get("stock_unit_type", "carton"),
                    packing_qty=item.get("packing_qty"),
                    carton_count=0,
                    carton_length_cm=item.get("carton_length_cm"),
                    carton_width_cm=item.get("carton_width_cm"),
                    carton_height_cm=item.get("carton_height_cm"),
                )
                for item in payload["packagings"]
            ]
        else:
            unit_type = payload.get("stock_unit_type", "carton")
            packaging_creates = [
                ProductPackagingCreate(
                    stock_unit_type=unit_type,
                    packing_qty=qty,
                    carton_count=0,
                )
                for qty in payload["packing_qtys"]
            ]
        created = product_service.create_product(
            db,
            ProductCreate(
                category_id=payload["category_id"],
                warehouse_id=payload["warehouse_id"],
                original_product_code=payload.get("original_product_code"),
                size=payload.get("size", ""),
                unit=payload.get("unit"),
                price=Decimal(payload["price"]) if payload.get("price") is not None else None,
                remark=payload.get("remark"),
                packagings=packaging_creates,
            ),
        )
        summary = f"已新建商品：{created.product_code}（ID {created.id}）"
        return summary, {"product_id": created.id, "product_code": created.product_code}

    if action_type == "update_product":
        updates = dict(payload["updates"])
        if "price" in updates and updates["price"] is not None:
            updates["price"] = Decimal(updates["price"])
        updated = product_service.update_product(
            db,
            payload["product_id"],
            ProductUpdate(**updates),
            uploads_dir=settings.uploads_dir,
        )
        summary = f"已更新商品：{updated.product_code or f'#{updated.id}'}"
        return summary, {"product_id": updated.id, "product_code": updated.product_code}

    if action_type == "batch_update_category":
        count = product_service.batch_update_category(
            db,
            ProductBatchCategoryRequest(
                product_ids=payload["product_ids"],
                category_id=payload["category_id"],
            ),
        )
        summary = f"已批量修改 {count} 款商品的分类"
        return summary, {"updated_count": count}

    if action_type == "set_product_active":
        product_ids = payload["product_ids"]
        is_active = payload["is_active"]
        action_word = "启用" if is_active else "停用"
        if len(product_ids) == 1:
            updated = product_service.set_product_active(db, product_ids[0], is_active=is_active)
            summary = f"已{action_word}商品：{updated.product_code or f'#{updated.id}'}"
            return summary, {"updated_count": 1, "product_id": updated.id}
        count = product_service.batch_set_active(db, product_ids, is_active=is_active)
        summary = f"已批量{action_word} {count} 款商品"
        return summary, {"updated_count": count}

    raise DomainError(f"不支持的操作类型：{action_type}", status_code=400)
