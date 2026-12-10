"""Tests for standardized ZIP-with-images product import and bulk export."""

from __future__ import annotations

from io import BytesIO
import json
import zipfile

from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import func, select

from app.models import InventoryMovement, Product
from app.services.data_transfer import INITIAL_STOCK_MOVEMENT_REMARK


def _make_image_bytes(fmt: str = "PNG", color: tuple[int, int, int] = (30, 110, 210)) -> bytes:
    buf = BytesIO()
    Image.new("RGB", (64, 64), color=color).save(buf, format=fmt)
    return buf.getvalue()


def _make_zip_bytes(entries: dict[str, bytes]) -> bytes:
    buf = BytesIO()
    with zipfile.ZipFile(buf, mode="w") as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    return buf.getvalue()


def _seed_master_data(auth_client: TestClient) -> dict[str, int]:
    wh1 = auth_client.post("/api/warehouses", json={"name": "义乌仓"}).json()
    wh2 = auth_client.post("/api/warehouses", json={"name": "广州仓"}).json()
    root1 = auth_client.post("/api/categories", json={"name": "花瓶"}).json()
    child1 = auth_client.post(
        "/api/categories", json={"name": "玻璃花瓶", "parent_id": root1["id"]}
    ).json()
    root2 = auth_client.post("/api/categories", json={"name": "摆件"}).json()
    child2 = auth_client.post(
        "/api/categories", json={"name": "陶瓷摆件", "parent_id": root2["id"]}
    ).json()
    return {
        "wh1": wh1["id"],
        "wh2": wh2["id"],
        "root1": root1["id"],
        "child1": child1["id"],
        "root2": root2["id"],
        "child2": child2["id"],
    }


def test_data_transfer_endpoints_require_auth(client: TestClient) -> None:
    assert client.get("/api/data-transfer/import/template").status_code == 401
    assert (
        client.post(
            "/api/data-transfer/import/preview",
            files={"file": ("batch.zip", b"PK", "application/zip")},
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/api/data-transfer/import/commit",
            files={"file": ("batch.zip", b"PK", "application/zip")},
        ).status_code
        == 401
    )
    assert client.get("/api/data-transfer/export/summary").status_code == 401
    assert client.post("/api/data-transfer/export", json={"format": "zip"}).status_code == 401


def test_import_template_json_and_zip_download(auth_client: TestClient) -> None:
    _seed_master_data(auth_client)

    res = auth_client.get("/api/data-transfer/import/template")
    assert res.status_code == 200
    body = res.json()
    assert body["schema_version"] == 1
    assert body["kind"] == "inventory_import"
    assert body["reference"]["warehouses"] == ["义乌仓", "广州仓"]
    assert body["reference"]["categories"] == ["花瓶/玻璃花瓶", "摆件/陶瓷摆件"]
    assert len(body["items"]) >= 1
    assert body["items"][0]["image"] == "images/SAMPLE-001.jpg"

    download_res = auth_client.get("/api/data-transfer/import/template?download=true")
    assert download_res.status_code == 200
    assert download_res.headers["content-type"].startswith("application/zip")
    assert "attachment" in download_res.headers["content-disposition"]
    with zipfile.ZipFile(BytesIO(download_res.content)) as tpl_zip:
        names = set(tpl_zip.namelist())
        assert "manifest.json" in names
        assert "images/" in names
        manifest = json.loads(tpl_zip.read("manifest.json").decode("utf-8"))
        assert manifest["reference"]["warehouses"] == ["义乌仓", "广州仓"]


def test_zip_import_preview_commit_and_initial_stock_movements(
    auth_client: TestClient,
    app_settings,
    db_session,
) -> None:
    _seed_master_data(auth_client)
    manifest = {
        "schema_version": 1,
        "kind": "inventory_import",
        "items": [
            {
                "warehouse": "义乌仓",
                "category": "花瓶/玻璃花瓶",
                "original_product_code": "XM-101",
                "size": "15×15×30cm",
                "unit": "PCS",
                "price": "18.50",
                "remark": "首批新品",
                "image": "images/p1.png",
                "packagings": [
                    {"packing_qty": 24, "carton_count": 10},
                    {"packing_qty": 48, "carton_count": 0},
                ],
            },
            {
                "warehouse": "广州仓",
                "category": "摆件 / 陶瓷摆件",
                "original_product_code": None,
                "size": "",
                "unit": None,
                "price": 25,
                "remark": None,
                "image": "images/p2.jpg",
                "packagings": [{"packing_qty": None}],
            },
        ],
    }
    raw_zip = _make_zip_bytes(
        {
            "manifest.json": json.dumps(manifest, ensure_ascii=False).encode("utf-8"),
            "images/p1.png": _make_image_bytes("PNG", (20, 120, 200)),
            "images/p2.jpg": _make_image_bytes("JPEG", (180, 90, 40)),
        }
    )

    preview = auth_client.post(
        "/api/data-transfer/import/preview",
        files={"file": ("new_items.zip", raw_zip, "application/zip")},
    )
    assert preview.status_code == 200, preview.text
    preview_data = preview.json()
    assert preview_data["valid"] is True
    assert preview_data["source_type"] == "zip"
    assert preview_data["summary"] == {
        "total_items": 2,
        "valid_items": 2,
        "error_items": 0,
        "packaging_count": 3,
        "image_count": 2,
        "total_initial_cartons": 10,
        "total_initial_loose_qty": 0,
        "warning_count": 0,
    }
    assert preview_data["items"][0]["unit"] == "pcs"
    assert preview_data["items"][1]["price"] == "25.00"

    # Preview must not write any product or image.
    assert db_session.scalar(select(func.count(Product.id))) == 0
    assert list(app_settings.product_images_dir.glob("*.webp")) == []

    commit = auth_client.post(
        "/api/data-transfer/import/commit",
        files={"file": ("new_items.zip", raw_zip, "application/zip")},
    )
    assert commit.status_code == 200, commit.text
    commit_data = commit.json()
    assert commit_data["created_count"] == 2
    assert commit_data["packaging_count"] == 3
    assert commit_data["image_count"] == 2
    assert commit_data["initial_movement_count"] == 1
    assert commit_data["total_initial_cartons"] == 10
    assert len(commit_data["created_product_codes"]) == 2
    assert commit_data["first_product_code"] == commit_data["created_product_codes"][0]
    assert commit_data["last_product_code"] == commit_data["created_product_codes"][1]

    db_session.expire_all()
    products = list(db_session.scalars(select(Product).order_by(Product.id.asc())).all())
    assert len(products) == 2
    assert products[0].total_carton_count == 10
    assert products[0].image_path is not None
    assert products[1].total_carton_count == 0
    assert products[1].image_path is not None
    assert products[1].packagings[0].packing_qty is None

    movements = list(db_session.scalars(select(InventoryMovement)).all())
    assert len(movements) == 1
    mv = movements[0]
    assert mv.movement_type == "IN"
    assert mv.quantity == 10
    assert mv.before_carton_count == 0
    assert mv.after_carton_count == 10
    assert mv.packing_qty_snapshot == 24
    assert mv.unit_snapshot == "pcs"
    assert mv.remark == INITIAL_STOCK_MOVEMENT_REMARK


def test_zip_import_nested_folder_shared_image_and_warnings(
    auth_client: TestClient,
    app_settings,
    db_session,
) -> None:
    ids = _seed_master_data(auth_client)
    create_res = auth_client.post(
        "/api/products",
        json={
            "warehouse_id": ids["wh1"],
            "category_id": ids["child1"],
            "original_product_code": "XM-DUP",
            "packagings": [{"packing_qty": 12, "carton_count": 0}],
        },
    )
    assert create_res.status_code == 201

    manifest = {
        "schema_version": 1,
        "kind": "inventory_import",
        "items": [
            {
                "warehouse": "义乌仓",
                "category": "花瓶/玻璃花瓶",
                "original_product_code": "xm-dup",
                "image": "images/shared.png",
                "packagings": [{"packing_qty": 12, "carton_count": 3}],
            },
            {
                "warehouse": "义乌仓",
                "category": "花瓶/玻璃花瓶",
                "original_product_code": "XM-NEW",
                "image": "images/shared.png",
                "packagings": [{"packing_qty": 24, "carton_count": 0}],
            },
        ],
    }
    png_bytes = _make_image_bytes("PNG", (220, 40, 40))
    zip_bytes = _make_zip_bytes(
        {
            "__MACOSX/._manifest.json": b"junk",
            "batch_dir/manifest.json": json.dumps(manifest, ensure_ascii=False).encode("utf-8"),
            "batch_dir/images/shared.png": png_bytes,
            "batch_dir/images/unused.png": png_bytes,
        }
    )

    preview = auth_client.post(
        "/api/data-transfer/import/preview",
        files={"file": ("nested.zip", zip_bytes, "application/zip")},
    )
    assert preview.status_code == 200, preview.text
    p_data = preview.json()
    assert p_data["valid"] is True
    assert p_data["source_type"] == "zip"
    assert p_data["summary"]["image_count"] == 2
    assert p_data["summary"]["warning_count"] == 2

    commit = auth_client.post(
        "/api/data-transfer/import/commit",
        files={"file": ("nested.zip", zip_bytes, "application/zip")},
    )
    assert commit.status_code == 200, commit.text
    assert commit.json()["image_count"] == 2

    db_session.expire_all()
    imported = list(
        db_session.scalars(
            select(Product).where(Product.original_product_code.in_(["xm-dup", "XM-NEW"]))
        ).all()
    )
    assert len(imported) == 2
    assert imported[0].image_path != imported[1].image_path
    webp_files = list(app_settings.product_images_dir.glob("*.webp"))
    assert len(webp_files) == 2


def test_import_mandatory_image_validation_and_atomic_no_orphan_images(
    auth_client: TestClient,
    app_settings,
    db_session,
) -> None:
    _seed_master_data(auth_client)
    manifest = {
        "schema_version": 1,
        "items": [
            {
                "warehouse": "义乌仓",
                "category": "花瓶/玻璃花瓶",
                "image": "images/ok.jpg",
                "packagings": [{"packing_qty": 10, "carton_count": 5}],
            },
            {
                "warehouse": "义乌仓",
                "category": "花瓶/玻璃花瓶",
                "image": None,
                "packagings": [{"packing_qty": 10, "carton_count": 0}],
            },
            {
                "warehouse": "不存在仓",
                "category": "花瓶",
                "price": "12.345",
                "extra_typo": "oops",
                "image": "images/missing.jpg",
                "packagings": [{"packing_qty": None}, {"packing_qty": 10, "carton_count": -1}],
            },
        ],
    }
    zip_bytes = _make_zip_bytes(
        {
            "manifest.json": json.dumps(manifest, ensure_ascii=False).encode("utf-8"),
            "images/ok.jpg": _make_image_bytes("JPEG"),
        }
    )

    preview = auth_client.post(
        "/api/data-transfer/import/preview",
        files={"file": ("bad.zip", zip_bytes, "application/zip")},
    )
    assert preview.status_code == 200
    p_data = preview.json()
    assert p_data["valid"] is False
    assert p_data["summary"]["valid_items"] == 1
    assert p_data["summary"]["error_items"] == 2
    assert any(
        issue["row_index"] == 2 and issue["field"] == "image"
        for issue in p_data["errors"]
    )
    error_fields = {issue["field"] for issue in p_data["errors"]}
    assert {"fields", "warehouse", "category", "price", "packagings", "image"} <= error_fields

    commit = auth_client.post(
        "/api/data-transfer/import/commit",
        files={"file": ("bad.zip", zip_bytes, "application/zip")},
    )
    assert commit.status_code == 422
    assert db_session.scalar(select(func.count(Product.id))) == 0
    assert list(app_settings.product_images_dir.glob("*.webp")) == []


def test_import_rejects_json_file_zip_slip_and_fake_image(auth_client: TestClient) -> None:
    _seed_master_data(auth_client)

    # Pure .json upload is rejected with 415
    res_json = auth_client.post(
        "/api/data-transfer/import/preview",
        files={"file": ("items.json", b'{"schema_version": 1}', "application/json")},
    )
    assert res_json.status_code == 415

    # Zip-slip path rejection
    slip_zip = _make_zip_bytes({"../evil.txt": b"x", "manifest.json": b"{}"})
    res_slip = auth_client.post(
        "/api/data-transfer/import/preview",
        files={"file": ("slip.zip", slip_zip, "application/zip")},
    )
    assert res_slip.status_code == 422

    # Fake image bytes in ZIP
    fake_img_zip = _make_zip_bytes(
        {
            "manifest.json": json.dumps(
                {
                    "schema_version": 1,
                    "items": [
                        {
                            "warehouse": "义乌仓",
                            "category": "花瓶/玻璃花瓶",
                            "image": "images/fake.png",
                            "packagings": [{"packing_qty": 10}],
                        }
                    ],
                },
                ensure_ascii=False,
            ).encode("utf-8"),
            "images/fake.png": b"not a real png",
        }
    )
    res_fake = auth_client.post(
        "/api/data-transfer/import/preview",
        files={"file": ("fake.zip", fake_img_zip, "application/zip")},
    )
    assert res_fake.status_code == 200
    assert res_fake.json()["valid"] is False
    assert any(err["field"] == "image" for err in res_fake.json()["errors"])


def test_export_beyond_100_products_with_filters_zip_only(auth_client: TestClient) -> None:
    ids = _seed_master_data(auth_client)

    items = []
    for idx in range(115):
        items.append(
            {
                "warehouse": "义乌仓",
                "category": "花瓶/玻璃花瓶",
                "original_product_code": f"BULK-{idx:03d}",
                "size": "10×10cm" if idx == 0 else "20×20cm",
                "unit": "pcs",
                "price": "9.90",
                "image": "images/sample.png",
                "packagings": [{"packing_qty": 20, "carton_count": 2 if idx < 10 else 0}],
            }
        )
    for idx in range(5):
        items.append(
            {
                "warehouse": "广州仓",
                "category": "摆件/陶瓷摆件",
                "original_product_code": f"GZ-{idx:03d}",
                "size": "30×30cm",
                "unit": "set",
                "price": "50.00",
                "image": "images/sample.png",
                "packagings": [{"packing_qty": 6, "carton_count": 5}],
            }
        )

    zip_bytes = _make_zip_bytes(
        {
            "manifest.json": json.dumps(
                {"schema_version": 1, "items": items}, ensure_ascii=False
            ).encode("utf-8"),
            "images/sample.png": _make_image_bytes("PNG", (50, 180, 90)),
        }
    )
    commit = auth_client.post(
        "/api/data-transfer/import/commit",
        files={"file": ("120.zip", zip_bytes, "application/zip")},
    )
    assert commit.status_code == 200, commit.text
    assert commit.json()["created_count"] == 120

    summary_all = auth_client.get("/api/data-transfer/export/summary?status=active").json()
    assert summary_all["product_count"] == 120
    assert summary_all["image_count"] == 120
    assert summary_all["total_carton_count"] == 10 * 2 + 5 * 5
    assert summary_all["estimated_image_bytes"] > 0

    zip_res = auth_client.post("/api/data-transfer/export", json={"format": "zip", "status": "active"})
    assert zip_res.status_code == 200
    assert zip_res.headers["content-type"].startswith("application/zip")

    with zipfile.ZipFile(BytesIO(zip_res.content)) as exported_zip:
        names = set(exported_zip.namelist())
        assert "manifest.json" in names
        exported_manifest = json.loads(exported_zip.read("manifest.json").decode("utf-8"))
        assert exported_manifest["kind"] == "inventory_export"
        assert exported_manifest["include_images"] is True
        assert exported_manifest["summary"]["product_count"] == 120
        assert len(exported_manifest["items"]) == 120

        for item in exported_manifest["items"]:
            assert item["image"] == f"images/{item['product_code']}.webp"
            assert item["image"] in names

    # Filter by parent category + stock_min=1 -> 10 items
    filtered_summary = auth_client.get(
        f"/api/data-transfer/export/summary?category_id={ids['root1']}&stock_min=1"
    ).json()
    assert filtered_summary["product_count"] == 10
    assert filtered_summary["total_carton_count"] == 20

    # Filtered ZIP export
    filtered_zip_res = auth_client.post(
        "/api/data-transfer/export",
        json={
            "format": "zip",
            "warehouse_id": ids["wh2"],
            "category_id": ids["child2"],
            "search": "GZ-00",
        },
    )
    assert filtered_zip_res.status_code == 200
    with zipfile.ZipFile(BytesIO(filtered_zip_res.content)) as f_zip:
        f_manifest = json.loads(f_zip.read("manifest.json").decode("utf-8"))
        assert f_manifest["filters"]["warehouse"] == "广州仓"
        assert f_manifest["filters"]["category"] == "摆件/陶瓷摆件"
        assert len(f_manifest["items"]) == 5

    # Pure JSON export format is no longer accepted
    bad_fmt_res = auth_client.post("/api/data-transfer/export", json={"format": "json"})
    assert bad_fmt_res.status_code == 422


def test_zip_import_and_export_with_loose_stock(auth_client: TestClient, db_session) -> None:
    _seed_master_data(auth_client)
    manifest = {
        "schema_version": 1,
        "kind": "inventory_import",
        "items": [
            {
                "warehouse": "义乌仓",
                "category": "花瓶/玻璃花瓶",
                "original_product_code": "LOOSE-1",
                "unit": "pcs",
                "image": "images/loose.png",
                "packagings": [
                    {"stock_unit_type": "carton", "packing_qty": 12, "carton_count": 2},
                    {"stock_unit_type": "loose", "packing_qty": None, "carton_count": 85},
                ],
            }
        ],
    }
    raw_zip = _make_zip_bytes(
        {
            "manifest.json": json.dumps(manifest, ensure_ascii=False).encode("utf-8"),
            "images/loose.png": _make_image_bytes("PNG", (30, 140, 200)),
        }
    )

    preview = auth_client.post(
        "/api/data-transfer/import/preview",
        files={"file": ("loose.zip", raw_zip, "application/zip")},
    )
    assert preview.status_code == 200, preview.text
    p_data = preview.json()
    assert p_data["valid"] is True
    assert p_data["summary"]["total_initial_cartons"] == 2
    assert p_data["summary"]["total_initial_loose_qty"] == 85

    commit = auth_client.post(
        "/api/data-transfer/import/commit",
        files={"file": ("loose.zip", raw_zip, "application/zip")},
    )
    assert commit.status_code == 200, commit.text
    c_data = commit.json()
    assert c_data["total_initial_cartons"] == 2
    assert c_data["total_initial_loose_qty"] == 85
    assert c_data["initial_movement_count"] == 2

    db_session.expire_all()
    movements = list(db_session.scalars(select(InventoryMovement).order_by(InventoryMovement.id.asc())).all())
    assert [m.stock_unit_type_snapshot for m in movements] == ["carton", "loose"]
    assert [m.quantity for m in movements] == [2, 85]

    summary = auth_client.get("/api/data-transfer/export/summary").json()
    assert summary["total_carton_count"] == 2
    assert summary["total_loose_qty"] == 85

    exp_res = auth_client.post("/api/data-transfer/export", json={"format": "zip"})
    assert exp_res.status_code == 200
    with zipfile.ZipFile(BytesIO(exp_res.content)) as exported:
        exp_manifest = json.loads(exported.read("manifest.json").decode("utf-8"))
        assert exp_manifest["summary"]["total_carton_count"] == 2
        assert exp_manifest["summary"]["total_loose_qty"] == 85
        assert exp_manifest["items"][0]["loose_qty"] == 85
        assert exp_manifest["items"][0]["packagings"] == [
            {
                "stock_unit_type": "carton",
                "packing_qty": 12,
                "carton_count": 2,
                "carton_length_cm": None,
                "carton_width_cm": None,
                "carton_height_cm": None,
            },
            {
                "stock_unit_type": "loose",
                "packing_qty": None,
                "carton_count": 85,
                "carton_length_cm": None,
                "carton_width_cm": None,
                "carton_height_cm": None,
            },
        ]


def test_import_export_packaging_carton_dimensions_roundtrip(auth_client: TestClient) -> None:
    wh = auth_client.post("/api/warehouses", json={"name": "外箱导入仓"}).json()
    root = auth_client.post("/api/categories", json={"name": "装饰"}).json()
    auth_client.post("/api/categories", json={"name": "挂画", "parent_id": root["id"]})

    # Invalid partial dimensions and loose dimensions are rejected on preview
    bad_manifest = {
        "schema_version": 1,
        "kind": "inventory_import",
        "items": [
            {
                "warehouse": wh["name"],
                "category": "装饰/挂画",
                "image": "images/a.png",
                "packagings": [
                    {
                        "stock_unit_type": "carton",
                        "packing_qty": 12,
                        "carton_length_cm": "50",
                    },
                    {
                        "stock_unit_type": "loose",
                        "packing_qty": None,
                        "carton_length_cm": "10",
                        "carton_width_cm": "10",
                        "carton_height_cm": "10",
                    },
                ],
            }
        ],
    }
    bad_zip = _make_zip_bytes(
        {
            "manifest.json": json.dumps(bad_manifest, ensure_ascii=False).encode("utf-8"),
            "images/a.png": _make_image_bytes("PNG", (80, 120, 160)),
        }
    )
    bad_prev = auth_client.post(
        "/api/data-transfer/import/preview",
        files={"file": ("bad_dims.zip", bad_zip, "application/zip")},
    )
    assert bad_prev.status_code == 200
    assert bad_prev.json()["valid"] is False

    # Valid roundtrip with carton dimensions
    good_manifest = {
        "schema_version": 1,
        "kind": "inventory_import",
        "items": [
            {
                "warehouse": wh["name"],
                "category": "装饰/挂画",
                "original_product_code": "DIM-001",
                "image": "images/a.png",
                "packagings": [
                    {
                        "stock_unit_type": "carton",
                        "packing_qty": 12,
                        "carton_count": 3,
                        "carton_length_cm": "50.5",
                        "carton_width_cm": 40,
                        "carton_height_cm": "30",
                    }
                ],
            }
        ],
    }
    good_zip = _make_zip_bytes(
        {
            "manifest.json": json.dumps(good_manifest, ensure_ascii=False).encode("utf-8"),
            "images/a.png": _make_image_bytes("PNG", (80, 120, 160)),
        }
    )
    good_prev = auth_client.post(
        "/api/data-transfer/import/preview",
        files={"file": ("good_dims.zip", good_zip, "application/zip")},
    )
    assert good_prev.status_code == 200
    assert good_prev.json()["valid"] is True
    assert good_prev.json()["items"][0]["packagings"][0]["carton_length_cm"] == "50.5"

    good_commit = auth_client.post(
        "/api/data-transfer/import/commit",
        files={"file": ("good_dims.zip", good_zip, "application/zip")},
    )
    assert good_commit.status_code == 200, good_commit.text

    exp_res = auth_client.post("/api/data-transfer/export", json={"format": "zip"})
    assert exp_res.status_code == 200
    with zipfile.ZipFile(BytesIO(exp_res.content)) as exported:
        exp_manifest = json.loads(exported.read("manifest.json").decode("utf-8"))
        assert exp_manifest["items"][0]["packagings"][0]["carton_length_cm"] == "50.5"
        assert exp_manifest["items"][0]["packagings"][0]["carton_width_cm"] == "40"
        assert exp_manifest["items"][0]["packagings"][0]["carton_height_cm"] == "30"
