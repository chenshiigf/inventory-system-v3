"""Tests for products, monthly product codes, single main images, and batch operations."""

from __future__ import annotations

import os
import time
from datetime import datetime, timezone
from io import BytesIO

from fastapi.testclient import TestClient
from PIL import Image

from app.models import Category, Product, ProductPackaging, Warehouse
from app.services.images import cleanup_orphan_images
from app.services.product_codes import allocate_product_code


def _png_bytes(color: tuple[int, int, int] = (20, 120, 200), size: tuple[int, int] = (80, 60)) -> bytes:
    buf = BytesIO()
    Image.new("RGB", size, color=color).save(buf, format="PNG")
    return buf.getvalue()


def _seed_wh_and_cat(auth_client: TestClient) -> tuple[int, int, int]:
    wh = auth_client.post("/api/warehouses", json={"name": "主仓"}).json()
    root = auth_client.post("/api/categories", json={"name": "厨具"}).json()
    child = auth_client.post("/api/categories", json={"name": "杯盘", "parent_id": root["id"]}).json()
    return wh["id"], root["id"], child["id"]


def test_monthly_code_allocation_beijing_boundary_and_ordering(app, auth_client: TestClient, db_session) -> None:
    wh_id, _root_id, child_id = _seed_wh_and_cat(auth_client)

    # 2026-11-30 16:30 UTC == 2026-12-01 00:30 Beijing -> 2612xx
    dt_dec = datetime(2026, 11, 30, 16, 30, tzinfo=timezone.utc)
    code1 = allocate_product_code(db_session, created_at=dt_dec)
    assert code1 == "261201"
    db_session.commit()

    # Seed historical 25xxxx codes and a 99+ monthly code to verify sorting
    for code in ("250010", "250002", "252000", "261299", "2612100"):
        p = Product(category_id=child_id, warehouse_id=wh_id, product_code=code, size=code)
        db_session.add(p)
        db_session.flush()
        db_session.add(ProductPackaging(product_id=p.id, packing_qty=10, carton_count=0, sort_order=0))
    db_session.commit()

    # Next allocation in 2612 must jump past existing high-water mark 2612100 -> 2612101
    code_next = allocate_product_code(db_session, created_at=dt_dec)
    assert code_next == "2612101"
    db_session.commit()

    listed = auth_client.get("/api/products?page_size=50").json()
    codes = [item["product_code"] for item in listed["items"]]
    assert codes == ["250002", "250010", "252000", "261299", "2612100"]


def test_single_main_image_upload_auth_clear_and_orphan_cleanup(
    app,
    app_settings,
    client: TestClient,
    auth_client: TestClient,
    db_session,
) -> None:
    wh_id, _root_id, child_id = _seed_wh_and_cat(auth_client)

    # Unauthenticated upload & read rejected
    assert (
        client.post(
            "/api/product-images",
            files={"file": ("a.png", _png_bytes(), "image/png")},
        ).status_code
        == 401
    )

    up1 = auth_client.post(
        "/api/product-images",
        files={"file": ("first.png", _png_bytes((255, 0, 0)), "image/png")},
    )
    assert up1.status_code == 201
    img1 = up1.json()
    assert "thumbnail_path" not in img1
    assert img1["image_path"].startswith("products/")
    assert img1["image_url"] == f"/api/uploads/{img1['image_path']}"
    assert not (app_settings.product_images_dir / "thumbs").exists()

    # Protected serving
    assert client.get(img1["image_url"]).status_code == 401
    fetched = auth_client.get(img1["image_url"])
    assert fetched.status_code == 200
    assert fetched.headers["content-type"] == "image/webp"

    prod = auth_client.post(
        "/api/products",
        json={
            "category_id": child_id,
            "warehouse_id": wh_id,
            "image_path": img1["image_path"],
            "packagings": [{"packing_qty": 12}],
        },
    ).json()
    img1_file = app_settings.uploads_dir / img1["image_path"]
    assert img1_file.is_file()

    # Upload second image and replace -> first image must be deleted from disk
    up2 = auth_client.post(
        "/api/product-images",
        files={"file": ("second.png", _png_bytes((0, 255, 0)), "image/png")},
    ).json()
    img2_file = app_settings.uploads_dir / up2["image_path"]
    assert img2_file.is_file()

    patched = auth_client.patch(
        f"/api/products/{prod['id']}",
        json={"image_path": up2["image_path"]},
    )
    assert patched.status_code == 200
    assert not img1_file.exists()
    assert img2_file.is_file()

    # Clear image -> second image deleted from disk
    cleared = auth_client.patch(
        f"/api/products/{prod['id']}",
        json={"image_path": None},
    )
    assert cleared.status_code == 200
    assert cleared.json()["image_path"] is None
    assert not img2_file.exists()

    # Orphan cleanup removes old unreferenced image, preserves fresh or referenced
    up3 = auth_client.post(
        "/api/product-images",
        files={"file": ("orphan.png", _png_bytes((0, 0, 255)), "image/png")},
    ).json()
    orphan_file = app_settings.uploads_dir / up3["image_path"]
    old_ts = time.time() - 90000
    os.utime(orphan_file, (old_ts, old_ts))
    deleted = cleanup_orphan_images(db_session, app_settings.uploads_dir, min_age_seconds=86400)
    assert deleted == 1
    assert not orphan_file.exists()


def test_product_create_update_packaging_swap_and_batch_edit(auth_client: TestClient) -> None:
    wh_id, root_id, child_id = _seed_wh_and_cat(auth_client)
    child2 = auth_client.post(
        "/api/categories",
        json={"name": "碗具", "parent_id": root_id},
    ).json()

    # Reject positive initial stock, level-1 category, multi-packaging null packing_qty
    assert (
        auth_client.post(
            "/api/products",
            json={
                "category_id": child_id,
                "warehouse_id": wh_id,
                "packagings": [{"packing_qty": 12, "carton_count": 3}],
            },
        ).status_code
        == 422
    )
    assert (
        auth_client.post(
            "/api/products",
            json={
                "category_id": root_id,
                "warehouse_id": wh_id,
                "packagings": [{"packing_qty": 12}],
            },
        ).status_code
        == 422
    )
    assert (
        auth_client.post(
            "/api/products",
            json={
                "category_id": child_id,
                "warehouse_id": wh_id,
                "packagings": [{"packing_qty": None}, {"packing_qty": 12}],
            },
        ).status_code
        == 422
    )

    # Create valid multi-packaging product
    prod = auth_client.post(
        "/api/products",
        json={
            "category_id": child_id,
            "warehouse_id": wh_id,
            "original_product_code": "OLD-001",
            "size": "18cm",
            "unit": "pcs",
            "price": "12.50",
            "remark": "常规款",
            "packagings": [{"packing_qty": 12}, {"packing_qty": 24}],
        },
    ).json()
    p1_id = prod["packagings"][0]["id"]
    p2_id = prod["packagings"][1]["id"]

    # Stock IN on p1 so deleting p1 is blocked
    auth_client.post(
        f"/api/products/{prod['id']}/stock/in",
        json={"product_packaging_id": p1_id, "quantity": 5},
    )
    assert (
        auth_client.patch(
            f"/api/products/{prod['id']}",
            json={"packagings": [{"id": p2_id, "packing_qty": 24}]},
        ).status_code
        == 409
    )

    # Swap packing quantities (12 <-> 24) via PATCH
    swapped = auth_client.patch(
        f"/api/products/{prod['id']}",
        json={
            "packagings": [
                {"id": p1_id, "packing_qty": 24},
                {"id": p2_id, "packing_qty": 12},
            ]
        },
    )
    assert swapped.status_code == 200
    prod = swapped.json()
    assert [p["packing_qty"] for p in prod["packagings"]] == [24, 12]

    # Page batch edit: stale updated_at -> 409
    assert (
        auth_client.post(
            "/api/products/batch/edit",
            json={
                "items": [
                    {
                        "product_id": prod["id"],
                        "updated_at": "2020-01-01T00:00:00",
                        "size": "20cm",
                    }
                ],
                "confirm_stocked_packing": False,
            },
        ).status_code
        == 409
    )

    # Page batch edit changing stocked packaging qty requires confirm_stocked_packing=True
    needs_confirm = auth_client.post(
        "/api/products/batch/edit",
        json={
            "items": [
                {
                    "product_id": prod["id"],
                    "updated_at": prod["updated_at"],
                    "size": "20cm",
                    "packagings": [
                        {"id": p1_id, "previous_packing_qty": 24, "packing_qty": 30}
                    ],
                }
            ],
            "confirm_stocked_packing": False,
        },
    )
    assert needs_confirm.status_code == 409
    assert needs_confirm.json()["detail"]["code"] == "confirm_stocked_packing"

    confirmed = auth_client.post(
        "/api/products/batch/edit",
        json={
            "items": [
                {
                    "product_id": prod["id"],
                    "updated_at": prod["updated_at"],
                    "size": "20cm",
                    "packagings": [
                        {"id": p1_id, "previous_packing_qty": 24, "packing_qty": 30}
                    ],
                }
            ],
            "confirm_stocked_packing": True,
        },
    )
    assert confirmed.status_code == 200
    assert confirmed.json() == {"updated_count": 1}

    # Search by original_product_code & filter by stock range & batch category/status
    found = auth_client.get("/api/products?search=OLD-001&stock_min=1&stock_max=10").json()
    assert found["total"] == 1
    assert found["items"][0]["size"] == "20cm"

    assert (
        auth_client.post(
            "/api/products/batch/category",
            json={"product_ids": [prod["id"]], "category_id": child2["id"]},
        ).status_code
        == 200
    )
    assert (
        auth_client.post(
            "/api/products/batch/deactivate",
            json={"product_ids": [prod["id"]]},
        ).status_code
        == 200
    )
    # Deactivating already-inactive fails with 409
    assert (
        auth_client.post(
            "/api/products/batch/deactivate",
            json={"product_ids": [prod["id"]]},
        ).status_code
        == 409
    )
    assert (
        auth_client.post(
            "/api/products/batch/activate",
            json={"product_ids": [prod["id"]]},
        ).status_code
        == 200
    )


def test_packaging_carton_dimensions_lifecycle(auth_client: TestClient) -> None:
    wh = auth_client.post("/api/warehouses", json={"name": "尺寸仓"}).json()
    root = auth_client.post("/api/categories", json={"name": "箱规类"}).json()
    child = auth_client.post("/api/categories", json={"name": "陶瓷摆件", "parent_id": root["id"]}).json()

    # Reject partial dimensions & dimensions on loose packaging
    partial = auth_client.post(
        "/api/products",
        json={
            "category_id": child["id"],
            "warehouse_id": wh["id"],
            "packagings": [
                {
                    "stock_unit_type": "carton",
                    "packing_qty": 12,
                    "carton_length_cm": "50",
                    "carton_width_cm": "40",
                }
            ],
        },
    )
    assert partial.status_code == 422

    loose_with_dims = auth_client.post(
        "/api/products",
        json={
            "category_id": child["id"],
            "warehouse_id": wh["id"],
            "packagings": [
                {
                    "stock_unit_type": "loose",
                    "packing_qty": None,
                    "carton_length_cm": "50",
                    "carton_width_cm": "40",
                    "carton_height_cm": "30",
                }
            ],
        },
    )
    assert loose_with_dims.status_code == 422

    # Create multi-packaging product with distinct outer carton dimensions
    created = auth_client.post(
        "/api/products",
        json={
            "category_id": child["id"],
            "warehouse_id": wh["id"],
            "unit": "pcs",
            "packagings": [
                {
                    "stock_unit_type": "carton",
                    "packing_qty": 12,
                    "carton_length_cm": "40.5",
                    "carton_width_cm": "30",
                    "carton_height_cm": "25",
                },
                {
                    "stock_unit_type": "carton",
                    "packing_qty": 24,
                    "carton_length_cm": "55",
                    "carton_width_cm": "42",
                    "carton_height_cm": "36",
                },
            ],
        },
    )
    assert created.status_code == 201, created.text
    prod = created.json()
    pkg1, pkg2 = prod["packagings"]
    assert pkg1["carton_length_cm"] == "40.50"
    assert pkg2["carton_height_cm"] == "36.00"

    # Stock in pkg1 so it becomes stocked
    in_res = auth_client.post(
        f"/api/products/{prod['id']}/stock/in",
        json={"product_packaging_id": pkg1["id"], "quantity": 5},
    )
    assert in_res.status_code == 201
    prod = auth_client.get(f"/api/products/{prod['id']}").json()

    # Dimension-only batch edit on stocked carton succeeds WITHOUT confirm_stocked_packing
    dim_edit = auth_client.post(
        "/api/products/batch/edit",
        json={
            "items": [
                {
                    "product_id": prod["id"],
                    "updated_at": prod["updated_at"],
                    "packagings": [
                        {
                            "id": pkg1["id"],
                            "carton_length_cm": "42",
                            "carton_width_cm": "31",
                            "carton_height_cm": "26",
                        }
                    ],
                }
            ],
            "confirm_stocked_packing": False,
        },
    )
    assert dim_edit.status_code == 200, dim_edit.text
    assert dim_edit.json() == {"updated_count": 1}

    reloaded = auth_client.get(f"/api/products/{prod['id']}").json()
    assert reloaded["packagings"][0]["carton_length_cm"] == "42.00"
    assert reloaded["packagings"][0]["carton_width_cm"] == "31.00"
    assert reloaded["packagings"][0]["carton_height_cm"] == "26.00"

    # Batch edit can also clear dimensions to null without confirm_stocked_packing
    clear_edit = auth_client.post(
        "/api/products/batch/edit",
        json={
            "items": [
                {
                    "product_id": reloaded["id"],
                    "updated_at": reloaded["updated_at"],
                    "packagings": [
                        {
                            "id": pkg1["id"],
                            "carton_length_cm": None,
                            "carton_width_cm": None,
                            "carton_height_cm": None,
                        }
                    ],
                }
            ],
            "confirm_stocked_packing": False,
        },
    )
    assert clear_edit.status_code == 200
    cleared = auth_client.get(f"/api/products/{prod['id']}").json()
    assert cleared["packagings"][0]["carton_length_cm"] is None
    assert cleared["packagings"][1]["carton_length_cm"] == "55.00"

    # PUT update can add dims & switching zero-stock carton -> loose clears dims cleanly
    single = auth_client.post(
        "/api/products",
        json={
            "category_id": child["id"],
            "warehouse_id": wh["id"],
            "packagings": [
                {
                    "stock_unit_type": "carton",
                    "packing_qty": 10,
                    "carton_length_cm": "30",
                    "carton_width_cm": "20",
                    "carton_height_cm": "15",
                }
            ],
        },
    ).json()
    switched = auth_client.patch(
        f"/api/products/{single['id']}",
        json={
            "packagings": [
                {
                    "id": single["packagings"][0]["id"],
                    "stock_unit_type": "loose",
                    "packing_qty": None,
                }
            ]
        },
    )
    assert switched.status_code == 200, switched.text
    assert switched.json()["packagings"][0]["stock_unit_type"] == "loose"
    assert switched.json()["packagings"][0]["carton_length_cm"] is None
