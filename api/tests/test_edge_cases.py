"""Edge-case tests for security headers, image validation, packagings, and quotes."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

from fastapi.testclient import TestClient
from openpyxl import load_workbook
from PIL import Image


def _png_bytes(color: tuple[int, int, int] = (100, 120, 140)) -> bytes:
    buf = BytesIO()
    Image.new("RGB", (50, 50), color=color).save(buf, format="PNG")
    return buf.getvalue()


def _animated_webp_bytes() -> bytes:
    f1 = Image.new("RGB", (20, 20), color=(255, 0, 0))
    f2 = Image.new("RGB", (20, 20), color=(0, 255, 0))
    buf = BytesIO()
    f1.save(buf, format="WEBP", save_all=True, append_images=[f2], duration=100)
    return buf.getvalue()


def _seed_basics(auth_client: TestClient) -> tuple[int, int]:
    wh = auth_client.post("/api/warehouses", json={"name": "Edge仓"}).json()
    root = auth_client.post("/api/categories", json={"name": "Edge大类"}).json()
    child = auth_client.post(
        "/api/categories",
        json={"name": "Edge小类", "parent_id": root["id"]},
    ).json()
    return wh["id"], child["id"]


def test_cross_site_mutating_requests_blocked_with_403(auth_client: TestClient) -> None:
    assert auth_client.get("/api/warehouses", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 200
    assert (
        auth_client.post(
            "/api/warehouses",
            json={"name": "CSRF仓"},
            headers={"Sec-Fetch-Site": "cross-site"},
        ).status_code
        == 403
    )


def test_image_upload_validation_and_shared_image_protection(
    app_settings,
    auth_client: TestClient,
) -> None:
    wh_id, child_id = _seed_basics(auth_client)

    # Oversize (>10MB) rejected 413
    too_big = b"0" * (10 * 1024 * 1024 + 1)
    assert (
        auth_client.post(
            "/api/product-images",
            files={"file": ("big.png", too_big, "image/png")},
        ).status_code
        == 413
    )

    # Extension mismatch (PNG bytes named .jpg) -> 400
    assert (
        auth_client.post(
            "/api/product-images",
            files={"file": ("mismatch.jpg", _png_bytes(), "image/jpeg")},
        ).status_code
        == 400
    )

    # Animated WebP rejected -> 415
    assert (
        auth_client.post(
            "/api/product-images",
            files={"file": ("anim.webp", _animated_webp_bytes(), "image/webp")},
        ).status_code
        == 415
    )

    # Traversal / non-hex image name rejected 404
    assert auth_client.get("/api/uploads/products/not-a-valid-name.webp").status_code == 404

    # Shared image referenced by 2 products: clearing on A keeps file, clearing on B deletes it
    img = auth_client.post(
        "/api/product-images",
        files={"file": ("shared.png", _png_bytes(), "image/png")},
    ).json()
    img_file = app_settings.uploads_dir / img["image_path"]
    assert img_file.is_file()

    p1 = auth_client.post(
        "/api/products",
        json={
            "category_id": child_id,
            "warehouse_id": wh_id,
            "image_path": img["image_path"],
            "packagings": [{"packing_qty": 12}],
        },
    ).json()
    p2 = auth_client.post(
        "/api/products",
        json={
            "category_id": child_id,
            "warehouse_id": wh_id,
            "image_path": img["image_path"],
            "packagings": [{"packing_qty": 24}],
        },
    ).json()

    auth_client.patch(f"/api/products/{p1['id']}", json={"image_path": None})
    assert img_file.is_file()

    auth_client.patch(f"/api/products/{p2['id']}", json={"image_path": None})
    assert not img_file.exists()


def test_single_null_packaging_lifecycle_and_batch_edit_swap(auth_client: TestClient) -> None:
    wh_id, child_id = _seed_basics(auth_client)

    single = auth_client.post(
        "/api/products",
        json={
            "category_id": child_id,
            "warehouse_id": wh_id,
            "packagings": [{"packing_qty": None}],
        },
    ).json()
    pack_id = single["packagings"][0]["id"]
    assert single["packagings"][0]["packing_qty"] is None

    # Cannot remove last packaging
    assert (
        auth_client.patch(
            f"/api/products/{single['id']}",
            json={"packagings": []},
        ).status_code
        == 422
    )

    # Stock IN and ADJUST work on null-packing_qty packaging
    in_res = auth_client.post(
        f"/api/products/{single['id']}/stock/in",
        json={"product_packaging_id": pack_id, "quantity": 4},
    )
    assert in_res.status_code == 201
    assert in_res.json()["packing_qty_snapshot"] is None

    adj_res = auth_client.post(
        f"/api/products/{single['id']}/stock/adjust",
        json={"product_packaging_id": pack_id, "actual_carton_count": 2, "remark": "盘点"},
    )
    assert adj_res.status_code == 201

    # Batch edit swaps two packagings on a multi-packaging product
    multi = auth_client.post(
        "/api/products",
        json={
            "category_id": child_id,
            "warehouse_id": wh_id,
            "packagings": [{"packing_qty": 12}, {"packing_qty": 24}],
        },
    ).json()
    m_p1, m_p2 = multi["packagings"][0]["id"], multi["packagings"][1]["id"]
    swap = auth_client.post(
        "/api/products/batch/edit",
        json={
            "items": [
                {
                    "product_id": multi["id"],
                    "updated_at": multi["updated_at"],
                    "packagings": [
                        {"id": m_p1, "previous_packing_qty": 12, "packing_qty": 24},
                        {"id": m_p2, "previous_packing_qty": 24, "packing_qty": 12},
                    ],
                }
            ],
            "confirm_stocked_packing": False,
        },
    )
    assert swap.status_code == 200
    reloaded = auth_client.get(f"/api/products/{multi['id']}").json()
    assert [row["packing_qty"] for row in reloaded["packagings"]] == [24, 12]


def test_quote_export_validation_and_pending_cells(auth_client: TestClient) -> None:
    wh_id, child_id = _seed_basics(auth_client)
    prod = auth_client.post(
        "/api/products",
        json={
            "category_id": child_id,
            "warehouse_id": wh_id,
            "packagings": [{"packing_qty": None}],
        },
    ).json()

    # Invalid option combinations -> 422
    assert (
        auth_client.post(
            "/api/products/batch/export-quote",
            json={"product_ids": [prod["id"]], "template": "domestic", "currency": "USD", "exchange_rate": "7.2"},
        ).status_code
        == 422
    )
    assert (
        auth_client.post(
            "/api/products/batch/export-quote",
            json={"product_ids": [prod["id"]], "template": "overseas", "currency": "USD"},
        ).status_code
        == 422
    )

    # Valid overseas RMB with missing packing_qty, unit, and price highlights pending fills
    res = auth_client.post(
        "/api/products/batch/export-quote",
        json={"product_ids": [prod["id"]], "template": "overseas", "currency": "RMB"},
    )
    assert res.status_code == 200
    ws = load_workbook(BytesIO(res.content))["Quotation"]
    assert ws["E6"].fill.start_color.rgb == "00FFF2CC"
    assert ws["G6"].fill.start_color.rgb == "00FFF2CC"


def test_sequential_monthly_codes_are_strictly_monotonic(auth_client: TestClient) -> None:
    wh_id, child_id = _seed_basics(auth_client)
    codes = []
    for _ in range(3):
        created = auth_client.post(
            "/api/products",
            json={
                "category_id": child_id,
                "warehouse_id": wh_id,
                "packagings": [{"packing_qty": 10}],
            },
        )
        assert created.status_code == 201
        codes.append(created.json()["product_code"])

    assert len(set(codes)) == 3
    prefix = codes[0][:4]
    assert codes == [f"{prefix}01", f"{prefix}02", f"{prefix}03"]


def test_spa_static_hosting_and_api_404(settings_factory, tmp_path: Path) -> None:
    from app.main import create_app

    dist_dir = tmp_path / "dist"
    assets_dir = dist_dir / "assets"
    assets_dir.mkdir(parents=True)
    (dist_dir / "index.html").write_text("<html><body>v3-spa</body></html>", encoding="utf-8")
    (assets_dir / "app.js").write_text("console.log('ok');", encoding="utf-8")
    secret_file = tmp_path / "secret.txt"
    secret_file.write_text("top-secret", encoding="utf-8")

    spa_app = create_app(settings_factory(static_dir=dist_dir))
    with TestClient(spa_app) as spa_client:
        root_res = spa_client.get("/")
        assert root_res.status_code == 200
        assert "v3-spa" in root_res.text
        assert root_res.headers.get("cache-control") == "no-cache"

        deep_res = spa_client.get("/products/42")
        assert deep_res.status_code == 200
        assert "v3-spa" in deep_res.text

        asset_res = spa_client.get("/assets/app.js")
        assert asset_res.status_code == 200
        assert "console.log('ok')" in asset_res.text
        assert "immutable" in (asset_res.headers.get("cache-control") or "")

        api_missing = spa_client.get("/api/does-not-exist")
        assert api_missing.status_code == 404
        assert api_missing.json() == {"detail": "Not Found"}

        traversal_res = spa_client.get("/../secret.txt")
        assert "top-secret" not in traversal_res.text
