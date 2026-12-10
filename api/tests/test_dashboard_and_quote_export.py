"""Tests for dashboard summary and domestic/overseas quote Excel export."""

from __future__ import annotations

from io import BytesIO
import zipfile

from fastapi.testclient import TestClient
from openpyxl import load_workbook
from openpyxl.utils.units import pixels_to_EMU
from PIL import Image

from app.main import create_app


def _png_bytes() -> bytes:
    buf = BytesIO()
    Image.new("RGB", (800, 600), color=(40, 90, 180)).save(buf, format="PNG")
    return buf.getvalue()


def _assert_full_res_cell_image(
    xlsx_bytes: bytes,
    sheet_name: str,
    *,
    expected_pixels: tuple[int, int],
    expected_display: tuple[int, int],
) -> None:
    with zipfile.ZipFile(BytesIO(xlsx_bytes)) as archive:
        media_names = [name for name in archive.namelist() if name.startswith("xl/media/")]
        assert media_names
        for media_name in media_names:
            with Image.open(BytesIO(archive.read(media_name))) as embedded:
                assert embedded.size == expected_pixels

    wb = load_workbook(BytesIO(xlsx_bytes))
    ws = wb[sheet_name]
    anchor = ws._images[0].anchor
    assert anchor.to.colOff - anchor._from.colOff == pixels_to_EMU(expected_display[0])
    assert anchor.to.rowOff - anchor._from.rowOff == pixels_to_EMU(expected_display[1])


def test_dashboard_summary_counts_and_distributions(auth_client: TestClient) -> None:
    wh1 = auth_client.post("/api/warehouses", json={"name": "A仓"}).json()
    wh2 = auth_client.post("/api/warehouses", json={"name": "B仓"}).json()
    root = auth_client.post("/api/categories", json={"name": "家居"}).json()
    child = auth_client.post("/api/categories", json={"name": "杯具", "parent_id": root["id"]}).json()

    p1 = auth_client.post(
        "/api/products",
        json={"category_id": child["id"], "warehouse_id": wh1["id"], "packagings": [{"packing_qty": 12}]},
    ).json()
    p2 = auth_client.post(
        "/api/products",
        json={"category_id": child["id"], "warehouse_id": wh2["id"], "packagings": [{"packing_qty": 24}]},
    ).json()
    p3 = auth_client.post(
        "/api/products",
        json={"category_id": child["id"], "warehouse_id": wh2["id"], "packagings": [{"packing_qty": 10}]},
    ).json()

    auth_client.post(
        f"/api/products/{p1['id']}/stock/in",
        json={"product_packaging_id": p1["packagings"][0]["id"], "quantity": 8},
    )
    auth_client.post(
        f"/api/products/{p3['id']}/stock/in",
        json={"product_packaging_id": p3["packagings"][0]["id"], "quantity": 99},
    )
    auth_client.post(f"/api/products/{p3['id']}/deactivate")

    summary = auth_client.get("/api/dashboard/summary").json()
    assert summary["active_product_count"] == 2
    assert summary["total_carton_count"] == 8
    assert summary["total_loose_qty"] == 0
    assert summary["zero_stock_product_count"] == 1
    assert summary["loose_product_count"] == 0
    assert summary["category_distribution"] == [
        {
            "category_id": root["id"],
            "category_name": "家居",
            "product_count": 2,
            "carton_count": 8,
            "loose_qty": 0,
        }
    ]
    assert summary["warehouse_distribution"] == [
        {"warehouse_id": wh1["id"], "warehouse_name": "A仓", "carton_count": 8, "loose_qty": 0},
        {"warehouse_id": wh2["id"], "warehouse_name": "B仓", "carton_count": 0, "loose_qty": 0},
    ]


def test_domestic_and_overseas_quote_export(settings_factory) -> None:
    settings = settings_factory(quote_overseas_title="CUSTOM STUDIO — QUOTATION")
    app = create_app(settings)
    with TestClient(app) as client:
        client.post("/api/auth/login", json={"username": "admin", "password": "v3-test-password"})
        wh = client.post("/api/warehouses", json={"name": "主仓"}).json()
        root = client.post("/api/categories", json={"name": "摆件"}).json()
        child = client.post("/api/categories", json={"name": "灯具", "parent_id": root["id"]}).json()

        img = client.post(
            "/api/product-images",
            files={"file": ("lamp.png", _png_bytes(), "image/png")},
        ).json()
        p = client.post(
            "/api/products",
            json={
                "category_id": child["id"],
                "warehouse_id": wh["id"],
                "image_path": img["image_path"],
                "size": "=10x20cm",
                "unit": "pcs",
                "price": "14.50",
                "remark": "=SUM(1,2)",
                "packagings": [{"packing_qty": 12}, {"packing_qty": 24}],
            },
        ).json()
        client.post(
            f"/api/products/{p['id']}/stock/in",
            json={"product_packaging_id": p["packagings"][0]["id"], "quantity": 5},
        )

        # Domestic export
        dom_res = client.post(
            "/api/products/batch/export-quote",
            json={
                "product_ids": [p["id"]],
                "customer_name": "=Acme",
                "quote_date": "2026-12-04",
                "template": "domestic",
            },
        )
        assert dom_res.status_code == 200
        dom_wb = load_workbook(BytesIO(dom_res.content))
        dom_ws = dom_wb["报价单"]
        assert dom_ws["A2"].value == "客户名称：'=Acme"
        assert [dom_ws.cell(4, c).value for c in range(1, 11)] == [
            "序号", "图片", "商品编号", "尺寸", "装箱数", "单位", "单价（RMB）", "当前库存（箱）", "外箱尺寸（cm）", "备注"
        ]
        # 2 packagings -> 2 rows (rows 5 and 6)
        assert dom_ws["D5"].value == "'=10x20cm"
        assert dom_ws["E5"].value == 12
        assert dom_ws["H5"].value == 5
        assert dom_ws["E6"].value == 24
        assert dom_ws["H6"].value == 0
        assert dom_ws["I4"].value == "外箱尺寸（cm）"
        assert dom_ws["J5"].value == "'=SUM(1,2)"
        assert len(dom_ws._images) == 2
        _assert_full_res_cell_image(
            dom_res.content,
            "报价单",
            expected_pixels=(800, 600),
            expected_display=(96, 72),
        )

        # Overseas USD export with configurable title
        ovs_res = client.post(
            "/api/products/batch/export-quote",
            json={
                "product_ids": [p["id"]],
                "customer_name": "Global Buyer",
                "quote_date": "2026-12-04",
                "template": "overseas",
                "currency": "USD",
                "exchange_rate": "7.25",
                "validity_days": 14,
            },
        )
        assert ovs_res.status_code == 200
        ovs_wb = load_workbook(BytesIO(ovs_res.content))
        ovs_ws = ovs_wb["Quotation"]
        assert ovs_ws["A1"].value == "CUSTOM STUDIO — QUOTATION"
        assert ovs_ws["J3"].value == "Valid Until: 2026-12-18"
        assert ovs_ws["G6"].value == 2.0  # 14.50 / 7.25 == 2.00
        assert ovs_ws.protection.sheet is True
        assert ovs_ws["I6"].protection.locked is False
        assert ovs_ws["L5"].value == "Carton Size (cm)"
        assert ovs_ws["L6"].protection.locked is True
        assert ovs_ws["M6"].protection.locked is False
        assert ovs_ws["G6"].protection.locked is True
        assert "SUM(I6:I7)" in ovs_ws["K9"].value
        _assert_full_res_cell_image(
            ovs_res.content,
            "Quotation",
            expected_pixels=(800, 600),
            expected_display=(96, 72),
        )


def test_dashboard_and_quote_export_with_loose_stock(auth_client: TestClient) -> None:
    wh = auth_client.post("/api/warehouses", json={"name": "散件仓"}).json()
    root = auth_client.post("/api/categories", json={"name": "花器"}).json()
    child = auth_client.post("/api/categories", json={"name": "散件花瓶", "parent_id": root["id"]}).json()

    # Pure loose product + mixed carton+loose product + zero-stock product
    p_loose = auth_client.post(
        "/api/products",
        json={
            "category_id": child["id"],
            "warehouse_id": wh["id"],
            "unit": "pcs",
            "price": "5.00",
            "packagings": [{"stock_unit_type": "loose", "packing_qty": None}],
        },
    ).json()
    p_mixed = auth_client.post(
        "/api/products",
        json={
            "category_id": child["id"],
            "warehouse_id": wh["id"],
            "unit": "pcs",
            "price": "10.00",
            "packagings": [
                {
                    "stock_unit_type": "carton",
                    "packing_qty": 24,
                    "carton_length_cm": "50.5",
                    "carton_width_cm": "40",
                    "carton_height_cm": "30",
                }
            ],
        },
    ).json()
    p_zero = auth_client.post(
        "/api/products",
        json={
            "category_id": child["id"],
            "warehouse_id": wh["id"],
            "packagings": [{"stock_unit_type": "loose", "packing_qty": None}],
        },
    ).json()
    assert p_zero["loose_qty"] == 0

    auth_client.post(
        f"/api/products/{p_loose['id']}/stock/in",
        json={"stock_unit_type": "loose", "quantity": 120},
    )
    auth_client.post(
        f"/api/products/{p_mixed['id']}/stock/in",
        json={"product_packaging_id": p_mixed["packagings"][0]["id"], "quantity": 3},
    )
    auth_client.post(
        f"/api/products/{p_mixed['id']}/stock/in",
        json={"stock_unit_type": "loose", "quantity": 15},
    )

    # Dashboard keeps carton totals & loose totals strictly separate
    summary = auth_client.get("/api/dashboard/summary").json()
    assert summary["active_product_count"] == 3
    assert summary["total_carton_count"] == 3
    assert summary["total_loose_qty"] == 135
    assert summary["zero_stock_product_count"] == 1
    assert summary["loose_product_count"] == 2
    assert summary["category_distribution"][0]["carton_count"] == 3
    assert summary["category_distribution"][0]["loose_qty"] == 135
    assert summary["warehouse_distribution"][0]["carton_count"] == 3
    assert summary["warehouse_distribution"][0]["loose_qty"] == 135

    # Product list filters match dashboard counts
    assert auth_client.get("/api/products?stock_min=0&stock_max=0").json()["total"] == 1
    assert auth_client.get("/api/products?stock_min=1").json()["total"] == 2

    # Domestic quote export (Option A) with loose rows
    dom_res = auth_client.post(
        "/api/products/batch/export-quote",
        json={"product_ids": [p_loose["id"], p_mixed["id"]], "template": "domestic"},
    )
    assert dom_res.status_code == 200
    dom_ws = load_workbook(BytesIO(dom_res.content))["报价单"]
    assert dom_ws["H4"].value == "当前库存"
    assert dom_ws["E5"].value == "散件"
    assert dom_ws["H5"].value == "120 pcs"
    assert dom_ws["E6"].value == 24
    assert dom_ws["H6"].value == "3 箱"
    assert dom_ws["I6"].value == "50.5×40×30"
    assert dom_ws["E7"].value == "散件"
    assert dom_ws["H7"].value == "15 pcs"
    assert dom_ws["I7"].value is None

    # Overseas quote export (Option A) with loose rows
    ovs_res = auth_client.post(
        "/api/products/batch/export-quote",
        json={"product_ids": [p_loose["id"], p_mixed["id"]], "template": "overseas"},
    )
    assert ovs_res.status_code == 200
    ovs_ws = load_workbook(BytesIO(ovs_res.content))["Quotation"]
    assert ovs_ws["H5"].value == "Stock"
    assert ovs_ws["I5"].value == "Order"
    assert ovs_ws["L5"].value == "Carton Size (cm)"
    assert ovs_ws["E6"].value == "Loose"
    assert ovs_ws["H6"].value == 120
    assert ovs_ws["L6"].value is None
    assert ovs_ws["J6"].value == '=IF(IFERROR(AND(I6<>"",IF(ISNUMBER(I6),OR(I6<0,I6<>INT(I6)),TRUE)),TRUE),"Check order",IF(I6="","",I6))'
    assert ovs_ws["E7"].value == 24
    assert ovs_ws["L7"].value == "50.5×40×30"
    assert ovs_ws["E8"].value == "Loose"
    assert 'SUMIF(E6:E8,"<>Loose",I6:I8)' in ovs_ws["K10"].value
