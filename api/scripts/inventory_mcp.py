"""Zero-dependency stdio MCP Server wrapping Inventory System v3 HTTP APIs."""

from __future__ import annotations

import base64
import io
import json
import os
import sys
import uuid
from pathlib import Path
from typing import Any

import httpx
from PIL import Image


PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "inventory-v3", "version": "1.0.0"}
SERVER_INSTRUCTIONS = (
    "库存系统 v3 MCP 工具。"
    "所有只读查询与报价单导出工具可直接执行；"
    "所有写操作（出入库、盘点、建档、批量编辑、改分类、启停）默认 dry_run=true 只返回预览。"
    "请先用 dry_run=true 预览并向用户展示变更前后对比表格，"
    "等用户明确确认后，再使用预览返回的 idempotency_key 与预期箱数调用 dry_run=false 执行提交。"
)


class McpToolError(RuntimeError):
    """Expected validation, auth, or HTTP error surfaced cleanly to the MCP client."""


class InventoryApiClient:
    """Thin authenticated HTTP client for Inventory System v3."""

    def __init__(
        self,
        *,
        base_url: str = "",
        token: str = "",
        timeout: float = 30.0,
        client: httpx.Client | None = None,
    ) -> None:
        if client is not None:
            self._client = client
            self._owns_client = False
            return

        resolved_url = base_url.strip().rstrip("/")
        if not resolved_url:
            raise McpToolError("缺少 INVENTORY_BASE_URL 环境变量。")
        headers = {"Authorization": f"Bearer {token.strip()}"} if token.strip() else {}
        self._client = httpx.Client(base_url=resolved_url, headers=headers, timeout=timeout)
        self._owns_client = True

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def request_json(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> Any:
        cleaned_params = (
            {k: v for k, v in params.items() if v is not None} if params else None
        )
        try:
            resp = self._client.request(method, path, params=cleaned_params, json=json_body)
        except httpx.HTTPError as exc:
            raise McpToolError(f"请求库存系统失败：{exc}") from exc
        if resp.is_error:
            raise McpToolError(self._format_http_error(resp))
        return resp.json()

    def request_bytes(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        files: dict[str, tuple[str, bytes, str]] | None = None,
    ) -> bytes:
        try:
            resp = self._client.request(method, path, json=json_body, files=files)
        except httpx.HTTPError as exc:
            raise McpToolError(f"请求库存系统失败：{exc}") from exc
        if resp.is_error:
            raise McpToolError(self._format_http_error(resp))
        return resp.content

    _IMAGE_MIME_MAP = {
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
        ".webp": "image/webp",
    }

    @classmethod
    def validate_local_image(cls, raw_path: str) -> tuple[Path, str]:
        file_path = Path(str(raw_path)).expanduser()
        if not file_path.is_file():
            raise McpToolError(f"本地图片文件不存在：{file_path}")
        mime = cls._IMAGE_MIME_MAP.get(file_path.suffix.lower())
        if mime is None:
            raise McpToolError(f"不支持的图片格式（仅支持 jpg/png/webp）：{file_path.name}")
        return file_path, mime

    def upload_image(self, file_path: Path) -> str:
        resolved_path, mime = self.validate_local_image(str(file_path))
        raw = self.request_bytes(
            "POST",
            "/api/product-images",
            files={"file": (resolved_path.name, resolved_path.read_bytes(), mime)},
        )
        data = json.loads(raw.decode("utf-8"))
        return str(data["image_path"])

    @staticmethod
    def _format_http_error(resp: httpx.Response) -> str:
        detail = ""
        try:
            payload = resp.json()
            if isinstance(payload, dict) and payload.get("detail") is not None:
                detail = str(payload["detail"])
        except ValueError:
            detail = resp.text.strip()
        if resp.status_code == 401:
            return f"HTTP 401 鉴权失败：{detail or '请检查 INVENTORY_API_TOKEN 配置。'}"
        if resp.status_code == 403:
            return f"HTTP 403 权限拒绝：{detail or '当前令牌可能处于只读模式。'}"
        return f"HTTP {resp.status_code}：{detail or resp.reason_phrase}"


def _make_tool(
    name: str,
    description: str,
    properties: dict[str, Any],
    *,
    required: list[str] | None = None,
    read_only: bool,
    destructive: bool = False,
    idempotent: bool = False,
) -> dict[str, Any]:
    return {
        "name": name,
        "description": description,
        "inputSchema": {
            "type": "object",
            "properties": properties,
            "required": required or [],
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": read_only,
            "destructiveHint": destructive,
            "idempotentHint": idempotent,
        },
    }


TOOL_DEFINITIONS: list[dict[str, Any]] = [
    _make_tool(
        "get_dashboard_summary",
        "获取库存系统概览：在用商品数、总库存箱数、零库存商品数、按大类和仓库分布。",
        {},
        read_only=True,
        idempotent=True,
    ),
    _make_tool(
        "list_warehouses_and_categories",
        "列出所有仓库（含商品数、总箱数）及两级分类树。",
        {"warehouse_id": {"type": "integer", "minimum": 1, "description": "可选，仅返回该仓库有商品的分类"}},
        read_only=True,
        idempotent=True,
    ),
    _make_tool(
        "search_products",
        "按关键词（编号/原货号/尺寸/备注）、仓库、分类、状态、库存区间分页搜索商品。",
        {
            "search": {"type": "string", "maxLength": 100},
            "warehouse_id": {"type": "integer", "minimum": 1},
            "category_id": {"type": "integer", "minimum": 1},
            "status": {"type": "string", "enum": ["active", "inactive", "all"], "default": "active"},
            "stock_status": {"type": "string", "enum": ["all", "in_stock", "zero"], "default": "all"},
            "stock_min": {"type": "integer"},
            "stock_max": {"type": "integer"},
            "page": {"type": "integer", "minimum": 1, "default": 1},
            "page_size": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20},
        },
        read_only=True,
        idempotent=True,
    ),
    _make_tool(
        "get_product_detail",
        "查询单款商品详情及所有包装规格；可选 include_image=true 返回压缩主图给模型查看。",
        {
            "product_id": {"type": "integer", "minimum": 1},
            "product_code": {"type": "string", "minLength": 1, "maxLength": 64},
            "include_image": {"type": "boolean", "default": False},
        },
        read_only=True,
        idempotent=True,
    ),
    _make_tool(
        "list_inventory_movements",
        "按编号/原货号、类型（IN/OUT/ADJUST）、仓库、北京时间日期区间（YYYY-MM-DD）分页查询库存流水。",
        {
            "product_id": {"type": "integer", "minimum": 1},
            "product_packaging_id": {"type": "integer", "minimum": 1},
            "movement_type": {"type": "string", "enum": ["IN", "OUT", "ADJUST"]},
            "search": {"type": "string", "maxLength": 100},
            "warehouse_id": {"type": "integer", "minimum": 1},
            "start_date": {"type": "string", "description": "YYYY-MM-DD（北京时间）"},
            "end_date": {"type": "string", "description": "YYYY-MM-DD（北京时间）"},
            "page": {"type": "integer", "minimum": 1, "default": 1},
            "page_size": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20},
        },
        read_only=True,
        idempotent=True,
    ),
    _make_tool(
        "export_quote_excel",
        "导出国内或海外带图报价单 Excel（.xlsx）到本地指定路径。",
        {
            "product_ids": {"type": "array", "items": {"type": "integer", "minimum": 1}, "minItems": 1, "maxItems": 100},
            "output_path": {"type": "string", "minLength": 1, "description": "保存的本地 .xlsx 文件路径"},
            "template": {"type": "string", "enum": ["domestic", "overseas"], "default": "domestic"},
            "currency": {"type": "string", "enum": ["RMB", "USD"], "default": "RMB"},
            "exchange_rate": {"type": "number", "exclusiveMinimum": 0, "description": "1 USD = X RMB（美元报价必填）"},
            "validity_days": {"type": "integer", "minimum": 1},
            "customer_name": {"type": "string", "maxLength": 200},
            "quote_date": {"type": "string", "description": "YYYY-MM-DD"},
        },
        required=["product_ids", "output_path"],
        read_only=True,
        idempotent=True,
    ),
    _make_tool(
        "stock_in",
        "单品入库：支持已有包装或按新 packing_qty 自动建包装。默认 dry_run=true 预览，确认后传 idempotency_key 与 dry_run=false 提交。",
        {
            "product_id": {"type": "integer", "minimum": 1},
            "product_code": {"type": "string", "minLength": 1, "maxLength": 64},
            "product_packaging_id": {"type": "integer", "minimum": 1},
            "stock_unit_type": {"type": "string", "enum": ["carton", "loose"]},
            "packing_qty": {"type": "integer", "minimum": 1},
            "quantity": {"type": "integer", "minimum": 1},
            "remark": {"type": "string", "maxLength": 2000},
            "expected_carton_count": {"type": "integer"},
            "idempotency_key": {"type": "string", "maxLength": 120},
            "dry_run": {"type": "boolean", "default": True},
        },
        required=["quantity"],
        read_only=False,
        idempotent=True,
    ),
    _make_tool(
        "stock_out",
        "单品出库：仅限在用商品已有包装（允许负库存）。默认 dry_run=true 预览，确认后传 idempotency_key 与 dry_run=false 提交。",
        {
            "product_id": {"type": "integer", "minimum": 1},
            "product_code": {"type": "string", "minLength": 1, "maxLength": 64},
            "product_packaging_id": {"type": "integer", "minimum": 1},
            "stock_unit_type": {"type": "string", "enum": ["carton", "loose"]},
            "packing_qty": {"type": "integer", "minimum": 1},
            "quantity": {"type": "integer", "minimum": 1},
            "remark": {"type": "string", "maxLength": 2000},
            "expected_carton_count": {"type": "integer"},
            "idempotency_key": {"type": "string", "maxLength": 120},
            "dry_run": {"type": "boolean", "default": True},
        },
        required=["quantity"],
        read_only=False,
        idempotent=True,
    ),
    _make_tool(
        "stock_adjust",
        "单品盘点调整：将指定包装设为盘点后实际数量（整箱为箱数，散件为 pcs/set 个数；停用商品也可调，必填调整原因）。默认 dry_run=true 预览。",
        {
            "product_id": {"type": "integer", "minimum": 1},
            "product_code": {"type": "string", "minLength": 1, "maxLength": 64},
            "product_packaging_id": {"type": "integer", "minimum": 1},
            "stock_unit_type": {"type": "string", "enum": ["carton", "loose"]},
            "packing_qty": {"type": "integer", "minimum": 1},
            "actual_carton_count": {"type": "integer"},
            "remark": {"type": "string", "minLength": 1, "maxLength": 2000},
            "expected_carton_count": {"type": "integer"},
            "idempotency_key": {"type": "string", "maxLength": 120},
            "dry_run": {"type": "boolean", "default": True},
        },
        required=["actual_carton_count", "remark"],
        read_only=False,
        idempotent=True,
    ),
    _make_tool(
        "batch_stock_out",
        "批量原子出库（最多 100 款商品）。默认 dry_run=true 预览每行变动前/后库存，确认后传 idempotency_key（或 outbound_task_id）与 dry_run=false 提交。",
        {
            "items": {
                "type": "array",
                "minItems": 1,
                "maxItems": 1000,
                "items": {
                    "type": "object",
                    "properties": {
                        "product_id": {"type": "integer", "minimum": 1},
                        "product_code": {"type": "string", "minLength": 1, "maxLength": 64},
                        "product_packaging_id": {"type": "integer", "minimum": 1},
                        "stock_unit_type": {"type": "string", "enum": ["carton", "loose"]},
                        "packing_qty": {"type": "integer", "minimum": 1},
                        "quantity": {"type": "integer", "minimum": 1},
                        "expected_carton_count": {"type": "integer"},
                    },
                    "required": ["quantity"],
                    "additionalProperties": False,
                },
            },
            "remark": {"type": "string", "maxLength": 200},
            "idempotency_key": {"type": "string", "maxLength": 120},
            "outbound_task_id": {"type": "string", "maxLength": 120},
            "dry_run": {"type": "boolean", "default": True},
        },
        required=["items"],
        read_only=False,
        idempotent=True,
    ),
    _make_tool(
        "create_product",
        "新建商品档案（初始库存固定为 0；category_id 必须为二级子分类；支持整箱或散件 stock_unit_type='loose'；整箱可选填外箱长宽高 cm；可选传本地 image_file_path 上传主图）。默认 dry_run=true 预览。",
        {
            "category_id": {"type": "integer", "minimum": 1},
            "warehouse_id": {"type": "integer", "minimum": 1},
            "stock_unit_type": {"type": "string", "enum": ["carton", "loose"], "default": "carton"},
            "packing_qtys": {
                "type": "array",
                "minItems": 1,
                "items": {"type": ["integer", "null"], "minimum": 1},
                "description": "装箱数列表；仅单个整箱未定装箱数时可传 [null]；stock_unit_type='loose' 时可省略",
            },
            "carton_length_cm": {"type": ["number", "string", "null"]},
            "carton_width_cm": {"type": ["number", "string", "null"]},
            "carton_height_cm": {"type": ["number", "string", "null"]},
            "packagings": {
                "type": "array",
                "minItems": 1,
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
                "description": "完整包装规格列表（支持为多规格分别设置外箱长宽高 cm）；传入时优先于 packing_qtys。",
            },
            "original_product_code": {"type": "string", "maxLength": 100},
            "size": {"type": "string", "maxLength": 200, "default": ""},
            "unit": {"type": ["string", "null"], "enum": ["pcs", "set", None]},
            "price": {"type": ["number", "string", "null"]},
            "remark": {"type": "string", "maxLength": 2000},
            "image_file_path": {"type": "string", "description": "可选，本地商品图片路径"},
            "dry_run": {"type": "boolean", "default": True},
        },
        required=["category_id", "warehouse_id"],
        read_only=False,
    ),
    _make_tool(
        "batch_edit_products",
        "批量编辑商品资料（尺寸/单位/单价/备注/装箱数/外箱长宽高 cm），自动拉取最新 updated_at 乐观锁与包装旧值。默认 dry_run=true 预览。",
        {
            "items": {
                "type": "array",
                "minItems": 1,
                "maxItems": 100,
                "items": {
                    "type": "object",
                    "properties": {
                        "product_id": {"type": "integer", "minimum": 1},
                        "product_code": {"type": "string", "minLength": 1, "maxLength": 64},
                        "size": {"type": "string", "maxLength": 200},
                        "unit": {"type": ["string", "null"], "enum": ["pcs", "set", None]},
                        "price": {"type": ["number", "string", "null"]},
                        "remark": {"type": ["string", "null"], "maxLength": 2000},
                        "packagings": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "id": {"type": "integer", "minimum": 1},
                                    "previous_packing_qty": {"type": ["integer", "null"], "minimum": 1},
                                    "packing_qty": {"type": ["integer", "null"], "minimum": 1},
                                    "carton_length_cm": {"type": ["number", "string", "null"]},
                                    "carton_width_cm": {"type": ["number", "string", "null"]},
                                    "carton_height_cm": {"type": ["number", "string", "null"]},
                                },
                                "additionalProperties": False,
                            },
                        },
                    },
                    "additionalProperties": False,
                },
            },
            "confirm_stocked_packing": {"type": "boolean", "default": False},
            "dry_run": {"type": "boolean", "default": True},
        },
        required=["items"],
        read_only=False,
    ),
    _make_tool(
        "batch_update_products_status_or_category",
        "批量改分类、批量启用或批量停用商品（最多 100 款）。默认 dry_run=true 预览。",
        {
            "action": {"type": "string", "enum": ["set_category", "activate", "deactivate"]},
            "product_ids": {"type": "array", "items": {"type": "integer", "minimum": 1}, "maxItems": 100},
            "product_codes": {"type": "array", "items": {"type": "string", "minLength": 1}, "maxItems": 100},
            "category_id": {"type": "integer", "minimum": 1, "description": "action=set_category 时必填（二级分类）"},
            "dry_run": {"type": "boolean", "default": True},
        },
        required=["action"],
        read_only=False,
    ),
    _make_tool(
        "update_product_image",
        "替换或清空已有商品的主图（支持传本地 jpg/png/webp 路径或 clear_image=true）。默认 dry_run=true 预览。",
        {
            "product_id": {"type": "integer", "minimum": 1},
            "product_code": {"type": "string", "minLength": 1, "maxLength": 64},
            "image_file_path": {"type": "string", "description": "新主图本地文件路径（与 clear_image 互斥）"},
            "clear_image": {"type": "boolean", "default": False, "description": "设为 true 可清空商品主图"},
            "sync_vectors": {"type": "boolean", "default": False, "description": "更新后是否顺便触发主图向量同步"},
            "dry_run": {"type": "boolean", "default": True},
        },
        read_only=False,
    ),
]


class InventoryMcpServer:
    """MCP JSON-RPC 2.0 dispatcher over InventoryApiClient."""

    def __init__(self, api: InventoryApiClient) -> None:
        self.api = api

    def handle_message(self, message: dict[str, Any]) -> dict[str, Any] | None:
        method = message.get("method")
        msg_id = message.get("id")
        params = message.get("params") or {}

        # Notifications do not expect a JSON-RPC response.
        if msg_id is None:
            return None

        try:
            if method == "initialize":
                client_proto = params.get("protocolVersion") or PROTOCOL_VERSION
                result = {
                    "protocolVersion": client_proto,
                    "capabilities": {"tools": {}},
                    "serverInfo": SERVER_INFO,
                    "instructions": SERVER_INSTRUCTIONS,
                }
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": TOOL_DEFINITIONS}
            elif method == "tools/call":
                name = str(params.get("name") or "")
                arguments = params.get("arguments") or {}
                if not isinstance(arguments, dict):
                    raise McpToolError("arguments 必须为对象。")
                result = self._call_tool(name, arguments)
            else:
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "error": {"code": -32601, "message": f"Method not found: {method}"},
                }
            return {"jsonrpc": "2.0", "id": msg_id, "result": result}
        except McpToolError as exc:
            if method == "tools/call":
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "content": [{"type": "text", "text": str(exc)}],
                        "isError": True,
                    },
                }
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32602, "message": str(exc)},
            }
        except Exception as exc:  # pragma: no cover - defensive boundary
            if method == "tools/call":
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "content": [{"type": "text", "text": f"工具执行异常：{exc}"}],
                        "isError": True,
                    },
                }
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32603, "message": str(exc)},
            }

    @staticmethod
    def _json_result(data: Any, *, extra_content: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        content: list[dict[str, Any]] = [
            {"type": "text", "text": json.dumps(data, ensure_ascii=False, indent=2)}
        ]
        if extra_content:
            content.extend(extra_content)
        return {"content": content, "isError": False}

    def _resolve_product(
        self,
        *,
        product_id: int | None = None,
        product_code: str | None = None,
    ) -> dict[str, Any]:
        if product_id is not None:
            return self.api.request_json("GET", f"/api/products/{product_id}")
        code = (product_code or "").strip()
        if not code:
            raise McpToolError("请提供 product_id 或 product_code。")
        page = self.api.request_json(
            "GET",
            "/api/products",
            params={"search": code, "status": "all", "page": 1, "page_size": 50},
        )
        exact = [row for row in page["items"] if row.get("product_code") == code]
        if not exact:
            raise McpToolError(f"未找到商品编号为「{code}」的商品。")
        return self.api.request_json("GET", f"/api/products/{exact[0]['id']}")

    @staticmethod
    def _format_pkg_opt(pkg: dict[str, Any], unit: str | None) -> str:
        if pkg.get("stock_unit_type") == "loose":
            return f"散件(id={pkg['id']}, {pkg['carton_count']}{unit or 'pcs'})"
        return f"{pkg.get('packing_qty') or '未填装箱数'}(id={pkg['id']}, {pkg['carton_count']}箱)"

    @classmethod
    def _match_existing_packaging(
        cls,
        product: dict[str, Any],
        *,
        product_packaging_id: int | None = None,
        stock_unit_type: str | None = None,
        packing_qty: int | None = None,
        allow_missing: bool = False,
    ) -> dict[str, Any] | None:
        packagings: list[dict[str, Any]] = product.get("packagings") or []
        unit = product.get("unit")
        if product_packaging_id is not None:
            pkg = next((p for p in packagings if p["id"] == product_packaging_id), None)
            if pkg is None:
                raise McpToolError(f"包装 ID {product_packaging_id} 不属于商品 {product.get('product_code') or product['id']}。")
            if stock_unit_type is not None and pkg.get("stock_unit_type", "carton") != stock_unit_type:
                raise McpToolError(f"包装 ID {product_packaging_id} 的库存类型与 stock_unit_type={stock_unit_type} 不匹配。")
            return pkg
        if stock_unit_type == "loose":
            if packing_qty is not None:
                raise McpToolError("散件库存操作不能同时传入 packing_qty。")
            pkg = next((p for p in packagings if p.get("stock_unit_type") == "loose"), None)
            if pkg is None and not allow_missing:
                opts = ", ".join(cls._format_pkg_opt(p, unit) for p in packagings)
                raise McpToolError(f"商品 {product.get('product_code')} 尚未建立散件库存。可选：{opts}")
            return pkg
        if packing_qty is not None:
            pkg = next(
                (
                    p
                    for p in packagings
                    if p.get("stock_unit_type", "carton") == "carton"
                    and p.get("packing_qty") == packing_qty
                ),
                None,
            )
            if pkg is None and not allow_missing:
                opts = ", ".join(cls._format_pkg_opt(p, unit) for p in packagings)
                raise McpToolError(f"商品 {product.get('product_code')} 不存在装箱数为 {packing_qty} 的包装。可选：{opts}")
            return pkg
        if stock_unit_type == "carton":
            carton_pkgs = [p for p in packagings if p.get("stock_unit_type", "carton") == "carton"]
            if len(carton_pkgs) == 1:
                return carton_pkgs[0]
            if allow_missing:
                raise McpToolError("多包装整箱入库请明确指定 product_packaging_id 或 packing_qty。")
            opts = ", ".join(cls._format_pkg_opt(p, unit) for p in packagings)
            raise McpToolError(f"商品 {product.get('product_code')} 请指定 product_packaging_id 或 packing_qty。可选：{opts}")
        if len(packagings) == 1:
            return packagings[0]
        if allow_missing:
            raise McpToolError("多规格商品入库请明确指定 product_packaging_id、packing_qty 或 stock_unit_type='loose'。")
        opts = ", ".join(cls._format_pkg_opt(p, unit) for p in packagings)
        raise McpToolError(f"商品 {product.get('product_code')} 有多个规格，请指定 product_packaging_id、packing_qty 或 stock_unit_type。可选：{opts}")

    def _validate_warehouse_and_leaf_category(
        self,
        *,
        warehouse_id: int | None = None,
        category_id: int | None = None,
    ) -> tuple[str | None, str | None]:
        wh_name: str | None = None
        cat_name: str | None = None
        if warehouse_id is not None:
            warehouses = self.api.request_json("GET", "/api/warehouses")
            match = next((w for w in warehouses if w["id"] == warehouse_id), None)
            if match is None:
                raise McpToolError(f"仓库 ID {warehouse_id} 不存在。")
            wh_name = match["name"]
        if category_id is not None:
            tree = self.api.request_json("GET", "/api/categories")
            for root in tree:
                if root["id"] == category_id:
                    raise McpToolError(f"分类「{root['name']}」是一级分类，商品必须归属二级子分类。")
                for child in root.get("children") or []:
                    if child["id"] == category_id:
                        cat_name = f"{root['name']} / {child['name']}"
                        break
                if cat_name is not None:
                    break
            if cat_name is None:
                raise McpToolError(f"二级分类 ID {category_id} 不存在。")
        return wh_name, cat_name

    def _call_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        if name == "get_dashboard_summary":
            return self._json_result(self.api.request_json("GET", "/api/dashboard/summary"))

        if name == "list_warehouses_and_categories":
            warehouses = self.api.request_json("GET", "/api/warehouses/summary")
            categories = self.api.request_json(
                "GET",
                "/api/categories",
                params={"warehouse_id": args.get("warehouse_id")},
            )
            return self._json_result({"warehouses": warehouses, "categories": categories})

        if name == "search_products":
            return self._json_result(
                self.api.request_json(
                    "GET",
                    "/api/products",
                    params={
                        "search": args.get("search"),
                        "warehouse_id": args.get("warehouse_id"),
                        "category_id": args.get("category_id"),
                        "status": args.get("status", "active"),
                        "stock_status": args.get("stock_status", "all"),
                        "stock_min": args.get("stock_min"),
                        "stock_max": args.get("stock_max"),
                        "page": args.get("page", 1),
                        "page_size": args.get("page_size", 20),
                    },
                )
            )

        if name == "get_product_detail":
            product = self._resolve_product(
                product_id=args.get("product_id"),
                product_code=args.get("product_code"),
            )
            extra: list[dict[str, Any]] = []
            if args.get("include_image") and product.get("image_path"):
                raw = self.api.request_bytes("GET", f"/api/uploads/{product['image_path']}")
                with Image.open(io.BytesIO(raw)) as img:
                    rgb = img.convert("RGB")
                    rgb.thumbnail((512, 512))
                    buf = io.BytesIO()
                    rgb.save(buf, format="JPEG", quality=80)
                extra.append(
                    {
                        "type": "image",
                        "data": base64.b64encode(buf.getvalue()).decode("ascii"),
                        "mimeType": "image/jpeg",
                    }
                )
            return self._json_result(product, extra_content=extra)

        if name == "list_inventory_movements":
            return self._json_result(
                self.api.request_json(
                    "GET",
                    "/api/inventory-movements",
                    params={
                        "product_id": args.get("product_id"),
                        "product_packaging_id": args.get("product_packaging_id"),
                        "movement_type": args.get("movement_type"),
                        "search": args.get("search"),
                        "warehouse_id": args.get("warehouse_id"),
                        "start_date": args.get("start_date"),
                        "end_date": args.get("end_date"),
                        "page": args.get("page", 1),
                        "page_size": args.get("page_size", 20),
                    },
                )
            )

        if name == "export_quote_excel":
            out_path = Path(str(args["output_path"])).expanduser()
            if out_path.suffix.lower() != ".xlsx":
                out_path = out_path.with_suffix(".xlsx")
            body = {
                "product_ids": args["product_ids"],
                "template": args.get("template", "domestic"),
                "currency": args.get("currency", "RMB"),
                "exchange_rate": args.get("exchange_rate"),
                "validity_days": args.get("validity_days"),
                "customer_name": args.get("customer_name"),
                "quote_date": args.get("quote_date"),
            }
            content = self.api.request_bytes(
                "POST",
                "/api/products/batch/export-quote",
                json_body={k: v for k, v in body.items() if v is not None},
            )
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(content)
            return self._json_result(
                {
                    "saved_path": str(out_path.resolve()),
                    "bytes": len(content),
                    "product_count": len(args["product_ids"]),
                }
            )

        if name in {"stock_in", "stock_out", "stock_adjust"}:
            return self._handle_single_movement(name, args)
        if name == "batch_stock_out":
            return self._handle_batch_stock_out(args)
        if name == "create_product":
            return self._handle_create_product(args)
        if name == "batch_edit_products":
            return self._handle_batch_edit(args)
        if name == "batch_update_products_status_or_category":
            return self._handle_batch_status_or_category(args)
        if name == "update_product_image":
            return self._handle_update_product_image(args)

        raise McpToolError(f"未知工具：{name}")

    def _handle_single_movement(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        dry_run = args.get("dry_run", True)
        product = self._resolve_product(
            product_id=args.get("product_id"),
            product_code=args.get("product_code"),
        )
        if name in {"stock_in", "stock_out"} and not product["is_active"]:
            raise McpToolError(f"商品 {product.get('product_code') or product['id']} 已停用，禁止入库或出库。")

        pkg = self._match_existing_packaging(
            product,
            product_packaging_id=args.get("product_packaging_id"),
            stock_unit_type=args.get("stock_unit_type"),
            packing_qty=args.get("packing_qty"),
            allow_missing=(name == "stock_in"),
        )
        unit_type = (
            pkg.get("stock_unit_type", "carton")
            if pkg is not None
            else (args.get("stock_unit_type") or "carton")
        )
        unit_label = (product.get("unit") or "pcs") if unit_type == "loose" else "箱"
        before = pkg["carton_count"] if pkg is not None else 0
        expected = args.get("expected_carton_count")
        if expected is None and pkg is not None:
            expected = before

        if name == "stock_in":
            qty = int(args["quantity"])
            after = before + qty
            endpoint = f"/api/products/{product['id']}/stock/in"
            body: dict[str, Any] = {
                "quantity": qty,
                "remark": args.get("remark"),
                "expected_carton_count": expected,
            }
            if pkg is not None:
                body["product_packaging_id"] = pkg["id"]
            elif unit_type == "loose":
                body["stock_unit_type"] = "loose"
            else:
                body["packing_qty"] = int(args["packing_qty"])
            warnings = (
                ["将自动为该商品建立散件库存规格。"]
                if pkg is None and unit_type == "loose"
                else (["将自动为该商品创建新的装箱数规格。"] if pkg is None else [])
            )
        elif name == "stock_out":
            assert pkg is not None
            qty = int(args["quantity"])
            after = before - qty
            endpoint = f"/api/products/{product['id']}/stock/out"
            body = {
                "product_packaging_id": pkg["id"],
                "quantity": qty,
                "remark": args.get("remark"),
                "expected_carton_count": expected,
            }
            warnings = [f"出库后库存将为负数（{after} {unit_label}）。"] if after < 0 else []
        else:
            assert pkg is not None
            after = int(args["actual_carton_count"])
            if dry_run and before == after:
                raise McpToolError(f"盘点实际数量与当前账面库存（{before} {unit_label}）一致，无需调整。")
            endpoint = f"/api/products/{product['id']}/stock/adjust"
            body = {
                "product_packaging_id": pkg["id"],
                "actual_carton_count": after,
                "remark": args["remark"],
                "expected_carton_count": expected,
            }
            warnings = [f"调整后库存将为负数（{after} {unit_label}）。"] if after < 0 else []

        if dry_run:
            return self._json_result(
                {
                    "dry_run": True,
                    "action": name,
                    "product_id": product["id"],
                    "product_code": product.get("product_code"),
                    "warehouse_name": product.get("warehouse_name"),
                    "product_packaging_id": pkg["id"] if pkg else None,
                    "stock_unit_type": unit_type,
                    "unit_label": unit_label,
                    "packing_qty": pkg.get("packing_qty") if pkg else args.get("packing_qty"),
                    "before_carton_count": before,
                    "after_carton_count": after,
                    "expected_carton_count": expected,
                    "remark": args.get("remark"),
                    "idempotency_key": uuid.uuid4().hex,
                    "warnings": warnings,
                    "next_step": "请向用户展示以上明细；用户确认后传 dry_run=false、同一个 idempotency_key 与 expected_carton_count 提交。",
                }
            )

        idempotency_key = (args.get("idempotency_key") or "").strip()
        if not idempotency_key:
            raise McpToolError("dry_run=false 提交库存变更时必须提供 idempotency_key（请先 dry_run=true 预览获取）。")
        body["idempotency_key"] = idempotency_key
        movement = self.api.request_json("POST", endpoint, json_body=body)
        return self._json_result({"dry_run": False, "movement": movement})

    def _handle_batch_stock_out(self, args: dict[str, Any]) -> dict[str, Any]:
        dry_run = args.get("dry_run", True)
        raw_items: list[dict[str, Any]] = args["items"]

        resolved_products: dict[int, dict[str, Any]] = {}
        line_inputs: list[tuple[dict[str, Any], dict[str, Any]]] = []
        for entry in raw_items:
            prod = self._resolve_product(
                product_id=entry.get("product_id"),
                product_code=entry.get("product_code"),
            )
            resolved_products[prod["id"]] = prod
            line_inputs.append((entry, prod))

        preview = self.api.request_json(
            "POST",
            "/api/inventory/batch-outbound/preview",
            json_body={"product_ids": list(resolved_products.keys())},
        )
        live_by_id = {row["product_id"]: row for row in preview["products"]}

        commit_items: list[dict[str, Any]] = []
        preview_lines: list[dict[str, Any]] = []
        warnings: list[str] = []
        total_cartons = 0
        total_loose_qty = 0
        for entry, prod in line_inputs:
            live = live_by_id[prod["id"]]
            if not live["is_active"]:
                raise McpToolError(f"商品 {live.get('product_code') or live['product_id']} 已停用，不能批量出库。")
            pkg = self._match_existing_packaging(
                live,
                product_packaging_id=entry.get("product_packaging_id"),
                stock_unit_type=entry.get("stock_unit_type"),
                packing_qty=entry.get("packing_qty"),
            )
            assert pkg is not None
            qty = int(entry["quantity"])
            unit_type = pkg.get("stock_unit_type", "carton")
            unit_label = (live.get("unit") or "pcs") if unit_type == "loose" else "箱"
            before = pkg["carton_count"]
            after = before - qty
            if unit_type == "loose":
                total_loose_qty += qty
            else:
                total_cartons += qty
            expected = entry.get("expected_carton_count")
            if expected is None:
                expected = before
            if after < 0:
                warnings.append(f"{live.get('product_code') or live['product_id']} 出库后库存为 {after} {unit_label}。")
            commit_items.append(
                {
                    "product_id": live["product_id"],
                    "product_packaging_id": pkg["id"],
                    "quantity": qty,
                    "expected_carton_count": expected,
                }
            )
            preview_lines.append(
                {
                    "product_id": live["product_id"],
                    "product_code": live.get("product_code"),
                    "product_packaging_id": pkg["id"],
                    "stock_unit_type": unit_type,
                    "unit_label": unit_label,
                    "packing_qty": pkg.get("packing_qty"),
                    "before_carton_count": before,
                    "quantity": qty,
                    "after_carton_count": after,
                }
            )

        if dry_run:
            return self._json_result(
                {
                    "dry_run": True,
                    "line_count": len(preview_lines),
                    "total_cartons": total_cartons,
                    "total_loose_qty": total_loose_qty,
                    "lines": preview_lines,
                    "commit_items": commit_items,
                    "remark": args.get("remark"),
                    "outbound_task_id": args.get("outbound_task_id"),
                    "idempotency_key": uuid.uuid4().hex,
                    "warnings": warnings,
                    "next_step": "请向用户展示每行变动前/后库存；用户确认后传 dry_run=false 与同一个 idempotency_key（或 outbound_task_id）提交。",
                }
            )

        idempotency_key = (args.get("idempotency_key") or "").strip() or None
        outbound_task_id = (args.get("outbound_task_id") or "").strip() or None
        if not idempotency_key and not outbound_task_id:
            raise McpToolError("dry_run=false 提交批量出库时必须提供 idempotency_key 或 outbound_task_id。")

        result = self.api.request_json(
            "POST",
            "/api/inventory/batch-outbound/commit",
            json_body={
                "items": commit_items,
                "remark": args.get("remark"),
                "idempotency_key": idempotency_key,
                "outbound_task_id": outbound_task_id,
            },
        )
        return self._json_result({"dry_run": False, "result": result, "lines": preview_lines})

    @staticmethod
    def _normalize_dim_value(val: Any, field_name: str) -> str | None:
        if val is None:
            return None
        if isinstance(val, bool):
            raise McpToolError(f"{field_name} 不能为布尔值。")
        text = str(val).strip()
        return text or None

    def _handle_create_product(self, args: dict[str, Any]) -> dict[str, Any]:
        dry_run = args.get("dry_run", True)
        wh_id = int(args["warehouse_id"])
        cat_id = int(args["category_id"])
        wh_name, cat_name = self._validate_warehouse_and_leaf_category(
            warehouse_id=wh_id, category_id=cat_id
        )
        raw_packagings = args.get("packagings")
        packaging_payloads: list[dict[str, Any]] = []
        if raw_packagings is not None:
            if not isinstance(raw_packagings, list) or not raw_packagings:
                raise McpToolError("packagings 必须是非空数组。")
            for idx, entry in enumerate(raw_packagings, start=1):
                if not isinstance(entry, dict):
                    raise McpToolError(f"第 {idx} 个包装规格必须是对象。")
                unit_type = entry.get("stock_unit_type") or "carton"
                if unit_type not in {"carton", "loose"}:
                    raise McpToolError("stock_unit_type 仅支持 'carton' 或 'loose'。")
                pkg_item: dict[str, Any] = {
                    "stock_unit_type": unit_type,
                    "packing_qty": None if unit_type == "loose" else entry.get("packing_qty"),
                    "carton_count": 0,
                }
                if unit_type == "loose" and entry.get("packing_qty") is not None:
                    raise McpToolError("stock_unit_type='loose' 时不能填写 packing_qty。")
                for dim_key in ("carton_length_cm", "carton_width_cm", "carton_height_cm"):
                    if dim_key in entry:
                        pkg_item[dim_key] = self._normalize_dim_value(
                            entry[dim_key], f"packagings[{idx}].{dim_key}"
                        )
                packaging_payloads.append(pkg_item)
        else:
            stock_unit_type = args.get("stock_unit_type") or "carton"
            if stock_unit_type not in {"carton", "loose"}:
                raise McpToolError("stock_unit_type 仅支持 'carton' 或 'loose'。")
            if stock_unit_type == "loose":
                raw_qtys = args.get("packing_qtys")
                if raw_qtys not in (None, [], [None]):
                    raise McpToolError("stock_unit_type='loose' 时不能填写装箱数 packing_qtys。")
                packing_qtys: list[int | None] = [None]
            else:
                raw_qtys = args.get("packing_qtys")
                if not raw_qtys:
                    raise McpToolError("整箱建档请提供 packing_qtys（单包装未定可传 [null]）。")
                packing_qtys = list(raw_qtys)
            top_dims = {
                dim_key: self._normalize_dim_value(args.get(dim_key), dim_key)
                for dim_key in ("carton_length_cm", "carton_width_cm", "carton_height_cm")
                if dim_key in args
            }
            if any(v is not None for v in top_dims.values()) and len(packing_qtys) > 1:
                raise McpToolError("多包装建档同时设置外箱尺寸时，请改用 packagings 数组。")
            for q in packing_qtys:
                pkg_item = {"stock_unit_type": stock_unit_type, "packing_qty": q, "carton_count": 0}
                pkg_item.update(top_dims)
                packaging_payloads.append(pkg_item)

        image_file = args.get("image_file_path")
        if image_file:
            img_path_obj, _ = self.api.validate_local_image(str(image_file))
        else:
            img_path_obj = None

        payload: dict[str, Any] = {
            "category_id": cat_id,
            "warehouse_id": wh_id,
            "original_product_code": args.get("original_product_code"),
            "size": args.get("size", ""),
            "unit": args.get("unit"),
            "price": str(args["price"]) if args.get("price") is not None else None,
            "remark": args.get("remark"),
            "packagings": packaging_payloads,
        }
        if dry_run:
            return self._json_result(
                {
                    "dry_run": True,
                    "warehouse_name": wh_name,
                    "category_name": cat_name,
                    "image_file_path": str(img_path_obj) if img_path_obj else None,
                    "payload": payload,
                    "next_step": "请向用户展示新建商品信息；用户确认后传 dry_run=false 提交。",
                }
            )

        if img_path_obj is not None:
            payload["image_path"] = self.api.upload_image(img_path_obj)
        created = self.api.request_json("POST", "/api/products", json_body=payload)
        return self._json_result({"dry_run": False, "product": created})

    def _handle_batch_edit(self, args: dict[str, Any]) -> dict[str, Any]:
        dry_run = args.get("dry_run", True)
        confirm_stocked_packing = bool(args.get("confirm_stocked_packing", False))
        commit_items: list[dict[str, Any]] = []
        diffs: list[dict[str, Any]] = []
        warnings: list[str] = []

        for entry in args["items"]:
            prod = self._resolve_product(
                product_id=entry.get("product_id"),
                product_code=entry.get("product_code"),
            )
            item_body: dict[str, Any] = {
                "product_id": prod["id"],
                "updated_at": prod["updated_at"],
            }
            diff_row: dict[str, Any] = {
                "product_id": prod["id"],
                "product_code": prod.get("product_code"),
                "changes": {},
            }
            for field in ("size", "unit", "price", "remark"):
                if field in entry:
                    val = str(entry[field]) if field == "price" and entry[field] is not None else entry[field]
                    item_body[field] = val
                    diff_row["changes"][field] = {"before": prod.get(field), "after": val}

            if "packagings" in entry:
                live_pkgs = prod.get("packagings") or []
                pkg_edits: list[dict[str, Any]] = []
                for idx, pkg_in in enumerate(entry["packagings"]):
                    if "id" in pkg_in and pkg_in["id"] is not None:
                        live_pkg = next((p for p in live_pkgs if p["id"] == pkg_in["id"]), None)
                    elif len(live_pkgs) == 1 and len(entry["packagings"]) == 1:
                        live_pkg = live_pkgs[0]
                    elif "previous_packing_qty" in pkg_in:
                        live_pkg = next(
                            (p for p in live_pkgs if p.get("packing_qty") == pkg_in["previous_packing_qty"]),
                            None,
                        )
                    else:
                        live_pkg = live_pkgs[idx] if idx < len(live_pkgs) and len(live_pkgs) == len(entry["packagings"]) else None
                    if live_pkg is None:
                        raise McpToolError(f"商品 {prod.get('product_code')} 无法匹配要修改的包装行，请传入包装 id。")
                    if live_pkg.get("stock_unit_type") == "loose":
                        raise McpToolError(
                            f"商品 {prod.get('product_code')} 的散件规格（id={live_pkg['id']}）不支持修改装箱数或外箱尺寸。"
                        )
                    has_qty = "packing_qty" in pkg_in
                    dim_keys = ("carton_length_cm", "carton_width_cm", "carton_height_cm")
                    present_dims = [k for k in dim_keys if k in pkg_in]
                    if not has_qty and not present_dims:
                        raise McpToolError("packagings 每一项至少需要包含 packing_qty 或外箱长宽高。")
                    if present_dims and len(present_dims) != 3:
                        raise McpToolError(
                            "修改外箱尺寸需同时传入 carton_length_cm、carton_width_cm、carton_height_cm。"
                        )
                    pkg_edit: dict[str, Any] = {"id": live_pkg["id"]}
                    if has_qty:
                        prev_qty = (
                            pkg_in["previous_packing_qty"]
                            if "previous_packing_qty" in pkg_in
                            else live_pkg.get("packing_qty")
                        )
                        if (
                            pkg_in["packing_qty"] != live_pkg.get("packing_qty")
                            and live_pkg["carton_count"] != 0
                            and not confirm_stocked_packing
                        ):
                            warnings.append(
                                f"{prod.get('product_code')} 包装 id={live_pkg['id']} 当前库存 {live_pkg['carton_count']} 箱，提交时需设 confirm_stocked_packing=true。"
                            )
                        pkg_edit["previous_packing_qty"] = prev_qty
                        pkg_edit["packing_qty"] = pkg_in["packing_qty"]
                    if present_dims:
                        for dim_key in dim_keys:
                            pkg_edit[dim_key] = self._normalize_dim_value(pkg_in[dim_key], dim_key)
                    pkg_edits.append(pkg_edit)
                item_body["packagings"] = pkg_edits
                diff_row["changes"]["packagings"] = pkg_edits

            commit_items.append(item_body)
            diffs.append(diff_row)

        if dry_run:
            return self._json_result(
                {
                    "dry_run": True,
                    "item_count": len(diffs),
                    "diffs": diffs,
                    "warnings": warnings,
                    "next_step": "请向用户展示修改对比；确认后传 dry_run=false 提交。",
                }
            )

        res = self.api.request_json(
            "POST",
            "/api/products/batch/edit",
            json_body={
                "items": commit_items,
                "confirm_stocked_packing": confirm_stocked_packing,
            },
        )
        return self._json_result({"dry_run": False, "result": res})

    def _handle_batch_status_or_category(self, args: dict[str, Any]) -> dict[str, Any]:
        action = str(args["action"])
        dry_run = args.get("dry_run", True)
        ids: list[int] = list(args.get("product_ids") or [])
        for code in args.get("product_codes") or []:
            prod = self._resolve_product(product_code=code)
            if prod["id"] not in ids:
                ids.append(prod["id"])
        if not ids:
            raise McpToolError("请提供至少 1 个 product_ids 或 product_codes。")

        cat_name: str | None = None
        if action == "set_category":
            if not args.get("category_id"):
                raise McpToolError("action=set_category 时必须提供 category_id。")
            _, cat_name = self._validate_warehouse_and_leaf_category(
                category_id=int(args["category_id"])
            )

        preview = self.api.request_json(
            "POST",
            "/api/inventory/batch-outbound/preview",
            json_body={"product_ids": ids},
        )
        warnings: list[str] = []
        if action == "deactivate":
            for prod in preview["products"]:
                total_cartons = sum(
                    p["carton_count"]
                    for p in prod["packagings"]
                    if p.get("stock_unit_type", "carton") == "carton"
                )
                total_loose = sum(
                    p["carton_count"]
                    for p in prod["packagings"]
                    if p.get("stock_unit_type") == "loose"
                )
                if total_cartons != 0 or total_loose != 0:
                    parts = []
                    if total_cartons != 0:
                        parts.append(f"{total_cartons} 箱")
                    if total_loose != 0:
                        parts.append(f"{total_loose} {prod.get('unit') or 'pcs'} 散件")
                    warnings.append(f"{prod.get('product_code') or prod['product_id']} 当前仍有 {' + '.join(parts)} 库存。")

        if dry_run:
            return self._json_result(
                {
                    "dry_run": True,
                    "action": action,
                    "target_category_name": cat_name,
                    "product_count": len(preview["products"]),
                    "products": [
                        {
                            "product_id": p["product_id"],
                            "product_code": p["product_code"],
                            "is_active": p["is_active"],
                            "total_cartons": sum(
                                pk["carton_count"]
                                for pk in p["packagings"]
                                if pk.get("stock_unit_type", "carton") == "carton"
                            ),
                            "loose_qty": sum(
                                pk["carton_count"]
                                for pk in p["packagings"]
                                if pk.get("stock_unit_type") == "loose"
                            ),
                        }
                        for p in preview["products"]
                    ],
                    "warnings": warnings,
                    "next_step": "请向用户确认受影响商品；确认后传 dry_run=false 提交。",
                }
            )

        if action == "set_category":
            res = self.api.request_json(
                "POST",
                "/api/products/batch/category",
                json_body={"product_ids": ids, "category_id": int(args["category_id"])},
            )
        elif action == "activate":
            res = self.api.request_json(
                "POST",
                "/api/products/batch/activate",
                json_body={"product_ids": ids},
            )
        else:
            res = self.api.request_json(
                "POST",
                "/api/products/batch/deactivate",
                json_body={"product_ids": ids},
            )
        return self._json_result({"dry_run": False, "action": action, "result": res})

    def _handle_update_product_image(self, args: dict[str, Any]) -> dict[str, Any]:
        dry_run = args.get("dry_run", True)
        clear_image = bool(args.get("clear_image", False))
        raw_image_path = (args.get("image_file_path") or "").strip()
        sync_vectors = bool(args.get("sync_vectors", False))

        if clear_image and raw_image_path:
            raise McpToolError("image_file_path 与 clear_image=true 不能同时提供。")
        if not clear_image and not raw_image_path:
            raise McpToolError("请提供 image_file_path，或将 clear_image 设为 true。")

        img_path_obj: Path | None = None
        if raw_image_path:
            img_path_obj, _ = self.api.validate_local_image(raw_image_path)

        product = self._resolve_product(
            product_id=args.get("product_id"),
            product_code=args.get("product_code"),
        )
        action = "clear" if clear_image else "replace"
        if dry_run:
            return self._json_result(
                {
                    "dry_run": True,
                    "action": action,
                    "product_id": product["id"],
                    "product_code": product.get("product_code"),
                    "before_image_path": product.get("image_path"),
                    "new_image_file_path": str(img_path_obj) if img_path_obj else None,
                    "sync_vectors": sync_vectors,
                    "next_step": "请向用户确认商品及图片变更；确认后传 dry_run=false 提交。",
                }
            )

        next_image_path = None if clear_image else self.api.upload_image(img_path_obj)  # type: ignore[arg-type]
        updated = self.api.request_json(
            "PATCH",
            f"/api/products/{product['id']}",
            json_body={"image_path": next_image_path},
        )
        out: dict[str, Any] = {"dry_run": False, "action": action, "product": updated}
        if sync_vectors:
            try:
                out["vector_sync"] = self.api.request_json("POST", "/api/ai/vectors/sync")
            except McpToolError as exc:
                out["vector_sync_warning"] = str(exc)
        return self._json_result(out)


def main() -> int:
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)

    api = InventoryApiClient(
        base_url=os.getenv("INVENTORY_BASE_URL", "http://127.0.0.1:18082"),
        token=os.getenv("INVENTORY_API_TOKEN", ""),
        timeout=float(os.getenv("INVENTORY_TIMEOUT_SECONDS", "30")),
    )
    server = InventoryMcpServer(api)
    try:
        for raw_line in sys.stdin:
            line = raw_line.strip()
            if not line:
                continue
            try:
                message = json.loads(line)
            except json.JSONDecodeError as exc:
                err_resp = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": f"Parse error: {exc}"},
                }
                sys.stdout.write(json.dumps(err_resp, ensure_ascii=False) + "\n")
                sys.stdout.flush()
                continue

            if not isinstance(message, dict):
                continue
            response = server.handle_message(message)
            if response is not None:
                sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
                sys.stdout.flush()
    finally:
        api.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
