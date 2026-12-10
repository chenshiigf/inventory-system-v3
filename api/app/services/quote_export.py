"""Build in-memory domestic and overseas customer quote Excel workbooks."""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from io import BytesIO
from pathlib import Path, PurePosixPath
from typing import Sequence

from openpyxl import Workbook
from openpyxl.drawing.image import Image as ExcelImage
from openpyxl.drawing.spreadsheet_drawing import AnchorMarker, TwoCellAnchor
from openpyxl.formatting.rule import FormulaRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Protection, Side
from openpyxl.utils.units import pixels_to_EMU, points_to_pixels
from openpyxl.worksheet.datavalidation import DataValidation
from PIL import Image, ImageOps, UnidentifiedImageError

from app.models import Product


XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_BODY_FONT = Font(name="SimSun", size=12, color="1F2937")
_HEADER_FONT = Font(name="SimSun", size=12, bold=True, color="FFFFFF")
_TITLE_FONT = Font(name="SimSun", size=16, bold=True, color="1F3F68")
_META_FONT = Font(name="SimSun", size=12, color="4B5563")
_HEADER_FILL = PatternFill(fill_type="solid", fgColor="315A85")
_INPUT_FILL = PatternFill(fill_type="solid", fgColor="E6F2FF")
_WARNING_FILL = PatternFill(bgColor="FFFFC7CE")
_PENDING_FILL = PatternFill(fill_type="solid", fgColor="FFF2CC")
_BORDER_SIDE = Side(style="thin", color="D9E2F0")
_CELL_BORDER = Border(
    left=_BORDER_SIDE,
    right=_BORDER_SIDE,
    top=_BORDER_SIDE,
    bottom=_BORDER_SIDE,
)
_IMAGE_COLUMN_WIDTH = 18
_ROW_HEIGHT = 60
_IMAGE_PADDING = 4
_IMAGE_CELL = (_IMAGE_COLUMN_WIDTH * 7 + 6, points_to_pixels(_ROW_HEIGHT))
_INVALID_FILENAME_CHARS = re.compile(r'[\\/:*?"<>|]')


def build_quote_filename(
    customer_name: str | None,
    quote_date: date,
    *,
    title: str = "报价单",
) -> str:
    normalized_name = _INVALID_FILENAME_CHARS.sub("_", (customer_name or "").strip())
    normalized_name = re.sub(r"\s+", " ", normalized_name).strip()
    name_part = f"_{normalized_name}" if normalized_name else ""
    return f"{title}{name_part}_{quote_date.isoformat()}.xlsx"


def sanitize_excel_text(value: str | None) -> str | None:
    """Escape leading formula characters so user-controlled strings remain plain text."""
    if value is None or value == "":
        return value

    first_effective = next(
        (
            character
            for character in value
            if not character.isspace() and ord(character) >= 0x20 and character != "\ufeff"
        ),
        "",
    )
    if first_effective in {"=", "+", "-", "@"}:
        return f"'{value}"
    return value


def build_domestic_quote_workbook(
    products: Sequence[Product],
    *,
    customer_name: str | None,
    quote_date: date,
    image_root: Path,
) -> BytesIO:
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.title = "报价单"
    worksheet.sheet_view.showGridLines = False
    worksheet.freeze_panes = "A5"

    worksheet.merge_cells("A1:J1")
    title_cell = worksheet["A1"]
    title_cell.value = "商品报价单"
    title_cell.font = _TITLE_FONT
    title_cell.alignment = Alignment(horizontal="center", vertical="center")
    worksheet.row_dimensions[1].height = 30

    worksheet.merge_cells("A2:D2")
    worksheet.merge_cells("H2:J2")
    customer_cell = worksheet["A2"]
    safe_customer_name = sanitize_excel_text(customer_name)
    customer_cell.value = f"客户名称：{safe_customer_name or ''}"
    customer_cell.font = _META_FONT
    customer_cell.alignment = Alignment(vertical="center")
    date_cell = worksheet["H2"]
    date_cell.value = f"报价日期：{quote_date.isoformat()}"
    date_cell.font = _META_FONT
    date_cell.alignment = Alignment(horizontal="right", vertical="center")
    worksheet.row_dimensions[2].height = 23

    rows = list(_quote_rows(products, image_root))
    has_loose = any(unit_type == "loose" for _, unit_type, _, _, _, _ in rows)

    headers = [
        "序号",
        "图片",
        "商品编号",
        "尺寸",
        "装箱数",
        "单位",
        "单价（RMB）",
        "当前库存" if has_loose else "当前库存（箱）",
        "外箱尺寸（cm）",
        "备注",
    ]
    _write_headers(worksheet, 4, headers)

    widths = [7, _IMAGE_COLUMN_WIDTH, 16, 20, 18, 10, 16, 18, 18, 32]
    for column, width in zip("ABCDEFGHIJ", widths, strict=True):
        worksheet.column_dimensions[column].width = width

    row_number = 4
    for row_number, (
        product,
        stock_unit_type,
        packing_qty,
        stock,
        carton_size_text,
        image_bytes,
    ) in enumerate(rows, start=5):
        code, size, unit = _product_text(product)
        remark = (
            sanitize_excel_text(product.remark)
            if product.remark and product.remark.strip()
            else None
        )
        if has_loose:
            display_packing: int | str | None = "散件" if stock_unit_type == "loose" else packing_qty
            display_stock: int | str = (
                f"{stock} {unit or 'pcs'}" if stock_unit_type == "loose" else f"{stock} 箱"
            )
        else:
            display_packing = packing_qty
            display_stock = stock
        values = (
            row_number - 4,
            None,
            code,
            size,
            display_packing,
            unit,
            product.price,
            display_stock,
            carton_size_text,
            remark,
        )
        _write_row(worksheet, row_number, values, image_bytes, price_column=7)

    if row_number > 4:
        worksheet.auto_filter.ref = f"A4:J{row_number}"

    return _save_workbook(workbook)


def build_overseas_quote_workbook(
    products: Sequence[Product],
    *,
    customer_name: str | None,
    quote_date: date,
    valid_until: date,
    currency: str,
    exchange_rate: Decimal | None,
    image_root: Path,
    overseas_title: str = "XINMAO HOME CRAFTS — WHOLESALE QUOTATION",
) -> BytesIO:
    workbook = Workbook()
    workbook.calculation.calcMode = "auto"
    workbook.calculation.fullCalcOnLoad = True
    worksheet = workbook.active
    worksheet.title = "Quotation"
    worksheet.sheet_view.showGridLines = False
    worksheet.freeze_panes = "A6"
    worksheet.protection.sheet = True
    worksheet.protection.objects = True
    worksheet.protection.autoFilter = False

    rows = list(_quote_rows(products, image_root))
    has_loose = any(unit_type == "loose" for _, unit_type, _, _, _, _ in rows)

    instruction_text = (
        "Enter whole cartons (or loose qty for Loose rows) and remarks in the blue cells. Red order cells exceed stock or need correction."
        if has_loose
        else "Enter whole cartons (0 or more) and remarks in the blue cells. Red order cells exceed stock or need correction."
    )
    metadata = [
        ("A1:M1", overseas_title),
        ("A2:G2", f"Customer: {sanitize_excel_text(customer_name) or ''}"),
        ("H2:M2", f"Quotation Date: {quote_date.isoformat()}"),
        ("A3:G3", "Stock is a snapshot and subject to final confirmation."),
        ("H3:I3", f"Currency: {currency}"),
        ("J3:M3", f"Valid Until: {valid_until.isoformat()}"),
        ("A4:M4", instruction_text),
    ]
    for cell_range, value in metadata:
        worksheet.merge_cells(cell_range)
        cell = worksheet[cell_range.split(":")[0]]
        cell.value = value
        cell.font = _TITLE_FONT if value == overseas_title else _META_FONT
        cell.alignment = Alignment(horizontal="center" if value == overseas_title else "left", vertical="center")
        worksheet.row_dimensions[cell.row].height = 30 if value == overseas_title else 23

    headers = [
        "No.",
        "Photo",
        "Item No.",
        "Size",
        "Packing Qty",
        "Unit",
        f"Unit Price ({currency})",
        "Stock" if has_loose else "Stock (Ctns)",
        "Order" if has_loose else "Order (Ctns)",
        "Total Qty",
        "Amount",
        "Carton Size (cm)",
        "Remarks",
    ]
    _write_headers(worksheet, 5, headers)
    widths = [9, _IMAGE_COLUMN_WIDTH, 16, 20, 20, 10, 26, 21, 21, 22, 20, 18, 32]
    for column, width in zip("ABCDEFGHIJKLM", widths, strict=True):
        worksheet.column_dimensions[column].width = width

    last_row = 5
    for last_row, (
        product,
        stock_unit_type,
        packing_qty,
        stock,
        carton_size_text,
        image_bytes,
    ) in enumerate(rows, start=6):
        code, size, unit = _product_text(product)
        price = product.price
        if exchange_rate is not None and price is not None:
            price = (price / exchange_rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        is_loose = stock_unit_type == "loose"
        display_packing: int | str | None = "Loose" if is_loose else packing_qty
        values = (
            last_row - 5,
            None,
            code,
            size,
            display_packing,
            unit,
            price,
            stock,
            None,
            None,
            None,
            carton_size_text,
            None,
        )
        _write_row(worksheet, last_row, values, image_bytes, price_column=7)
        _write_order_cells(worksheet, last_row, is_loose=is_loose)

    first_row = 6
    if last_row >= first_row:
        worksheet.auto_filter.ref = f"A5:M{last_row}"
        order_range = f"I{first_row}:I{last_row}"
        validation = DataValidation(type="whole", operator="greaterThanOrEqual", formula1=0, allow_blank=True)
        validation.showErrorMessage = True
        validation.errorTitle = "Invalid order cartons"
        validation.error = "Enter 0 or a positive whole number."
        worksheet.add_data_validation(validation)
        validation.add(order_range)
        worksheet.conditional_formatting.add(
            order_range,
            FormulaRule(formula=['IFERROR(OR(AND(ISNUMBER(I6),I6>H6),J6="Check order"),TRUE)'], fill=_WARNING_FILL),
        )
        _write_order_totals(worksheet, first_row, last_row, has_loose=has_loose)

    return _save_workbook(workbook)


def _write_order_cells(worksheet, row: int, *, is_loose: bool = False) -> None:
    order, packing, price, quantity = f"I{row}", f"E{row}", f"G{row}", f"J{row}"
    for column in ("I", "M"):
        cell = worksheet[f"{column}{row}"]
        cell.fill = _INPUT_FILL
        cell.protection = Protection(locked=False)
    if not is_loose and worksheet[packing].value is None:
        worksheet[packing].fill = _PENDING_FILL
    if worksheet[price].value is None:
        worksheet[price].fill = _PENDING_FILL

    invalid = f'IFERROR(AND({order}<>"",IF(ISNUMBER({order}),OR({order}<0,{order}<>INT({order})),TRUE)),TRUE)'
    if is_loose:
        worksheet[quantity] = f'=IF({invalid},"Check order",IF({order}="","",{order}))'
    else:
        worksheet[quantity] = (
            f'=IF({invalid},"Check order",IF({packing}="","Confirm packing",IF({order}="","",{order}*{packing})))'
        )
    amount = worksheet[f"K{row}"]
    amount.value = f'=IF({price}="","Price pending",IF(ISNUMBER({quantity}),ROUND({quantity}*{price},2),""))'
    amount.number_format = "0.00"


def _write_order_totals(worksheet, first_row: int, last_row: int, *, has_loose: bool = False) -> None:
    unit, order, qty, amount = (f"{column}{first_row}:{column}{last_row}" for column in "FIJK")
    packing_range = f"E{first_row}:E{last_row}"
    invalid = f'COUNTIF({qty},"Check order")>0'
    missing_qty = f'COUNTIFS({order},">0",{qty},"Confirm packing")>0'
    missing_price = f'COUNTIFS({order},">0",{amount},"Price pending")>0'
    unknown_unit = f'COUNTIFS({order},">0",{unit},"")>0'
    mixed_units = f'AND(COUNTIFS({order},">0",{unit},"pcs")>0,COUNTIFS({order},">0",{unit},"set")>0)'
    cartons_sum_expr = (
        f'SUMIF({packing_range},"<>Loose",{order})' if has_loose else f"SUM({order})"
    )
    totals = [
        ("Total Order Cartons", f'=IF({invalid},"Check orders",{cartons_sum_expr})', "0"),
        (
            "Total Quantity",
            (
                f'=IF(OR({invalid},{missing_qty}),"Incomplete order",IF(SUM({order})=0,"",'
                f'IF({unknown_unit},"Unit missing",IF({mixed_units},"Mixed units",SUM({qty})))))'
            ),
            "0",
        ),
        (
            "Total Amount",
            f'=IF(OR({invalid},{missing_qty},{missing_price}),"Incomplete order",SUM({amount}))',
            "0.00",
        ),
    ]
    for row, (label, formula, number_format) in enumerate(totals, start=last_row + 2):
        worksheet.merge_cells(f"H{row}:J{row}")
        worksheet.merge_cells(f"K{row}:M{row}")
        label_cell = worksheet[f"H{row}"]
        label_cell.value = label
        label_cell.font = _META_FONT
        total_cell = worksheet[f"K{row}"]
        total_cell.value = formula
        total_cell.font = _BODY_FONT
        total_cell.number_format = number_format


def _format_decimal_compact(value: Decimal) -> str:
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def _format_carton_size_cm(
    length_cm: Decimal | None,
    width_cm: Decimal | None,
    height_cm: Decimal | None,
) -> str | None:
    if length_cm is None or width_cm is None or height_cm is None:
        return None
    return (
        f"{_format_decimal_compact(length_cm)}×"
        f"{_format_decimal_compact(width_cm)}×"
        f"{_format_decimal_compact(height_cm)}"
    )


def _quote_rows(products: Sequence[Product], image_root: Path):
    for product in products:
        image_bytes = _load_product_image(product, image_root)
        if product.packagings:
            for packing in sorted(product.packagings, key=lambda item: (item.sort_order, item.id)):
                carton_size = (
                    None
                    if packing.stock_unit_type == "loose"
                    else _format_carton_size_cm(
                        packing.carton_length_cm,
                        packing.carton_width_cm,
                        packing.carton_height_cm,
                    )
                )
                yield (
                    product,
                    packing.stock_unit_type,
                    packing.packing_qty,
                    packing.carton_count,
                    carton_size,
                    image_bytes,
                )
        else:
            yield product, "carton", None, product.total_carton_count, None, image_bytes


def _product_text(product: Product) -> tuple[str | None, str | None, str | None]:
    return (
        sanitize_excel_text(product.product_code) or None,
        sanitize_excel_text(product.size) if product.size.strip() else None,
        sanitize_excel_text(product.unit) or None,
    )


def _write_headers(worksheet, row: int, headers: Sequence[str]) -> None:
    for column, header in enumerate(headers, start=1):
        cell = worksheet.cell(row=row, column=column, value=header)
        cell.font = _HEADER_FONT
        cell.fill = _HEADER_FILL
        cell.border = _CELL_BORDER
        cell.alignment = Alignment(horizontal="center", vertical="center")
    worksheet.row_dimensions[row].height = 25


def _write_row(worksheet, row: int, values, image_bytes: bytes | None, *, price_column: int) -> None:
    for column, value in enumerate(values, start=1):
        cell = worksheet.cell(row=row, column=column, value=value)
        if isinstance(value, str):
            cell.data_type = "s"
        cell.font = _BODY_FONT
        cell.border = _CELL_BORDER
        cell.alignment = Alignment(
            horizontal="left" if column in {4, len(values)} else "center",
            vertical="center",
            wrap_text=column in {4, len(values)},
        )
        if column == price_column and value is not None:
            cell.number_format = "0.00"
    worksheet.row_dimensions[row].height = _ROW_HEIGHT
    if image_bytes is not None:
        _add_product_image(worksheet, row, image_bytes)


def _save_workbook(workbook: Workbook) -> BytesIO:
    output = BytesIO()
    workbook.save(output)
    output.seek(0)
    return output


def _load_product_image(product: Product, image_root: Path) -> bytes | None:
    image_path = _resolve_image_path(image_root, product.image_path)
    if image_path is None:
        return None
    try:
        return _read_image_for_excel(image_path)
    except (Image.DecompressionBombError, OSError, UnidentifiedImageError, ValueError):
        return None


def _fit_display_size(width: int, height: int) -> tuple[int, int]:
    cell_width, cell_height = _IMAGE_CELL
    max_width = max(1, cell_width - 2 * _IMAGE_PADDING)
    max_height = max(1, cell_height - 2 * _IMAGE_PADDING)
    if width <= max_width and height <= max_height:
        return max(1, width), max(1, height)
    scale = min(max_width / width, max_height / height)
    return max(1, round(width * scale)), max(1, round(height * scale))


def _add_product_image(worksheet, row_number: int, image_bytes: bytes) -> None:
    excel_image = ExcelImage(BytesIO(image_bytes))
    cell_width, cell_height = _IMAGE_CELL
    display_width, display_height = _fit_display_size(excel_image.width, excel_image.height)
    excel_image.width = display_width
    excel_image.height = display_height
    left = (cell_width - display_width) // 2
    top = (cell_height - display_height) // 2
    excel_image.anchor = TwoCellAnchor(
        editAs="twoCell",
        _from=AnchorMarker(col=1, row=row_number - 1, colOff=pixels_to_EMU(left), rowOff=pixels_to_EMU(top)),
        to=AnchorMarker(
            col=1,
            row=row_number - 1,
            colOff=pixels_to_EMU(left + display_width),
            rowOff=pixels_to_EMU(top + display_height),
        ),
    )
    worksheet.add_image(excel_image)


def _resolve_image_path(image_root: Path, image_path: str | None) -> Path | None:
    if not image_path:
        return None
    normalized = image_path.strip().replace("\\", "/")
    relative_path = PurePosixPath(normalized)
    if (
        not normalized
        or relative_path.is_absolute()
        or ":" in normalized
        or any(part == ".." for part in relative_path.parts)
    ):
        return None
    root = image_root.resolve()
    candidate = (root / Path(*relative_path.parts)).resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        return None
    return candidate


def _read_image_for_excel(image_path: Path) -> bytes:
    with Image.open(image_path) as source:
        oriented = ImageOps.exif_transpose(source)
        oriented.load()
        has_transparency = "A" in oriented.getbands() or "transparency" in oriented.info
        output = BytesIO()
        if has_transparency:
            oriented.convert("RGBA").save(output, format="PNG", optimize=True)
        else:
            # Full-res PNG is ~5x larger and bloats multi-product .xlsx exports; Excel/WPS support JPEG natively.
            oriented.convert("RGB").save(output, format="JPEG", quality=88, optimize=True)
        return output.getvalue()
