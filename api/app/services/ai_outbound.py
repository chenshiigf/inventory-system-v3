"""Visual outbound order parsing, cropping, quantity comparison, and vector-assisted review."""

from __future__ import annotations

import base64
from collections import defaultdict
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from io import BytesIO
import json
import logging
import os
from pathlib import Path
import re
import shutil
import threading
import time
from typing import Any, Callable, Sequence
import uuid

import httpx
from PIL import Image, ImageOps
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload, selectinload, sessionmaker

from app.config import Settings
from app.errors import DomainError
from app.models import Product
from app.services import ai_vectors


logger = logging.getLogger(__name__)

TASK_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,64}$")
MAX_IMAGE_PIXELS = ai_vectors.MAX_IMAGE_PIXELS

FIELD_ORDER_PROMPT = """你是仓库出库单据视觉识别助手。请仔细分析这张【现场拍摄的商品下单图】。
图中有 1 个或多个商品，每个商品下方通常有手写信息（客户临时货号、箱数×装箱数、备注等）。
请严格按【手写临时货号】分组提取，返回纯 JSON（不要输出解释文字），格式如下：
{
  "items": [
    {
      "customer_code": "客户临时货号，例如 M26-1、66259-65、XM10-99，或简写编号如 -17、-33、#12、17（严禁把 -17、-33 放进 remark 而编造 UNKNOWN_1）；仅当图上完全没有任何编号文字时才写 UNKNOWN_1",
      "field_qty": "现场定货数量，规范为 <箱数>箱×<装箱数><单位>，例如 2箱×48pcs、2箱×12set；其中手写 p/pc/ps 统一写为 pcs；若带尾箱或无法确定，原样抄写手写文本；若无则空字符串",
      "remark": "手写备注（如 mix、混款、完、单色、外箱尺寸等）；注意不要把 mix 写进 customer_code，也不要把 -17/-33 这类临时货号写进 remark；无则空字符串",
      "bbox": [x1, y1, x2, y2]
    }
  ]
}
重要规则：
1. 按【手写临时货号】一对一输出：如果图中有 2 个或 3 个不同颜色/花色的同款商品摆在一起，但下方只写了一个临时货号（例如 M26-1 下面摆了 2 个花瓶，或 m26-93 下面摆了 3 个花瓶），它们属于同一个混色款，必须合并成 1 条记录，bbox 框住这几个同款商品的整体区域；严禁拆成多条或给伴随颜色编造 UNKNOWN_1！
2. 只有当图上明确并排写了多个不同的临时货号时（如 M26-10、M26-11、M26-12），才分别框出每个货号对应的商品。
3. bbox 使用 0~1000 的归一化整数坐标 [x1, y1, x2, y2]（左上角到右下角），尽量只框选商品实物外观区域，减少下方手写文字与白边干扰。
4. 按照从左到右、从上到下的顺序输出，不要遗漏。
5. 以短横线开头的简写编号（如 -17、-33）是省略了前缀的临时货号，必须填入 customer_code，不得放入 remark；识别字母和数字时注意区分 0 与 O、1 与 I、XM 与手写连笔。"""

DELIVERY_SHEET_PROMPT = """你是仓库出库单视觉识别助手。请仔细分析这张【仓管开的订货出库单/送货单】。
请提取单据头信息以及每一行商品的实际出库数量与备注，严格返回纯 JSON（不要输出解释文字），格式如下：
{
  "customer_name": "客户名称，未见则空字符串",
  "delivery_no": "送货单号/出库单号（多个用短横线连接），未见则空字符串",
  "items": [
    {
      "customer_code": "品名及规格列中的临时货号/客户货号（如 M26-1、-17、-33）",
      "delivery_qty": "实际出库数量，严格按 <单位列数字>箱×<数量列数字> 格式输出（例如 单位=2、数量=48 则输出 2箱×48）；若有拆箱/尾箱或括号备注（如 2箱×24pcs+1箱×21pcs(完欠1个)），必须完整原样保留",
      "remark": "单价列/金额列/行尾的备注（如 完、欠、47×47×51 外箱尺寸等）；无则空字符串"
    }
  ]
}
核心表格规则（极其重要，切勿算错）：
1. 鑫茂手写送货单的列含义：
   - 【品名及规格】= 临时货号（customer_code）
   - 【单位】列 = 箱数（如 2、4，底部“合计 xx 件”即所有箱数之和）
   - 【数量】列 = 每箱装箱数（如 48、96、12、144）——严禁把【数量】列当成总件数再除以【单位】列箱数！例如 单位=2、数量=48 时，delivery_qty 必须是 2箱×48，绝不能写成 2箱×24！
2. 如果送货单上没有写单位（没写 pcs 或 set），delivery_qty 就不要自己猜测补 pcs，直接写 2箱×48 或 2箱×12。
3. 【单价】列常手写“完”、“欠”等仓库状态，【金额】列常手写外箱尺寸（如 47×47×51），请放到 remark 中。
4. 如果多行共用一个大括号（例如右侧手写 `>` 或 `}` 指向同一个外箱尺寸 40×29×44），必须把该外箱尺寸分别复制到被括号括住的每一行的 remark 中，不要只写在一行上！"""

_SIMPLE_QTY_RE = re.compile(
    r"^\s*(\d+)\s*(?:箱|件|ctn|ctns)?\s*[×xX*]\s*(\d+)\s*([a-zA-Z\u4e00-\u9fff]*)\s*$"
)
_LOOSE_QTY_RE = re.compile(
    r"^\s*(\d+)\s*(pcs|pc|ps|pes|pce|p|set|sets|个|套)\s*$",
    re.IGNORECASE,
)
_SPLIT_PAIR_RE = re.compile(r"(\d+)\s*(?:箱|件|ctn|ctns)?\s*[×xX*]\s*(\d+)")
_CARTON_DIM_RE = re.compile(
    r"(?<![\d.])(\d+(?:\.\d{1,2})?)\s*[×xX*]\s*(\d+(?:\.\d{1,2})?)\s*[×xX*]\s*(\d+(?:\.\d{1,2})?)\s*(?:cm)?(?![\d.])",
    re.IGNORECASE,
)
_CLEARANCE_RE = re.compile(r"完|清仓|发完")
_UNIT_ALIAS_MAP = {
    "p": "pcs",
    "pc": "pcs",
    "ps": "pcs",
    "pes": "pcs",
    "pce": "pcs",
    "pcs": "pcs",
    "个": "pcs",
    "set": "set",
    "sets": "set",
    "套": "set",
}


@dataclass(frozen=True)
class ParsedQuantity:
    cartons: int | None
    packing_qty: int | None
    unit: str
    raw: str
    loose_qty: int | None = None

    @property
    def is_loose(self) -> bool:
        return self.loose_qty is not None and self.loose_qty > 0

    @property
    def is_valid(self) -> bool:
        if self.is_loose:
            return True
        return (
            self.cartons is not None
            and self.packing_qty is not None
            and self.cartons > 0
            and self.packing_qty > 0
        )

    @property
    def total(self) -> int | None:
        if self.is_loose:
            return self.loose_qty
        if not self.is_valid:
            return None
        assert self.cartons is not None and self.packing_qty is not None
        return self.cartons * self.packing_qty


@dataclass(frozen=True)
class QuantityComparison:
    status: str  # "MATCH", "DIFF", "CHECK"
    primary_label: str
    detail_lines: list[str]
    has_diff: bool
    field_total: int | None
    delivery_total: int | None
    unit: str


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_slug(text: str, max_len: int = 32) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "_", (text or "").strip()).strip("_")
    return (cleaned or "item")[:max_len]


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _sanitize_text(text: str | None, secret: str, max_len: int = 240) -> str:
    if not text:
        return ""
    cleaned = str(text)
    if secret:
        cleaned = cleaned.replace(secret, "[REDACTED]")
    return " ".join(cleaned.split())[:max_len]


def _to_rgb_white_bg(img: Image.Image) -> Image.Image:
    transposed = ImageOps.exif_transpose(img)
    if "A" in transposed.getbands() or "transparency" in transposed.info:
        rgba = transposed.convert("RGBA")
        bg = Image.new("RGB", rgba.size, (255, 255, 255))
        bg.paste(rgba, mask=rgba.getchannel("A"))
        return bg
    return transposed if transposed.mode == "RGB" else transposed.convert("RGB")


def save_normalized_original(raw_bytes: bytes, dest_path: Path) -> tuple[int, int]:
    """EXIF-transpose and save uploaded photo as RGB JPEG so canvas & crop boxes match 1:1."""
    if not raw_bytes:
        raise DomainError("上传的图片文件为空。", status_code=400)
    prev_max = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
    try:
        with Image.open(BytesIO(raw_bytes)) as src:
            w, h = src.size
            if w * h > MAX_IMAGE_PIXELS:
                raise DomainError("图片分辨率过大，请缩小后重试。", status_code=413)
            rgb = _to_rgb_white_bg(src)
            dest_path.parent.mkdir(parents=True, exist_ok=True)
            rgb.save(dest_path, format="JPEG", quality=92, optimize=True)
            return rgb.size
    except DomainError:
        raise
    except Exception as exc:
        raise DomainError(f"无法解析图片文件：{type(exc).__name__}", status_code=400) from exc
    finally:
        Image.MAX_IMAGE_PIXELS = prev_max


def prepare_vl_jpeg(
    source: Path | bytes,
    *,
    max_dimension: int = 1600,
    quality: int = 88,
) -> tuple[bytes, int, int]:
    prev_max = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
    try:
        cm = Image.open(source) if isinstance(source, Path) else Image.open(BytesIO(source))
        with cm as src:
            rgb = _to_rgb_white_bg(src)
            orig_w, orig_h = rgb.size
            if max(orig_w, orig_h) > max_dimension:
                rgb.thumbnail((max_dimension, max_dimension), Image.Resampling.LANCZOS)
            buf = BytesIO()
            rgb.save(buf, format="JPEG", quality=quality, optimize=True)
            return buf.getvalue(), orig_w, orig_h
    finally:
        Image.MAX_IMAGE_PIXELS = prev_max


def normalize_bbox(
    bbox: object,
    width: int,
    height: int,
) -> tuple[list[int], tuple[int, int, int, int]] | None:
    if width <= 0 or height <= 0:
        return None
    if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
        return None
    try:
        coords = [float(v) for v in bbox]
    except (TypeError, ValueError):
        return None
    if any(v != v for v in coords):
        return None

    x1, y1, x2, y2 = coords
    max_val = max(coords)
    if max_val <= 1.0 and min(coords) >= 0.0:
        nx1, ny1, nx2, ny2 = x1 * 1000.0, y1 * 1000.0, x2 * 1000.0, y2 * 1000.0
    elif max_val > 1000.0:
        nx1 = x1 / width * 1000.0
        ny1 = y1 / height * 1000.0
        nx2 = x2 / width * 1000.0
        ny2 = y2 / height * 1000.0
    else:
        nx1, ny1, nx2, ny2 = x1, y1, x2, y2

    lo_x, hi_x = sorted((nx1, nx2))
    lo_y, hi_y = sorted((ny1, ny2))
    clamped_norm = [
        max(0, min(1000, int(round(lo_x)))),
        max(0, min(1000, int(round(lo_y)))),
        max(0, min(1000, int(round(hi_x)))),
        max(0, min(1000, int(round(hi_y)))),
    ]
    px1 = max(0, min(width - 1, int(round(clamped_norm[0] / 1000.0 * width))))
    py1 = max(0, min(height - 1, int(round(clamped_norm[1] / 1000.0 * height))))
    px2 = max(0, min(width, int(round(clamped_norm[2] / 1000.0 * width))))
    py2 = max(0, min(height, int(round(clamped_norm[3] / 1000.0 * height))))

    if px2 - px1 < 16 or py2 - py1 < 16:
        return None
    return clamped_norm, (px1, py1, px2, py2)


def crop_image_norm(
    source_path: Path,
    bbox_norm_1000: Sequence[float | int],
    dest_path: Path,
    *,
    pad_ratio: float = 0.02,
) -> Path:
    with Image.open(source_path) as src:
        rgb = _to_rgb_white_bg(src)
        w, h = rgb.size
        normed = normalize_bbox(list(bbox_norm_1000), w, h)
        if normed is None:
            raise DomainError(f"框选坐标无效：{bbox_norm_1000!r}", status_code=400)
        _, (px1, py1, px2, py2) = normed
        pad_x = int(round((px2 - px1) * pad_ratio))
        pad_y = int(round((py2 - py1) * pad_ratio))
        crop_box = (
            max(0, px1 - pad_x),
            max(0, py1 - pad_y),
            min(w, px2 + pad_x),
            min(h, py2 + pad_y),
        )
        cropped = rgb.crop(crop_box)
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        cropped.save(dest_path, format="JPEG", quality=92, optimize=True)
        return dest_path


def _extract_json_object(text: str) -> dict[str, Any]:
    raw = text.strip()
    if not raw:
        raise ValueError("Model returned empty response")
    fenced = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", raw, flags=re.IGNORECASE)
    if fenced:
        raw = fenced.group(1).strip()
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass
    idx = raw.find("{")
    if idx != -1:
        parsed, _ = json.JSONDecoder().raw_decode(raw, idx)
        if isinstance(parsed, dict):
            return parsed
    raise ValueError("Model response is not a valid JSON object")


def _extract_message_text(content: object) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
        return "\n".join(parts)
    return ""


def request_vl_json(
    jpeg_bytes: bytes,
    prompt: str,
    *,
    settings: Settings,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    if not settings.ai_api_key:
        raise DomainError("AI_API_KEY 未配置，无法调用视觉模型。", status_code=503)

    url = f"{settings.ai_base_url}/chat/completions"
    payload = {
        "model": settings.ai_vl_model,
        "temperature": 0.0,
        "messages": [
            {
                "role": "user",
                "content": [
                    {
                        "type": "image_url",
                        "image_url": {
                            "url": "data:image/jpeg;base64," + base64.b64encode(jpeg_bytes).decode("ascii")
                        },
                    },
                    {"type": "text", "text": prompt},
                ],
            }
        ],
    }

    try:
        with httpx.Client(
            transport=transport,
            timeout=max(settings.ai_timeout_seconds, 90),
            follow_redirects=False,
        ) as client:
            response = client.post(
                url,
                json=payload,
                headers={"Authorization": f"Bearer {settings.ai_api_key}"},
            )
    except httpx.TimeoutException as exc:
        raise DomainError("视觉模型响应超时，请稍后重试。", status_code=504) from exc
    except httpx.HTTPError as exc:
        logger.warning("VL upstream HTTP error: %s", type(exc).__name__)
        raise DomainError("视觉模型网络请求失败，请检查配置或稍后重试。", status_code=502) from exc

    if response.status_code != 200:
        detail = f"视觉模型返回异常（HTTP {response.status_code}）"
        try:
            err_body = response.json()
            if isinstance(err_body, dict):
                err_obj = err_body.get("error") if isinstance(err_body.get("error"), dict) else err_body
                msg = _sanitize_text(err_obj.get("message"), settings.ai_api_key)
                if msg:
                    detail = f"视觉模型返回异常（HTTP {response.status_code}）：{msg}"
        except ValueError:
            pass
        raise DomainError(detail, status_code=502)

    try:
        body = response.json()
        content = body["choices"][0]["message"]["content"]
        return _extract_json_object(_extract_message_text(content))
    except (ValueError, KeyError, TypeError, IndexError) as exc:
        raise DomainError(
            f"视觉模型返回格式无效：{_sanitize_text(str(exc), settings.ai_api_key)}",
            status_code=502,
        ) from exc


def normalize_unit_alias(unit: str) -> str:
    cleaned = (unit or "").strip()
    if not cleaned:
        return ""
    return _UNIT_ALIAS_MAP.get(cleaned.lower(), cleaned)


def normalize_qty_text(text: str) -> str:
    raw = (text or "").strip()
    if not raw:
        return ""
    if any(ch in raw for ch in ("+", "(", "（")):
        return raw
    m = _SIMPLE_QTY_RE.match(raw)
    if not m:
        return raw
    cartons, packing, unit = m.group(1), m.group(2), normalize_unit_alias(m.group(3))
    return f"{int(cartons)}箱×{int(packing)}{unit}"


def normalize_customer_code(code: str) -> str:
    s = (code or "").strip().upper()
    s = re.sub(r"[－—–−]", "-", s)
    s = re.sub(r"\s+", "", s)
    return s


def _join_remarks(*parts: str) -> str:
    seen: list[str] = []
    for part in parts:
        clean = (part or "").strip()
        if clean and clean not in seen:
            seen.append(clean)
    return "; ".join(seen)


def _union_bbox(boxes: list[list[int] | None]) -> list[int] | None:
    valid = [b for b in boxes if isinstance(b, list) and len(b) == 4]
    if not valid:
        return None
    return [
        min(int(b[0]) for b in valid),
        min(int(b[1]) for b in valid),
        max(int(b[2]) for b in valid),
        max(int(b[3]) for b in valid),
    ]


def _merge_same_photo_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if len(items) <= 1:
        return items

    grouped: list[dict[str, Any]] = []
    index_by_key: dict[str, int] = {}
    for entry in items:
        code = str(entry.get("customer_code") or "").strip()
        key = normalize_customer_code(code)
        is_unknown = not key or key.startswith("UNKNOWN")
        if not is_unknown and key in index_by_key:
            existing = grouped[index_by_key[key]]
            existing["bbox"] = _union_bbox([existing.get("bbox"), entry.get("bbox")])
            if not existing.get("field_qty") and entry.get("field_qty"):
                existing["field_qty"] = str(entry["field_qty"]).strip()
            existing["remark"] = _join_remarks(
                str(existing.get("remark") or ""),
                str(entry.get("remark") or ""),
            )
        else:
            if not is_unknown:
                index_by_key[key] = len(grouped)
            grouped.append(dict(entry))

    named = [
        it
        for it in grouped
        if not normalize_customer_code(str(it.get("customer_code") or "")).startswith("UNKNOWN")
    ]
    unknowns = [
        it
        for it in grouped
        if normalize_customer_code(str(it.get("customer_code") or "")).startswith("UNKNOWN")
    ]
    if len(named) == 1 and unknowns and all(not str(u.get("field_qty") or "").strip() for u in unknowns):
        named[0]["bbox"] = _union_bbox([named[0].get("bbox"), *[u.get("bbox") for u in unknowns]])
        for u in unknowns:
            named[0]["remark"] = _join_remarks(
                str(named[0].get("remark") or ""),
                str(u.get("remark") or ""),
            )
        return named
    return grouped


def _inherit_unit_from_field(field_qty: str, delivery_qty: str) -> str:
    if not delivery_qty or any(ch in delivery_qty for ch in ("+", "(", "（")):
        return delivery_qty
    dm = _SIMPLE_QTY_RE.match(delivery_qty)
    fm = _SIMPLE_QTY_RE.match(field_qty) if field_qty else None
    if dm and not dm.group(3).strip() and fm and fm.group(3).strip():
        unit = normalize_unit_alias(fm.group(3))
        return f"{int(dm.group(1))}箱×{int(dm.group(2))}{unit}"
    return delivery_qty


def _format_dim_compact(value: Decimal) -> str:
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def parse_carton_dimensions(text: object) -> dict[str, str] | None:
    raw = "" if text is None else str(text).strip()
    if not raw:
        return None
    for match in _CARTON_DIM_RE.finditer(raw):
        parts: list[Decimal] = []
        valid = True
        for group in match.groups():
            try:
                val = Decimal(group)
            except InvalidOperation:
                valid = False
                break
            if not val.is_finite() or val <= 0 or val >= Decimal("1000000"):
                valid = False
                break
            parts.append(val)
        if valid and len(parts) == 3:
            return {
                "carton_length_cm": _format_dim_compact(parts[0]),
                "carton_width_cm": _format_dim_compact(parts[1]),
                "carton_height_cm": _format_dim_compact(parts[2]),
            }
    return None


def _is_unknown_code(code: str) -> bool:
    key = normalize_customer_code(code)
    return not key or key.startswith("UNKNOWN")


def _ocr_fuzzy_code(code: str) -> str:
    norm = normalize_customer_code(code)
    if not norm:
        return ""
    out_parts: list[str] = []
    for part in norm.split("-"):
        if any(ch.isdigit() for ch in part):
            fixed = part.replace("O", "0").replace("Q", "0").replace("I", "1").replace("L", "1")
            out_parts.append(fixed)
        else:
            out_parts.append(part)
    return "-".join(out_parts)


def _code_numeric_tail(code: str) -> str | None:
    norm = normalize_customer_code(code)
    m = re.search(r"(-\d+)$", norm)
    return m.group(1) if m else None


def _extract_remark_code_tokens(remark: str) -> list[str]:
    return [tok.strip() for tok in re.split(r"[;；,，\s]+", remark or "") if tok.strip()]


def _strip_remark_token(remark: str, matched_norm_key: str) -> str:
    if not remark or not matched_norm_key:
        return (remark or "").strip()
    kept_segments: list[str] = []
    for seg in re.split(r"[;；]+", remark):
        clean_seg = seg.strip()
        if not clean_seg:
            continue
        seg_key = normalize_customer_code(clean_seg)
        if seg_key == matched_norm_key or _ocr_fuzzy_code(clean_seg) == matched_norm_key:
            continue
        tokens = [
            tok
            for tok in clean_seg.split()
            if normalize_customer_code(tok) != matched_norm_key
            and _ocr_fuzzy_code(tok) != matched_norm_key
        ]
        joined = " ".join(tokens).strip()
        if joined:
            kept_segments.append(joined)
    return "; ".join(kept_segments)


def _qty_signature(qty_text: str) -> tuple[int, int] | None:
    parsed = parse_quantity_spec(qty_text)
    if parsed.cartons is not None and parsed.packing_qty is not None:
        return (parsed.cartons, parsed.packing_qty)
    return None


def merge_field_and_delivery(
    field_items: list[dict[str, Any]],
    delivery_items: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    normalized_fields = [
        {
            "customer_code": str(f.get("customer_code") or "").strip(),
            "field_qty": normalize_qty_text(str(f.get("field_qty") or "")),
            "remark": str(f.get("remark") or "").strip(),
            "source_image": f.get("source_image"),
            "bbox": f.get("bbox"),
            "crop_image": f.get("crop_image"),
        }
        for f in field_items
    ]
    normalized_deliveries = [
        {
            "customer_code": str(d.get("customer_code") or "").strip(),
            "delivery_qty": normalize_qty_text(str(d.get("delivery_qty") or "")),
            "remark": str(d.get("remark") or "").strip(),
        }
        for d in delivery_items
    ]

    matched_delivery: set[int] = set()
    field_matches: dict[int, tuple[int, str, str]] = {}

    def pick_delivery(
        candidate_indices: list[int],
        field_sig: tuple[int, int] | None,
    ) -> int | None:
        if not candidate_indices:
            return None
        if field_sig is not None:
            for di in candidate_indices:
                if _qty_signature(normalized_deliveries[di]["delivery_qty"]) == field_sig:
                    return di
        return candidate_indices[0]

    # Pass 1: exact normalized customer_code match
    for fi, f in enumerate(normalized_fields):
        f_code = f["customer_code"]
        f_key = normalize_customer_code(f_code)
        if _is_unknown_code(f_code):
            continue
        di = next(
            (
                idx
                for idx, d in enumerate(normalized_deliveries)
                if idx not in matched_delivery and normalize_customer_code(d["customer_code"]) == f_key
            ),
            None,
        )
        if di is not None:
            matched_delivery.add(di)
            d_code = normalized_deliveries[di]["customer_code"]
            resolved = d_code if d_code and normalize_customer_code(d_code) == f_key and d_code != f_code else f_code
            field_matches[fi] = (di, resolved, f["remark"])

    # Pass 2: rescue UNKNOWN_* field items whose remark holds a shorthand/customer code (e.g. -17, -33)
    for fi, f in enumerate(normalized_fields):
        if fi in field_matches or not _is_unknown_code(f["customer_code"]):
            continue
        f_sig = _qty_signature(f["field_qty"])
        tokens = _extract_remark_code_tokens(f["remark"])
        chosen_di: int | None = None
        chosen_tok_norm = ""
        for tok in tokens:
            tok_norm = normalize_customer_code(tok)
            tok_fuzzy = _ocr_fuzzy_code(tok)
            if not tok_norm or tok_norm.startswith("UNKNOWN"):
                continue
            candidates = [
                idx
                for idx, d in enumerate(normalized_deliveries)
                if idx not in matched_delivery
                and not _is_unknown_code(d["customer_code"])
                and (
                    normalize_customer_code(d["customer_code"]) == tok_norm
                    or (tok_fuzzy and _ocr_fuzzy_code(d["customer_code"]) == tok_fuzzy)
                )
            ]
            if candidates:
                chosen_di = pick_delivery(candidates, f_sig)
                chosen_tok_norm = tok_fuzzy if (tok_fuzzy and _ocr_fuzzy_code(normalized_deliveries[chosen_di]["customer_code"]) == tok_fuzzy) else tok_norm
                break
        if chosen_di is not None:
            matched_delivery.add(chosen_di)
            d_code = normalized_deliveries[chosen_di]["customer_code"]
            cleaned_remark = _strip_remark_token(f["remark"], chosen_tok_norm)
            field_matches[fi] = (chosen_di, d_code, cleaned_remark)

    # Pass 3a: OCR lookalike fuzzy match (0/O, 1/I/L inside digit-containing segments)
    for fi, f in enumerate(normalized_fields):
        if fi in field_matches or _is_unknown_code(f["customer_code"]):
            continue
        f_fuzzy = _ocr_fuzzy_code(f["customer_code"])
        if not f_fuzzy:
            continue
        candidates = [
            idx
            for idx, d in enumerate(normalized_deliveries)
            if idx not in matched_delivery
            and not _is_unknown_code(d["customer_code"])
            and _ocr_fuzzy_code(d["customer_code"]) == f_fuzzy
        ]
        chosen_di = pick_delivery(candidates, _qty_signature(f["field_qty"]))
        if chosen_di is not None:
            matched_delivery.add(chosen_di)
            d_code = normalized_deliveries[chosen_di]["customer_code"]
            resolved = (
                d_code
                if len(normalize_customer_code(d_code)) >= len(normalize_customer_code(f["customer_code"]))
                else f["customer_code"]
            )
            field_matches[fi] = (chosen_di, resolved, f["remark"])

    # Pass 3b: strict 1-to-1 unique numeric tail (-99 / -103) + exact (cartons, packing_qty) rescue
    unmatched_field_sigs: dict[tuple[str, tuple[int, int]], list[int]] = defaultdict(list)
    unmatched_delivery_sigs: dict[tuple[str, tuple[int, int]], list[int]] = defaultdict(list)
    for fi, f in enumerate(normalized_fields):
        if fi in field_matches or _is_unknown_code(f["customer_code"]):
            continue
        tail = _code_numeric_tail(f["customer_code"])
        sig = _qty_signature(f["field_qty"])
        if tail and sig is not None:
            unmatched_field_sigs[(tail, sig)].append(fi)
    for di, d in enumerate(normalized_deliveries):
        if di in matched_delivery or _is_unknown_code(d["customer_code"]):
            continue
        tail = _code_numeric_tail(d["customer_code"])
        sig = _qty_signature(d["delivery_qty"])
        if tail and sig is not None:
            unmatched_delivery_sigs[(tail, sig)].append(di)

    for key_sig, f_indices in unmatched_field_sigs.items():
        d_indices = unmatched_delivery_sigs.get(key_sig, [])
        if len(f_indices) == 1 and len(d_indices) == 1:
            fi = f_indices[0]
            di = d_indices[0]
            if di in matched_delivery:
                continue
            matched_delivery.add(di)
            f_code = normalized_fields[fi]["customer_code"]
            d_code = normalized_deliveries[di]["customer_code"]
            resolved = (
                d_code
                if len(normalize_customer_code(d_code)) >= len(normalize_customer_code(f_code))
                else f_code
            )
            field_matches[fi] = (di, resolved, normalized_fields[fi]["remark"])

    merged: list[dict[str, Any]] = []
    for fi, f in enumerate(normalized_fields):
        match = field_matches.get(fi)
        if match is not None:
            di, resolved_code, f_remark = match
            d = normalized_deliveries[di]
            delivery_qty = _inherit_unit_from_field(f["field_qty"], d["delivery_qty"])
            remark = _join_remarks(f_remark, d["remark"])
            cust_code = resolved_code
        else:
            cust_code = f["customer_code"]
            delivery_qty = ""
            miss_note = "出库单未见此款" if normalized_deliveries else ""
            remark = _join_remarks(f["remark"], miss_note)

        merged.append(
            {
                "customer_code": cust_code,
                "field_qty": f["field_qty"],
                "delivery_qty": delivery_qty,
                "remark": remark,
                "source_image": f["source_image"],
                "bbox": f["bbox"],
                "crop_image": f["crop_image"],
            }
        )

    for di, d in enumerate(normalized_deliveries):
        if di in matched_delivery:
            continue
        merged.append(
            {
                "customer_code": d["customer_code"],
                "field_qty": "",
                "delivery_qty": d["delivery_qty"],
                "remark": _join_remarks(d["remark"], "现场下单图未见此款"),
                "source_image": None,
                "bbox": None,
                "crop_image": None,
            }
        )
    return merged


def parse_quantity_spec(text: object) -> ParsedQuantity:
    raw = "" if text is None else str(text).strip()
    if not raw:
        return ParsedQuantity(None, None, "", "")
    m = _SIMPLE_QTY_RE.match(raw)
    if m:
        return ParsedQuantity(
            cartons=int(m.group(1)),
            packing_qty=int(m.group(2)),
            unit=normalize_unit_alias(m.group(3)),
            raw=raw,
        )
    lm = _LOOSE_QTY_RE.match(raw)
    if lm:
        qty = int(lm.group(1))
        if qty > 0:
            return ParsedQuantity(
                cartons=None,
                packing_qty=None,
                unit=normalize_unit_alias(lm.group(2)),
                raw=raw,
                loose_qty=qty,
            )
    return ParsedQuantity(None, None, "", raw)


def compare_quantities(field_qty: object, delivery_qty: object) -> QuantityComparison:
    f = parse_quantity_spec(field_qty)
    d = parse_quantity_spec(delivery_qty)

    if not f.raw and not d.raw:
        return QuantityComparison("CHECK", "待核对", ["缺少数量信息"], True, None, None, "")
    if not f.raw:
        return QuantityComparison("CHECK", "待核对", ["缺少现场定货数量"], True, None, d.total, d.unit)
    if not d.raw:
        return QuantityComparison("CHECK", "待核对", ["缺少出库单实际数量"], True, f.total, None, f.unit)
    if not f.is_valid or not d.is_valid:
        has_split_or_note = any(ch in text for text in (f.raw, d.raw) for ch in ("+", "(", "（"))
        detail = ["含拆箱/备注，需人工核对"] if has_split_or_note else ["数量格式不完整"]
        return QuantityComparison("CHECK", "待核对", detail, True, f.total, d.total, f.unit or d.unit)

    assert f.total is not None and d.total is not None

    if not f.unit or not d.unit:
        return QuantityComparison("CHECK", "待核对", ["缺少单位，需人工核对"], True, f.total, d.total, f.unit or d.unit)
    if f.unit.lower() != d.unit.lower():
        return QuantityComparison(
            "CHECK",
            "待核对",
            [f"单位不一致 ({f.unit} vs {d.unit})"],
            True,
            f.total,
            d.total,
            "",
        )

    unit = d.unit
    total1 = f.total
    total2 = d.total
    dt = total2 - total1

    if f.is_loose or d.is_loose:
        if dt == 0:
            if f.is_loose and d.is_loose:
                return QuantityComparison("MATCH", "一致", [f"散件共 {total2}{unit}"], False, total1, total2, unit)
            return QuantityComparison(
                "CHECK",
                "箱装/散件写法不同",
                [f"总件数一致 ({total2}{unit})"],
                True,
                total1,
                total2,
                unit,
            )
        word = "少发" if dt < 0 else "多发"
        return QuantityComparison(
            "DIFF",
            f"{word} {abs(dt)}{unit}",
            [f"散件总数{word} {abs(dt)}{unit}"],
            True,
            total1,
            total2,
            unit,
        )

    assert f.cartons is not None and f.packing_qty is not None
    assert d.cartons is not None and d.packing_qty is not None
    dc = d.cartons - f.cartons
    dp = d.packing_qty - f.packing_qty

    if dc == 0 and dp == 0:
        return QuantityComparison("MATCH", "一致", [f"共 {total2}{unit}"], False, total1, total2, unit)
    if dc < 0 and dp == 0:
        return QuantityComparison("DIFF", f"少发 {abs(dc)} 箱", [f"少 {abs(dt)}{unit}"], True, total1, total2, unit)
    if dc > 0 and dp == 0:
        return QuantityComparison("DIFF", f"多发 {dc} 箱", [f"多 {dt}{unit}"], True, total1, total2, unit)
    if dc == 0 and dp != 0:
        delta_word = "多" if dt > 0 else "少"
        return QuantityComparison(
            "DIFF",
            "装箱数变化",
            [f"每箱 {f.packing_qty}→{d.packing_qty}{unit}", f"总件数{delta_word} {abs(dt)}{unit}"],
            True,
            total1,
            total2,
            unit,
        )
    if dt == 0:
        return QuantityComparison(
            "CHECK",
            "装箱数变化",
            [f"箱数 {f.cartons}→{d.cartons}箱", f"总件数一致 ({total2}{unit})"],
            True,
            total1,
            total2,
            unit,
        )
    box_label = f"少{abs(dc)}箱" if dc < 0 else f"多{dc}箱"
    total_word = "少发" if dt < 0 else "多发"
    return QuantityComparison(
        "DIFF",
        f"{box_label} · 装箱数变化",
        [f"每箱 {f.packing_qty}→{d.packing_qty}{unit}", f"总件数{total_word} {abs(dt)}{unit}"],
        True,
        total1,
        total2,
        unit,
    )


def extract_outbound_prefill_qty(
    field_qty: str,
    delivery_qty: str,
    remark: str = "",
) -> dict[str, Any]:
    d = parse_quantity_spec(delivery_qty)
    f = parse_quantity_spec(field_qty)

    cartons: int | None = None
    packing_qty: int | None = None
    loose_qty: int | None = None
    source: str | None = None
    raw_text = ""
    is_split_carton = False

    if d.is_loose:
        loose_qty, source, raw_text = d.loose_qty, "delivery", d.raw
    elif d.is_valid:
        cartons, packing_qty, source, raw_text = d.cartons, d.packing_qty, "delivery", d.raw
    elif delivery_qty.strip():
        pairs = _SPLIT_PAIR_RE.findall(delivery_qty)
        if pairs:
            cartons = sum(int(c) for c, _ in pairs)
            first_pack = int(pairs[0][1])
            packing_qty = first_pack if first_pack > 0 else None
            source = "delivery"
            raw_text = delivery_qty.strip()
            is_split_carton = "+" in delivery_qty or len(pairs) > 1

    if source is None:
        if f.is_loose:
            loose_qty, source, raw_text = f.loose_qty, "field", f.raw
        elif f.is_valid:
            cartons, packing_qty, source, raw_text = f.cartons, f.packing_qty, "field", f.raw
        elif field_qty.strip():
            pairs = _SPLIT_PAIR_RE.findall(field_qty)
            if pairs:
                cartons = sum(int(c) for c, _ in pairs)
                first_pack = int(pairs[0][1])
                packing_qty = first_pack if first_pack > 0 else None
                source = "field"
                raw_text = field_qty.strip()
                is_split_carton = "+" in field_qty or len(pairs) > 1

    combined_text = f"{field_qty} {delivery_qty} {remark}"
    is_clearance = bool(is_split_carton or _CLEARANCE_RE.search(combined_text))
    return {
        "cartons": cartons,
        "packing_qty": packing_qty,
        "loose_qty": loose_qty,
        "source": source,
        "is_clearance": is_clearance,
        "is_split_carton": is_split_carton,
        "raw_text": raw_text,
    }


def _extract_target_packings(field_qty: str, delivery_qty: str) -> set[int]:
    targets: set[int] = set()
    for raw in (field_qty, delivery_qty):
        parsed = parse_quantity_spec(raw)
        if parsed.packing_qty and parsed.packing_qty > 0:
            targets.add(parsed.packing_qty)
        elif raw:
            for _, pack_str in _SPLIT_PAIR_RE.findall(raw):
                val = int(pack_str)
                if val > 0:
                    targets.add(val)
    return targets


def _parse_int_remark(remark: object) -> int | None:
    if remark is None:
        return None
    s = str(remark).strip()
    if s.isdigit():
        val = int(s)
        return val if val > 0 else None
    return None


def _annotate_candidates_packing(
    candidates: list[dict[str, Any]],
    field_qty: str,
    delivery_qty: str,
) -> list[dict[str, Any]]:
    targets = _extract_target_packings(field_qty, delivery_qty)
    annotated: list[dict[str, Any]] = []
    for cand in candidates:
        prods_out: list[dict[str, Any]] = []
        cand_match = False
        for prod in cand.get("products", []):
            pack_qtys = [
                int(pk["packing_qty"])
                for pk in prod.get("packagings", [])
                if pk.get("stock_unit_type", "carton") == "carton" and pk.get("packing_qty") is not None
            ]
            remark_qty = _parse_int_remark(prod.get("remark"))
            source: str | None = None
            if targets and any(q in targets for q in pack_qtys):
                source = "packaging"
            elif targets and remark_qty is not None and remark_qty in targets:
                source = "remark"
            p_match = source is not None
            if p_match:
                cand_match = True
            prods_out.append({**prod, "packing_match": p_match, "packing_match_source": source})
        annotated.append({**cand, "packing_match": cand_match, "products": prods_out})
    return annotated


def _pick_suggested_code(active_candidates: list[dict[str, Any]]) -> str:
    if not active_candidates:
        return ""
    top1 = active_candidates[0]
    top1_sim = float(top1.get("similarity") or 0.0)
    if top1_sim < 0.75:
        return ""
    prods = top1.get("products", [])
    for prod in prods:
        if prod.get("packing_match"):
            return str(prod["product_code"])
    if top1_sim >= 0.85:
        tied_matches: list[str] = []
        for cand in active_candidates:
            if top1_sim - float(cand.get("similarity") or 0.0) <= 0.03:
                for prod in cand.get("products", []):
                    if prod.get("packing_match"):
                        tied_matches.append(str(prod["product_code"]))
        if len(tied_matches) == 1:
            return tied_matches[0]
    if prods:
        return str(prods[0]["product_code"])
    return ""


def _find_product_in_candidates(item: dict[str, Any], formal_code: str) -> dict[str, Any] | None:
    if not formal_code:
        return None
    for bucket in (item.get("active_candidates") or [], item.get("inactive_candidates") or []):
        for cand in bucket:
            for prod in cand.get("products", []):
                if prod.get("product_code") == formal_code:
                    return prod
    return None


def _lookup_live_product_by_code(db: Session, formal_code: str) -> dict[str, Any] | None:
    code = formal_code.strip()
    if not code:
        return None
    product = db.scalar(
        select(Product)
        .options(selectinload(Product.packagings), joinedload(Product.warehouse))
        .where(Product.product_code == code)
    )
    if product is None:
        return None
    return ai_vectors.serialize_candidate_product(product, ai_vectors._category_paths_map(db))


class VisualOutboundService:
    """Ephemeral session-based visual order parsing and candidate review service."""

    def __init__(
        self,
        settings: Settings,
        *,
        vector_manager: ai_vectors.VectorIndexManager,
        vl_fn: Callable[[str, Path], dict[str, Any]] | None = None,
        embed_fn: Callable[[bytes], object] | None = None,
        http_transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.settings = settings
        self.vector_manager = vector_manager
        self.work_dir = settings.ai_outbound_work_dir.resolve()
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.vl_fn = vl_fn
        self.embed_fn = embed_fn
        self.http_transport = http_transport
        self._locks_guard = threading.Lock()
        self._task_locks: dict[str, threading.Lock] = {}

    def _get_task_lock(self, task_id: str) -> threading.Lock:
        with self._locks_guard:
            lock = self._task_locks.get(task_id)
            if lock is None:
                lock = threading.Lock()
                self._task_locks[task_id] = lock
            return lock

    def _task_dir(self, task_id: str) -> Path:
        if not TASK_ID_RE.match(task_id):
            raise DomainError("任务编号无效。", status_code=404)
        target = (self.work_dir / task_id).resolve()
        if target.parent != self.work_dir or not target.is_dir():
            raise DomainError("识图任务不存在或已过期。", status_code=404)
        return target

    def resolve_task_file(self, task_id: str, rel_path: str) -> Path:
        task_dir = self._task_dir(task_id)
        candidate = (task_dir / rel_path).resolve()
        if not candidate.is_relative_to(task_dir) or not candidate.is_file():
            raise DomainError("任务文件不存在。", status_code=404)
        return candidate

    def _read_session(self, task_id: str) -> dict[str, Any]:
        session_path = self._task_dir(task_id) / "session.json"
        if not session_path.is_file():
            raise DomainError("识图任务状态文件丢失。", status_code=404)
        return json.loads(session_path.read_text(encoding="utf-8"))

    def _write_session(self, task_id: str, session: dict[str, Any]) -> dict[str, Any]:
        session["updated_at"] = _utc_now_iso()
        _atomic_write_json(self._task_dir(task_id) / "session.json", session)
        return session

    def cleanup_expired_tasks(self, *, now_ts: float | None = None) -> list[str]:
        ttl_days = self.settings.ai_outbound_ttl_days
        if ttl_days <= 0 or not self.work_dir.is_dir():
            return []
        cutoff = (now_ts if now_ts is not None else time.time()) - ttl_days * 86400.0
        removed: list[str] = []
        for entry in self.work_dir.iterdir():
            if not entry.is_dir() or not entry.name.startswith("task_"):
                continue
            session_file = entry / "session.json"
            if not session_file.is_file():
                continue
            try:
                if session_file.stat().st_mtime < cutoff:
                    shutil.rmtree(entry, ignore_errors=True)
                    removed.append(entry.name)
            except OSError:
                continue
        return removed

    def create_task(
        self,
        *,
        customer_name: str,
        delivery_no: str,
        field_files: list[tuple[str, bytes]],
        delivery_files: list[tuple[str, bytes]],
    ) -> dict[str, Any]:
        if not field_files:
            raise DomainError("请至少上传 1 张【现场拍摄商品下单图】。", status_code=400)
        self.cleanup_expired_tasks()

        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        task_id = f"task_{stamp}_{uuid.uuid4().hex[:6]}"
        task_dir = (self.work_dir / task_id).resolve()
        (task_dir / "originals" / "field").mkdir(parents=True, exist_ok=True)
        (task_dir / "originals" / "delivery").mkdir(parents=True, exist_ok=True)
        (task_dir / "crops").mkdir(parents=True, exist_ok=True)

        field_meta: list[dict[str, Any]] = []
        for idx, (fname, raw_bytes) in enumerate(field_files, start=1):
            rel = f"originals/field/{idx:03d}.jpg"
            w, h = save_normalized_original(raw_bytes, task_dir / rel)
            field_meta.append({"rel_path": rel, "original_name": fname, "width": w, "height": h})

        delivery_meta: list[dict[str, Any]] = []
        for idx, (fname, raw_bytes) in enumerate(delivery_files, start=1):
            rel = f"originals/delivery/{idx:03d}.jpg"
            w, h = save_normalized_original(raw_bytes, task_dir / rel)
            delivery_meta.append({"rel_path": rel, "original_name": fname, "width": w, "height": h})

        now_iso = _utc_now_iso()
        session = {
            "task_id": task_id,
            "status": "queued",
            "progress_percent": 0,
            "progress_message": "任务已创建，等待开始识图解析...",
            "error_message": None,
            "customer_name": (customer_name or "").strip(),
            "delivery_no": (delivery_no or "").strip(),
            "created_at": now_iso,
            "updated_at": now_iso,
            "field_images": field_meta,
            "delivery_images": delivery_meta,
            "commit_record": None,
            "items": [],
        }
        _atomic_write_json(task_dir / "session.json", session)
        return session

    def get_task(self, task_id: str) -> dict[str, Any]:
        with self._get_task_lock(task_id):
            return self._read_session(task_id)

    def _parse_field_order(self, image_path: Path, transport: httpx.BaseTransport | None) -> dict[str, Any]:
        if self.vl_fn is not None:
            raw = self.vl_fn("field", image_path)
            with Image.open(image_path) as img:
                width, height = img.size
        else:
            jpeg_bytes, width, height = prepare_vl_jpeg(image_path)
            raw = request_vl_json(
                jpeg_bytes,
                FIELD_ORDER_PROMPT,
                settings=self.settings,
                transport=transport,
            )

        raw_items = raw.get("items")
        if not isinstance(raw_items, list):
            raw_items = []
        parsed: list[dict[str, Any]] = []
        for idx, entry in enumerate(raw_items, start=1):
            if not isinstance(entry, dict):
                continue
            code = str(entry.get("customer_code") or "").strip() or f"UNKNOWN_{idx}"
            field_qty = str(entry.get("field_qty") or "").strip()
            remark = str(entry.get("remark") or "").strip()
            normed = normalize_bbox(entry.get("bbox"), width, height)
            parsed.append(
                {
                    "customer_code": code,
                    "field_qty": field_qty,
                    "remark": remark,
                    "bbox": normed[0] if normed else None,
                }
            )
        return {"image_width": width, "image_height": height, "items": _merge_same_photo_items(parsed)}

    def _parse_delivery_sheet(self, image_path: Path, transport: httpx.BaseTransport | None) -> dict[str, Any]:
        if self.vl_fn is not None:
            raw = self.vl_fn("delivery", image_path)
        else:
            jpeg_bytes, _, _ = prepare_vl_jpeg(image_path)
            raw = request_vl_json(
                jpeg_bytes,
                DELIVERY_SHEET_PROMPT,
                settings=self.settings,
                transport=transport,
            )

        raw_items = raw.get("items")
        if not isinstance(raw_items, list):
            raw_items = []
        parsed: list[dict[str, Any]] = []
        for entry in raw_items:
            if not isinstance(entry, dict):
                continue
            code = str(entry.get("customer_code") or "").strip()
            delivery_qty = str(entry.get("delivery_qty") or "").strip()
            remark = str(entry.get("remark") or "").strip()
            if not code and not delivery_qty and not remark:
                continue
            parsed.append(
                {
                    "customer_code": code or "UNKNOWN",
                    "delivery_qty": delivery_qty,
                    "remark": remark,
                }
            )
        return {
            "customer_name": str(raw.get("customer_name") or "").strip(),
            "delivery_no": str(raw.get("delivery_no") or "").strip(),
            "items": parsed,
        }

    def _search_crop(
        self,
        db: Session,
        crop_abs_path: Path,
        *,
        field_qty: str,
        delivery_qty: str,
        transport: httpx.BaseTransport | None,
    ) -> dict[str, Any]:
        prep_bytes = ai_vectors.prepare_embed_image(crop_abs_path.read_bytes())
        if self.embed_fn is not None:
            q_vec = ai_vectors.normalize_vector(self.embed_fn(prep_bytes))
        else:
            q_vec = ai_vectors.request_embedding(
                prep_bytes,
                settings=self.settings,
                transport=transport,
            )

        active_raw, inactive_raw = self.vector_manager.search_both(
            db,
            q_vec,
            top_k=ai_vectors.DEFAULT_TOP_K,
        )
        active_cands = _annotate_candidates_packing(active_raw, field_qty, delivery_qty)
        inactive_cands = _annotate_candidates_packing(inactive_raw, field_qty, delivery_qty)
        review_status, reasons = ai_vectors.evaluate_uncertainty(active_cands)
        return {
            "review_status": review_status,
            "uncertainty_reasons": reasons,
            "active_candidates": active_cands,
            "inactive_candidates": inactive_cands,
            "suggested_code": _pick_suggested_code(active_cands),
        }

    def run_task_pipeline(
        self,
        task_id: str,
        session_factory: sessionmaker[Session],
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> dict[str, Any]:
        task_dir = self._task_dir(task_id)
        resolved_transport = transport if transport is not None else self.http_transport
        try:
            with self._get_task_lock(task_id):
                session = self._read_session(task_id)
                field_images = list(session["field_images"])
                delivery_images = list(session["delivery_images"])
                detected_customer_name = str(session.get("customer_name") or "").strip()
                detected_delivery_no = str(session.get("delivery_no") or "").strip()
                field_count = max(len(field_images), 1)
                delivery_count = len(delivery_images)
                field_end = 45 if delivery_count > 0 else 60
                session["status"] = "parsing_field"
                session["progress_percent"] = 2
                session["progress_message"] = f"正在识别现场下单图（共 {field_count} 张）..."
                self._write_session(task_id, session)

            parsed_field_items: list[dict[str, Any]] = []
            crop_seq = 0
            unknown_seq = 0
            for idx_img, img_meta in enumerate(field_images, start=1):
                with self._get_task_lock(task_id):
                    session = self._read_session(task_id)
                    session["progress_message"] = (
                        f"正在识别现场下单图（第 {idx_img} / {field_count} 张）..."
                    )
                    self._write_session(task_id, session)

                img_rel = img_meta["rel_path"]
                img_abs = task_dir / img_rel
                vl_res = self._parse_field_order(img_abs, resolved_transport)
                detected = vl_res.get("items") or []
                if not detected:
                    crop_seq += 1
                    crop_rel = f"crops/{crop_seq:03d}_manual.jpg"
                    crop_image_norm(img_abs, [0, 0, 1000, 1000], task_dir / crop_rel, pad_ratio=0.0)
                    parsed_field_items.append(
                        {
                            "customer_code": f"待识别_{crop_seq}",
                            "field_qty": "",
                            "remark": "未自动检测到商品框，请拉框重裁",
                            "source_image": img_rel,
                            "bbox": [0, 0, 1000, 1000],
                            "crop_image": crop_rel,
                        }
                    )
                else:
                    w, h = img_meta["width"], img_meta["height"]
                    for entry in detected:
                        crop_seq += 1
                        raw_code = str(entry.get("customer_code") or "").strip()
                        if _is_unknown_code(raw_code):
                            unknown_seq += 1
                            cust_code = f"UNKNOWN_{unknown_seq}"
                        else:
                            cust_code = raw_code
                        normed = normalize_bbox(entry.get("bbox"), w, h)
                        bbox_norm = normed[0] if normed else [0, 0, 1000, 1000]
                        remark = str(entry.get("remark") or "").strip()
                        if normed is None:
                            remark = f"{remark}; 框选坐标无效，请拉框重裁".lstrip("; ")
                        crop_rel = f"crops/{crop_seq:03d}_{_safe_slug(cust_code)}.jpg"
                        crop_image_norm(img_abs, bbox_norm, task_dir / crop_rel)
                        parsed_field_items.append(
                            {
                                "customer_code": cust_code,
                                "field_qty": str(entry.get("field_qty") or "").strip(),
                                "remark": remark,
                                "source_image": img_rel,
                                "bbox": bbox_norm,
                                "crop_image": crop_rel,
                            }
                        )

                with self._get_task_lock(task_id):
                    session = self._read_session(task_id)
                    session["progress_percent"] = int(round(idx_img / field_count * field_end))
                    self._write_session(task_id, session)

            parsed_delivery_items: list[dict[str, Any]] = []
            if delivery_images:
                with self._get_task_lock(task_id):
                    session = self._read_session(task_id)
                    session["status"] = "parsing_delivery"
                    session["progress_percent"] = 46
                    session["progress_message"] = f"正在识别仓管出库单（共 {delivery_count} 张）..."
                    self._write_session(task_id, session)

                for idx_del, img_meta in enumerate(delivery_images, start=1):
                    with self._get_task_lock(task_id):
                        session = self._read_session(task_id)
                        session["progress_message"] = (
                            f"正在识别仓管出库单（第 {idx_del} / {delivery_count} 张）..."
                        )
                        self._write_session(task_id, session)

                    img_abs = task_dir / img_meta["rel_path"]
                    del_res = self._parse_delivery_sheet(img_abs, resolved_transport)
                    if not detected_customer_name and del_res.get("customer_name"):
                        detected_customer_name = str(del_res["customer_name"]).strip()
                    if not detected_delivery_no and del_res.get("delivery_no"):
                        detected_delivery_no = str(del_res["delivery_no"]).strip()
                    for entry in del_res.get("items") or []:
                        parsed_delivery_items.append(entry)

                    with self._get_task_lock(task_id):
                        session = self._read_session(task_id)
                        session["progress_percent"] = 45 + int(round(idx_del / delivery_count * 15))
                        self._write_session(task_id, session)

            merged_rows = merge_field_and_delivery(parsed_field_items, parsed_delivery_items)
            total_merged = max(len(merged_rows), 1)
            with self._get_task_lock(task_id):
                session["status"] = "searching"
                session["progress_percent"] = 62
                session["progress_message"] = f"正在比对商品主图向量库（共 {len(merged_rows)} 项）..."
                self._write_session(task_id, session)

            items_out: list[dict[str, Any]] = []
            with session_factory() as db:
                for idx, row in enumerate(merged_rows, start=1):
                    with self._get_task_lock(task_id):
                        session = self._read_session(task_id)
                        session["progress_percent"] = 60 + int(round(idx / total_merged * 38))
                        session["progress_message"] = (
                            f"正在比对商品主图向量库（第 {idx} / {len(merged_rows)} 项）..."
                        )
                        self._write_session(task_id, session)

                    item_id = f"item_{idx:03d}"
                    crop_rel = row.get("crop_image")
                    field_qty = row["field_qty"]
                    delivery_qty = row["delivery_qty"]
                    comp = asdict(compare_quantities(field_qty, delivery_qty))
                    prefill_qty = extract_outbound_prefill_qty(field_qty, delivery_qty, row["remark"])

                    if crop_rel:
                        try:
                            search_info = self._search_crop(
                                db,
                                task_dir / crop_rel,
                                field_qty=field_qty,
                                delivery_qty=delivery_qty,
                                transport=resolved_transport,
                            )
                        except Exception as exc:
                            err_txt = str(exc.detail) if isinstance(exc, DomainError) else str(exc)
                            err_txt = _sanitize_text(err_txt, self.settings.ai_api_key, max_len=160)
                            search_info = {
                                "review_status": "QUERY_FAILED",
                                "uncertainty_reasons": [f"检索失败：{err_txt or type(exc).__name__}"],
                                "active_candidates": [],
                                "inactive_candidates": [],
                                "suggested_code": "",
                            }
                    else:
                        search_info = {
                            "review_status": "UNCERTAIN_MANUAL_CHECK",
                            "uncertainty_reasons": ["仅出库单出现，无现场裁图，请手动查库或补裁"],
                            "active_candidates": [],
                            "inactive_candidates": [],
                            "suggested_code": "",
                        }

                    items_out.append(
                        {
                            "item_id": item_id,
                            "item_index": idx,
                            "customer_code": row["customer_code"],
                            "formal_code": "",
                            "match_confirmed": False,
                            "selected_product": None,
                            "suggested_code": search_info["suggested_code"],
                            "field_qty": field_qty,
                            "delivery_qty": delivery_qty,
                            "prefill_qty": prefill_qty,
                            "carton_dimensions": parse_carton_dimensions(row["remark"]),
                            "remark": row["remark"],
                            "source_image": row["source_image"],
                            "bbox": row["bbox"],
                            "crop_image": crop_rel,
                            "crop_version": 1 if crop_rel else 0,
                            "review_status": search_info["review_status"],
                            "uncertainty_reasons": search_info["uncertainty_reasons"],
                            "active_candidates": search_info["active_candidates"],
                            "inactive_candidates": search_info["inactive_candidates"],
                            "comparison": comp,
                        }
                    )

            with self._get_task_lock(task_id):
                latest = self._read_session(task_id)
                latest["customer_name"] = latest.get("customer_name") or detected_customer_name
                latest["delivery_no"] = latest.get("delivery_no") or detected_delivery_no
                latest["items"] = items_out
                latest["status"] = "ready"
                latest["progress_percent"] = 100
                latest["progress_message"] = f"识图与检索完成，共 {len(items_out)} 项商品"
                latest["error_message"] = None
                return self._write_session(task_id, latest)
        except Exception as exc:
            err_msg = str(exc.detail) if isinstance(exc, DomainError) else str(exc)
            err_msg = _sanitize_text(err_msg, self.settings.ai_api_key, max_len=260)
            with self._get_task_lock(task_id):
                session = self._read_session(task_id)
                session["status"] = "error"
                session["progress_message"] = "识图处理失败"
                session["error_message"] = err_msg or type(exc).__name__
                return self._write_session(task_id, session)

    @staticmethod
    def _ensure_not_committed(session: dict[str, Any]) -> None:
        if session.get("commit_record"):
            raise DomainError(
                "该识图任务已完成出库，不能再修改；如需再次出库请新建识图任务。",
                status_code=409,
            )

    def mark_task_committed(
        self,
        task_id: str,
        *,
        movement_count: int,
        total_cartons: int,
        total_loose_qty: int = 0,
    ) -> None:
        if not TASK_ID_RE.match(task_id):
            return
        target = (self.work_dir / task_id).resolve()
        if target.parent != self.work_dir or not (target / "session.json").is_file():
            return
        with self._get_task_lock(task_id):
            session_path = target / "session.json"
            if not session_path.is_file():
                return
            session = self._read_session(task_id)
            if session.get("commit_record"):
                return
            session["commit_record"] = {
                "committed_at": _utc_now_iso(),
                "movement_count": movement_count,
                "total_cartons": total_cartons,
                "total_loose_qty": total_loose_qty,
            }
            self._write_session(task_id, session)

    def update_item(
        self,
        task_id: str,
        item_id: str,
        patch: dict[str, Any],
        db: Session,
    ) -> dict[str, Any]:
        with self._get_task_lock(task_id):
            session = self._read_session(task_id)
            self._ensure_not_committed(session)
            target = next((it for it in session["items"] if it["item_id"] == item_id), None)
            if target is None:
                raise DomainError(f"商品行 {item_id} 不存在。", status_code=404)

            for key in ("customer_code", "formal_code", "field_qty", "delivery_qty", "remark"):
                if key in patch and patch[key] is not None:
                    target[key] = str(patch[key]).strip()

            if "match_confirmed" in patch and patch["match_confirmed"] is not None:
                target["match_confirmed"] = bool(patch["match_confirmed"])
            elif "formal_code" in patch:
                target["match_confirmed"] = bool(target["formal_code"])

            formal_code = str(target.get("formal_code") or "").strip()
            if formal_code:
                matched = _find_product_in_candidates(target, formal_code)
                if matched is None:
                    matched = _lookup_live_product_by_code(db, formal_code)
                if matched is None:
                    raise DomainError(f"系统货号「{formal_code}」不存在，请核对后输入。", status_code=404)
                target["selected_product"] = matched
            else:
                target["selected_product"] = None
                target["match_confirmed"] = False

            target["comparison"] = asdict(compare_quantities(target["field_qty"], target["delivery_qty"]))
            target["prefill_qty"] = extract_outbound_prefill_qty(
                target["field_qty"],
                target["delivery_qty"],
                target.get("remark", ""),
            )
            target["carton_dimensions"] = parse_carton_dimensions(target.get("remark", ""))
            target["active_candidates"] = _annotate_candidates_packing(
                target.get("active_candidates", []), target["field_qty"], target["delivery_qty"]
            )
            target["inactive_candidates"] = _annotate_candidates_packing(
                target.get("inactive_candidates", []), target["field_qty"], target["delivery_qty"]
            )
            target["suggested_code"] = _pick_suggested_code(target["active_candidates"])
            return self._write_session(task_id, session)

    def recrop_and_search(
        self,
        task_id: str,
        item_id: str,
        *,
        source_image_rel: str,
        bbox_norm_1000: list[float | int],
        db: Session,
        transport: httpx.BaseTransport | None = None,
    ) -> dict[str, Any]:
        task_dir = self._task_dir(task_id)
        src_abs = self.resolve_task_file(task_id, source_image_rel)
        if not src_abs.is_relative_to((task_dir / "originals").resolve()):
            raise DomainError("重裁源图必须属于当前任务的原图目录。", status_code=400)

        resolved_transport = transport if transport is not None else self.http_transport
        with self._get_task_lock(task_id):
            session = self._read_session(task_id)
            self._ensure_not_committed(session)
            target = next((it for it in session["items"] if it["item_id"] == item_id), None)
            if target is None:
                raise DomainError(f"商品行 {item_id} 不存在。", status_code=404)

            next_ver = int(target.get("crop_version", 0)) + 1
            crop_rel = f"crops/{item_id}_v{next_ver}.jpg"
            crop_abs = task_dir / crop_rel
            crop_image_norm(src_abs, bbox_norm_1000, crop_abs)

            search_info = self._search_crop(
                db,
                crop_abs,
                field_qty=target["field_qty"],
                delivery_qty=target["delivery_qty"],
                transport=resolved_transport,
            )
            target["source_image"] = source_image_rel
            target["bbox"] = [int(round(float(v))) for v in bbox_norm_1000]
            target["crop_image"] = crop_rel
            target["crop_version"] = next_ver
            target["formal_code"] = ""
            target["match_confirmed"] = False
            target["selected_product"] = None
            target["review_status"] = search_info["review_status"]
            target["uncertainty_reasons"] = search_info["uncertainty_reasons"]
            target["active_candidates"] = search_info["active_candidates"]
            target["inactive_candidates"] = search_info["inactive_candidates"]
            target["suggested_code"] = search_info["suggested_code"]
            return self._write_session(task_id, session)

    def add_item(
        self,
        task_id: str,
        *,
        customer_code: str,
        field_qty: str = "",
        delivery_qty: str = "",
        remark: str = "",
        source_image_rel: str | None = None,
        bbox_norm_1000: list[float | int] | None = None,
        db: Session,
        transport: httpx.BaseTransport | None = None,
    ) -> dict[str, Any]:
        task_dir = self._task_dir(task_id)
        crop_rel: str | None = None
        search_info: dict[str, Any] = {
            "review_status": "UNCERTAIN_MANUAL_CHECK",
            "uncertainty_reasons": ["新增商品行，请选定或填写系统货号"],
            "active_candidates": [],
            "inactive_candidates": [],
            "suggested_code": "",
        }

        src_abs: Path | None = None
        if source_image_rel and bbox_norm_1000:
            src_abs = self.resolve_task_file(task_id, source_image_rel)
            if not src_abs.is_relative_to((task_dir / "originals").resolve()):
                raise DomainError("框选源图必须属于当前任务的原图目录。", status_code=400)

        resolved_transport = transport if transport is not None else self.http_transport
        with self._get_task_lock(task_id):
            session = self._read_session(task_id)
            self._ensure_not_committed(session)
            next_idx = max((int(it["item_index"]) for it in session["items"]), default=0) + 1
            item_id = f"item_{uuid.uuid4().hex[:6]}"

            norm_field = normalize_qty_text(field_qty)
            norm_deliv = normalize_qty_text(delivery_qty)
            if src_abs is not None and bbox_norm_1000 is not None:
                crop_rel = f"crops/{item_id}_v1.jpg"
                crop_abs = task_dir / crop_rel
                crop_image_norm(src_abs, bbox_norm_1000, crop_abs)
                search_info = self._search_crop(
                    db,
                    crop_abs,
                    field_qty=norm_field,
                    delivery_qty=norm_deliv,
                    transport=resolved_transport,
                )

            session["items"].append(
                {
                    "item_id": item_id,
                    "item_index": next_idx,
                    "customer_code": customer_code.strip() or f"MANUAL_{next_idx}",
                    "formal_code": "",
                    "match_confirmed": False,
                    "selected_product": None,
                    "suggested_code": search_info["suggested_code"],
                    "field_qty": norm_field,
                    "delivery_qty": norm_deliv,
                    "prefill_qty": extract_outbound_prefill_qty(norm_field, norm_deliv, remark),
                    "carton_dimensions": parse_carton_dimensions(remark),
                    "remark": remark.strip(),
                    "source_image": source_image_rel,
                    "bbox": [int(round(float(v))) for v in bbox_norm_1000] if bbox_norm_1000 else None,
                    "crop_image": crop_rel,
                    "crop_version": 1 if crop_rel else 0,
                    "review_status": search_info["review_status"],
                    "uncertainty_reasons": search_info["uncertainty_reasons"],
                    "active_candidates": search_info["active_candidates"],
                    "inactive_candidates": search_info["inactive_candidates"],
                    "comparison": asdict(compare_quantities(norm_field, norm_deliv)),
                }
            )
            return self._write_session(task_id, session)

    def delete_item(self, task_id: str, item_id: str) -> dict[str, Any]:
        with self._get_task_lock(task_id):
            session = self._read_session(task_id)
            self._ensure_not_committed(session)
            before = len(session["items"])
            session["items"] = [it for it in session["items"] if it["item_id"] != item_id]
            if len(session["items"]) == before:
                raise DomainError(f"商品行 {item_id} 不存在。", status_code=404)
            return self._write_session(task_id, session)
