"""Tests for Phase B vector index sync, legacy vector import, and visual outbound workbench."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
import sqlite3
import time

from fastapi.testclient import TestClient
import numpy as np
from PIL import Image

from app.main import create_app
from app.services.ai_outbound import (
    compare_quantities,
    extract_outbound_prefill_qty,
    merge_field_and_delivery,
    parse_carton_dimensions,
    parse_quantity_spec,
)
from app.services.ai_vectors import VECTOR_DIMENSION, VectorIndexManager, import_legacy_vectors
from tests.conftest import TEST_PASSWORD, TEST_USERNAME


def _make_image_bytes(color: tuple[int, int, int], *, fmt: str = "PNG", size: tuple[int, int] = (240, 240)) -> bytes:
    buf = BytesIO()
    Image.new("RGB", size, color).save(buf, format=fmt)
    return buf.getvalue()


def _unit_vector(hot_index: int) -> np.ndarray:
    vec = np.zeros(VECTOR_DIMENSION, dtype=np.dtype("<f4"))
    vec[hot_index] = 1.0
    return vec


def _login_client(app) -> TestClient:
    client = TestClient(app)
    res = client.post("/api/auth/login", json={"username": TEST_USERNAME, "password": TEST_PASSWORD})
    assert res.status_code == 200, res.text
    return client


def _create_product_with_image(
    client: TestClient,
    *,
    category_id: int,
    warehouse_id: int,
    color: tuple[int, int, int],
    packing_qty: int,
    initial_stock: int = 0,
    active: bool = True,
) -> dict:
    up = client.post(
        "/api/product-images",
        files={"file": ("item.png", _make_image_bytes(color), "image/png")},
    )
    assert up.status_code == 201, up.text
    prod = client.post(
        "/api/products",
        json={
            "category_id": category_id,
            "warehouse_id": warehouse_id,
            "image_path": up.json()["image_path"],
            "unit": "pcs",
            "size": "20*10cm",
            "packagings": [{"packing_qty": packing_qty}],
        },
    ).json()
    if initial_stock > 0:
        client.post(
            f"/api/products/{prod['id']}/stock/in",
            json={"product_packaging_id": prod["packagings"][0]["id"], "quantity": initial_stock},
        )
    if not active:
        client.post(f"/api/products/{prod['id']}/deactivate")
    return client.get(f"/api/products/{prod['id']}").json()


def test_outbound_auth_and_unconfigured_guards(client: TestClient, app) -> None:
    assert client.get("/api/ai/vectors/status").status_code == 401
    assert client.post("/api/ai/vectors/sync").status_code == 401
    assert (
        client.post(
            "/api/ai/outbound/tasks",
            files={"field_images": ("a.jpg", _make_image_bytes((10, 20, 30), fmt="JPEG"), "image/jpeg")},
        ).status_code
        == 401
    )

    with _login_client(app) as authed:
        assert authed.post("/api/ai/vectors/sync").status_code == 503
        res = authed.post(
            "/api/ai/outbound/tasks",
            files={"field_images": ("a.jpg", _make_image_bytes((10, 20, 30), fmt="JPEG"), "image/jpeg")},
        )
        assert res.status_code == 503


def test_legacy_vector_import_and_incremental_sync(settings_factory, tmp_path: Path) -> None:
    settings = settings_factory(ai_api_key="test-key", ai_base_url="https://mock.ai/v1")
    app = create_app(settings)

    with _login_client(app) as authed:
        wh = authed.post("/api/warehouses", json={"name": "一号仓"}).json()
        root = authed.post("/api/categories", json={"name": "陶瓷"}).json()
        child = authed.post("/api/categories", json={"name": "盘子", "parent_id": root["id"]}).json()

        p1 = _create_product_with_image(
            authed, category_id=child["id"], warehouse_id=wh["id"], color=(220, 30, 30), packing_qty=48
        )
        p2 = _create_product_with_image(
            authed, category_id=child["id"], warehouse_id=wh["id"], color=(30, 180, 30), packing_qty=72
        )

    # Create synthetic legacy xinmao_product_vectors_v1.sqlite matching p1 only
    legacy_db = tmp_path / "xinmao_product_vectors_v1.sqlite"
    conn = sqlite3.connect(str(legacy_db))
    conn.execute("CREATE TABLE products (product_code TEXT, image_sha256 TEXT, is_deleted INTEGER)")
    conn.execute("CREATE TABLE image_vectors (image_sha256 TEXT PRIMARY KEY, status TEXT, embedding BLOB)")
    conn.execute("INSERT INTO products VALUES (?, ?, 0)", (p1["product_code"], "sha_p1"))
    conn.execute("INSERT INTO image_vectors VALUES (?, 'succeeded', ?)", ("sha_p1", _unit_vector(5).tobytes()))
    conn.commit()
    conn.close()

    summary = import_legacy_vectors(
        legacy_db,
        session_factory=app.state.session_factory,
        uploads_dir=settings.uploads_dir,
        target_vectors_db=settings.ai_vectors_db_path,
        model_name=settings.ai_embed_model,
    )
    assert summary["imported"] == 1
    assert summary["skipped_no_legacy_match"] == 1
    assert summary["total_v3_images"] == 2

    # Idempotent second run
    summary2 = import_legacy_vectors(
        legacy_db,
        session_factory=app.state.session_factory,
        uploads_dir=settings.uploads_dir,
        target_vectors_db=settings.ai_vectors_db_path,
        model_name=settings.ai_embed_model,
    )
    assert summary2["imported"] == 0
    assert summary2["already_present"] == 1

    # Incremental sync embeds only p2 (1 call) and skips p1
    embed_calls: list[int] = []

    def fake_embed(jpeg_bytes: bytes) -> np.ndarray:
        embed_calls.append(len(jpeg_bytes))
        return _unit_vector(12)

    manager: VectorIndexManager = app.state.ai_vector_manager
    manager.start_incremental_sync(app.state.session_factory, embed_fn=fake_embed, background=False)
    assert len(embed_calls) == 1

    # Re-syncing with no new images performs 0 embed calls and skips both
    manager.start_incremental_sync(app.state.session_factory, embed_fn=fake_embed, background=False)
    assert len(embed_calls) == 1

    with app.state.session_factory() as db:
        status = manager.get_status(db)
        assert status["indexed_images"] == 2
        assert status["missing_images"] == 0
        assert status["skipped"] == 2
        assert status["succeeded"] == 0

        # Query vector close to p1 (dim 5) finds p1 first
        active_cands, _ = manager.search_both(db, _unit_vector(5), top_k=3)
        assert active_cands[0]["product_codes"] == [p1["product_code"]]

        # Query vector close to p2 (dim 12) finds p2 first
        active_cands2, _ = manager.search_both(db, _unit_vector(12), top_k=3)
        assert active_cands2[0]["product_codes"] == [p2["product_code"]]

    # Clearing p2 image causes next sync to prune the orphan vector
    with _login_client(app) as authed:
        cleared = authed.patch(f"/api/products/{p2['id']}", json={"image_path": None})
        assert cleared.status_code == 200
    manager.start_incremental_sync(app.state.session_factory, embed_fn=fake_embed, background=False)
    with app.state.session_factory() as db:
        status_after = manager.get_status(db)
        assert status_after["indexed_images"] == 1
        assert status_after["deleted_orphans"] == 1


def test_visual_outbound_pipeline_review_and_live_batch_stock_out(settings_factory) -> None:
    settings = settings_factory(ai_api_key="test-key", ai_base_url="https://mock.ai/v1")
    app = create_app(settings)

    with _login_client(app) as authed:
        wh = authed.post("/api/warehouses", json={"name": "一号仓"}).json()
        root = authed.post("/api/categories", json={"name": "陶瓷"}).json()
        child = authed.post("/api/categories", json={"name": "柠檬系列", "parent_id": root["id"]}).json()

        # p1: red-ish, 48pcs, stock 10; p2: green-ish, 72pcs, stock 8; p3: inactive blue-ish
        p1 = _create_product_with_image(
            authed,
            category_id=child["id"],
            warehouse_id=wh["id"],
            color=(230, 40, 40),
            packing_qty=48,
            initial_stock=10,
        )
        p2 = _create_product_with_image(
            authed,
            category_id=child["id"],
            warehouse_id=wh["id"],
            color=(40, 210, 40),
            packing_qty=72,
            initial_stock=8,
        )
        p3 = _create_product_with_image(
            authed,
            category_id=child["id"],
            warehouse_id=wh["id"],
            color=(40, 40, 220),
            packing_qty=18,
            initial_stock=3,
            active=False,
        )

    # Index all 3 images deterministically by dominant RGB channel
    def deterministic_embed(jpeg_bytes: bytes) -> np.ndarray:
        with Image.open(BytesIO(jpeg_bytes)) as img:
            arr = np.asarray(img.convert("RGB"), dtype=np.float32)
            mean_rgb = arr.mean(axis=(0, 1))
        vec = np.zeros(VECTOR_DIMENSION, dtype=np.dtype("<f4"))
        vec[0] = float(mean_rgb[0])
        vec[1] = float(mean_rgb[1])
        vec[2] = float(mean_rgb[2])
        return vec

    app.state.ai_vector_manager.start_incremental_sync(
        app.state.session_factory,
        embed_fn=deterministic_embed,
        background=False,
    )

    def fake_vl(kind: str, _img_path: Path) -> dict:
        if kind == "field":
            # Left half red, right half green + mixed duplicate code merged
            return {
                "items": [
                    {
                        "customer_code": "M26-1",
                        "field_qty": "2箱×48p",
                        "remark": "",
                        "bbox": [0, 0, 450, 1000],
                    },
                    {
                        "customer_code": "M26-34",
                        "field_qty": "3箱×72ps",
                        "remark": "",
                        "bbox": [550, 0, 1000, 1000],
                    },
                ]
            }
        return {
            "customer_name": "玉天",
            "delivery_no": "0066402",
            "items": [
                {"customer_code": "M26-1", "delivery_qty": "2箱×48", "remark": "47x47x51"},
                {"customer_code": "M26-34", "delivery_qty": "2箱×72", "remark": "完"},
            ],
        }

    app.state.ai_outbound_service.vl_fn = fake_vl
    app.state.ai_outbound_service.embed_fn = deterministic_embed

    # Build synthetic 400x200 field photo (left red, right green) + delivery sheet
    canvas = Image.new("RGB", (400, 200), (255, 255, 255))
    canvas.paste(Image.new("RGB", (180, 200), (230, 40, 40)), (0, 0))
    canvas.paste(Image.new("RGB", (180, 200), (40, 210, 40)), (220, 0))
    field_buf = BytesIO()
    canvas.save(field_buf, format="JPEG")
    delivery_bytes = _make_image_bytes((245, 245, 245), fmt="JPEG")

    with _login_client(app) as authed:
        created = authed.post(
            "/api/ai/outbound/tasks",
            files=[
                ("field_images", ("field.jpg", field_buf.getvalue(), "image/jpeg")),
                ("delivery_images", ("delivery.jpg", delivery_bytes, "image/jpeg")),
            ],
        )
        assert created.status_code == 200, created.text
        task_id = created.json()["task_id"]

        # Poll until ready
        session = None
        for _ in range(40):
            res = authed.get(f"/api/ai/outbound/tasks/{task_id}")
            assert res.status_code == 200
            session = res.json()
            if session["status"] == "ready":
                break
            time.sleep(0.05)
        assert session is not None and session["status"] == "ready"
        assert session["progress_percent"] == 100
        assert session["customer_name"] == "玉天"
        assert session["delivery_no"] == "0066402"
        assert len(session["items"]) == 2

        item1, item2 = session["items"]
        assert item1["comparison"]["status"] == "MATCH"
        assert item1["prefill_qty"] == {
            "cartons": 2,
            "packing_qty": 48,
            "loose_qty": None,
            "source": "delivery",
            "is_clearance": False,
            "is_split_carton": False,
            "raw_text": "2箱×48pcs",
        }
        assert item1["suggested_code"] == p1["product_code"]
        assert item1["active_candidates"][0]["products"][0]["packing_match"] is True

        # Delivery had 2 cartons vs field 3 cartons -> DIFF, with "完" marking clearance
        assert item2["comparison"]["status"] == "DIFF"
        assert item2["prefill_qty"] == {
            "cartons": 2,
            "packing_qty": 72,
            "loose_qty": None,
            "source": "delivery",
            "is_clearance": True,
            "is_split_carton": False,
            "raw_text": "2箱×72pcs",
        }
        assert item2["suggested_code"] == p2["product_code"]

        split_parsed = extract_outbound_prefill_qty("", "10箱×24pcs+1箱×21pcs(完欠1个)")
        assert split_parsed == {
            "cartons": 11,
            "packing_qty": 24,
            "loose_qty": None,
            "source": "delivery",
            "is_clearance": True,
            "is_split_carton": True,
            "raw_text": "10箱×24pcs+1箱×21pcs(完欠1个)",
        }
        assert any(
            p["product_code"] == p3["product_code"]
            for grp in item2["inactive_candidates"]
            for p in grp["products"]
        )

        # Confirm item1 & item2
        up1 = authed.patch(
            f"/api/ai/outbound/tasks/{task_id}/items/{item1['item_id']}",
            json={"formal_code": p1["product_code"], "match_confirmed": True},
        )
        assert up1.status_code == 200
        assert up1.json()["items"][0]["selected_product"]["product_id"] == p1["id"]

        up2 = authed.patch(
            f"/api/ai/outbound/tasks/{task_id}/items/{item2['item_id']}",
            json={"formal_code": p2["product_code"], "match_confirmed": True},
        )
        assert up2.status_code == 200

        # Recrop item2 onto red left side -> switches top suggestion to p1
        recrop = authed.post(
            f"/api/ai/outbound/tasks/{task_id}/items/{item2['item_id']}/recrop",
            json={"source_image": "originals/field/001.jpg", "bbox": [0, 0, 400, 1000]},
        )
        assert recrop.status_code == 200
        assert recrop.json()["items"][1]["suggested_code"] == p1["product_code"]
        assert recrop.json()["items"][1]["match_confirmed"] is False

        # Re-bind item2 to p2, add & delete a manual line, check file serving & traversal guard
        authed.patch(
            f"/api/ai/outbound/tasks/{task_id}/items/{item2['item_id']}",
            json={"formal_code": p2["product_code"], "match_confirmed": True},
        )
        added = authed.post(
            f"/api/ai/outbound/tasks/{task_id}/items",
            json={"customer_code": "EXTRA-1", "delivery_qty": "1箱×12pcs"},
        )
        assert added.status_code == 200
        extra_id = added.json()["items"][-1]["item_id"]
        assert authed.delete(f"/api/ai/outbound/tasks/{task_id}/items/{extra_id}").status_code == 200
        assert authed.get(f"/api/ai/outbound/tasks/{task_id}/files/{item1['crop_image']}").status_code == 200
        assert authed.get(f"/api/ai/outbound/tasks/{task_id}/files/../../inventory.db").status_code == 404

        # Commit batch outbound via standard v3 endpoint using matched packaging & prefill quantities
        final_task = authed.get(f"/api/ai/outbound/tasks/{task_id}").json()
        commit_items = []
        for it in final_task["items"]:
            sel = it["selected_product"]
            pkg = next(pk for pk in sel["packagings"] if pk["packing_qty"] == it["prefill_qty"]["packing_qty"])
            commit_items.append(
                {
                    "product_id": sel["product_id"],
                    "product_packaging_id": pkg["id"],
                    "quantity": it["prefill_qty"]["cartons"],
                }
            )
        commit_res = authed.post(
            "/api/inventory/batch-outbound/commit",
            json={"items": commit_items, "remark": "客户：玉天 送货单 0066402"},
        )
        assert commit_res.status_code == 200
        assert commit_res.json() == {"movement_count": 2, "total_cartons": 4, "total_loose_qty": 0}
        assert authed.get(f"/api/products/{p1['id']}").json()["total_carton_count"] == 8
        assert authed.get(f"/api/products/{p2['id']}").json()["total_carton_count"] == 6


def test_visual_outbound_order_0066506_retry_is_idempotent(settings_factory) -> None:
    settings = settings_factory(ai_api_key="test-key", ai_base_url="https://mock.ai/v1")
    app = create_app(settings)

    with _login_client(app) as authed:
        wh = authed.post("/api/warehouses", json={"name": "虎跳仓"}).json()
        root = authed.post("/api/categories", json={"name": "陶瓷"}).json()
        child = authed.post("/api/categories", json={"name": "花瓶花盆", "parent_id": root["id"]}).json()

        p1 = _create_product_with_image(
            authed,
            category_id=child["id"],
            warehouse_id=wh["id"],
            color=(230, 40, 40),
            packing_qty=48,
            initial_stock=10,
        )
        p2 = _create_product_with_image(
            authed,
            category_id=child["id"],
            warehouse_id=wh["id"],
            color=(40, 210, 40),
            packing_qty=72,
            initial_stock=8,
        )

    def deterministic_embed(jpeg_bytes: bytes) -> np.ndarray:
        with Image.open(BytesIO(jpeg_bytes)) as img:
            arr = np.asarray(img.convert("RGB"), dtype=np.float32)
            mean_rgb = arr.mean(axis=(0, 1))
        vec = np.zeros(VECTOR_DIMENSION, dtype=np.dtype("<f4"))
        vec[0] = float(mean_rgb[0])
        vec[1] = float(mean_rgb[1])
        vec[2] = float(mean_rgb[2])
        return vec

    app.state.ai_vector_manager.start_incremental_sync(
        app.state.session_factory,
        embed_fn=deterministic_embed,
        background=False,
    )

    def fake_vl(kind: str, _img_path: Path) -> dict:
        if kind == "field":
            return {
                "items": [
                    {
                        "customer_code": "M26-1",
                        "field_qty": "2箱×48p",
                        "remark": "",
                        "bbox": [0, 0, 450, 1000],
                    },
                    {
                        "customer_code": "M26-34",
                        "field_qty": "2箱×72ps",
                        "remark": "",
                        "bbox": [550, 0, 1000, 1000],
                    },
                ]
            }
        return {
            "customer_name": "玉天",
            "delivery_no": "0066506",
            "items": [
                {"customer_code": "M26-1", "delivery_qty": "2箱×48", "remark": "47x47x51"},
                {"customer_code": "M26-34", "delivery_qty": "2箱×72", "remark": "完"},
            ],
        }

    app.state.ai_outbound_service.vl_fn = fake_vl
    app.state.ai_outbound_service.embed_fn = deterministic_embed

    canvas = Image.new("RGB", (400, 200), (255, 255, 255))
    canvas.paste(Image.new("RGB", (180, 200), (230, 40, 40)), (0, 0))
    canvas.paste(Image.new("RGB", (180, 200), (40, 210, 40)), (220, 0))
    field_buf = BytesIO()
    canvas.save(field_buf, format="JPEG")
    delivery_bytes = _make_image_bytes((245, 245, 245), fmt="JPEG")

    with _login_client(app) as authed:
        created = authed.post(
            "/api/ai/outbound/tasks",
            files=[
                ("field_images", ("field.jpg", field_buf.getvalue(), "image/jpeg")),
                ("delivery_images", ("delivery.jpg", delivery_bytes, "image/jpeg")),
            ],
        )
        assert created.status_code == 200, created.text
        task_id = created.json()["task_id"]

        session = None
        for _ in range(40):
            res = authed.get(f"/api/ai/outbound/tasks/{task_id}")
            assert res.status_code == 200
            session = res.json()
            if session["status"] == "ready":
                break
            time.sleep(0.05)
        assert session is not None and session["status"] == "ready"
        assert session["delivery_no"] == "0066506"

        item1, item2 = session["items"]
        assert authed.patch(
            f"/api/ai/outbound/tasks/{task_id}/items/{item1['item_id']}",
            json={"formal_code": p1["product_code"], "match_confirmed": True},
        ).status_code == 200
        assert authed.patch(
            f"/api/ai/outbound/tasks/{task_id}/items/{item2['item_id']}",
            json={"formal_code": p2["product_code"], "match_confirmed": True},
        ).status_code == 200

        final_task = authed.get(f"/api/ai/outbound/tasks/{task_id}").json()
        assert final_task["commit_record"] is None
        commit_items = []
        for it in final_task["items"]:
            sel = it["selected_product"]
            pkg = next(pk for pk in sel["packagings"] if pk["packing_qty"] == it["prefill_qty"]["packing_qty"])
            commit_items.append(
                {
                    "product_id": sel["product_id"],
                    "product_packaging_id": pkg["id"],
                    "quantity": it["prefill_qty"]["cartons"],
                }
            )

        movements_before = authed.get("/api/inventory-movements?page_size=100").json()["total"]
        remark = "客户：玉天 送货单 0066506"

        # 1. First commit succeeds
        first = authed.post(
            "/api/inventory/batch-outbound/commit",
            json={
                "items": commit_items,
                "remark": remark,
                "outbound_task_id": task_id,
            },
        )
        assert first.status_code == 200
        assert first.json() == {"movement_count": 2, "total_cartons": 4, "total_loose_qty": 0}
        assert authed.get(f"/api/products/{p1['id']}").json()["total_carton_count"] == 8
        assert authed.get(f"/api/products/{p2['id']}").json()["total_carton_count"] == 6
        assert authed.get("/api/inventory-movements?page_size=100").json()["total"] == movements_before + 2

        committed_task = authed.get(f"/api/ai/outbound/tasks/{task_id}").json()
        assert committed_task["commit_record"] is not None
        assert committed_task["commit_record"]["movement_count"] == 2
        assert committed_task["commit_record"]["total_cartons"] == 4
        assert committed_task["commit_record"]["committed_at"]

        # 2. Retry #1 (exact same payload & outbound_task_id, simulating network timeout retry)
        retry1 = authed.post(
            "/api/inventory/batch-outbound/commit",
            json={
                "items": commit_items,
                "remark": remark,
                "outbound_task_id": task_id,
            },
        )
        assert retry1.status_code == 200
        assert retry1.json() == {"movement_count": 2, "total_cartons": 4, "total_loose_qty": 0}
        assert authed.get(f"/api/products/{p1['id']}").json()["total_carton_count"] == 8
        assert authed.get(f"/api/products/{p2['id']}").json()["total_carton_count"] == 6
        assert authed.get("/api/inventory-movements?page_size=100").json()["total"] == movements_before + 2

        # 3. Retry #2 (reversed items order + new idempotency_key, simulating page refresh / modal reopen)
        retry2 = authed.post(
            "/api/inventory/batch-outbound/commit",
            json={
                "items": list(reversed(commit_items)),
                "remark": remark,
                "idempotency_key": "client-reopen-key",
                "outbound_task_id": task_id,
            },
        )
        assert retry2.status_code == 200
        assert retry2.json() == {"movement_count": 2, "total_cartons": 4, "total_loose_qty": 0}
        assert authed.get(f"/api/products/{p1['id']}").json()["total_carton_count"] == 8
        assert authed.get(f"/api/products/{p2['id']}").json()["total_carton_count"] == 6
        assert authed.get("/api/inventory-movements?page_size=100").json()["total"] == movements_before + 2

        # 4. Retry #3 (same outbound_task_id, modified quantity -> 409 conflict, no stock/movement change)
        tampered_items = [dict(commit_items[0], quantity=commit_items[0]["quantity"] + 1), commit_items[1]]
        retry3 = authed.post(
            "/api/inventory/batch-outbound/commit",
            json={
                "items": tampered_items,
                "remark": remark,
                "outbound_task_id": task_id,
            },
        )
        assert retry3.status_code == 409
        assert authed.get(f"/api/products/{p1['id']}").json()["total_carton_count"] == 8
        assert authed.get(f"/api/products/{p2['id']}").json()["total_carton_count"] == 6
        assert authed.get("/api/inventory-movements?page_size=100").json()["total"] == movements_before + 2

        # 5. Post-commit edits to the task are rejected with 409
        assert (
            authed.patch(
                f"/api/ai/outbound/tasks/{task_id}/items/{item1['item_id']}",
                json={"match_confirmed": False},
            ).status_code
            == 409
        )
        assert (
            authed.post(
                f"/api/ai/outbound/tasks/{task_id}/items",
                json={"customer_code": "EXTRA-0066506", "delivery_qty": "1箱×12pcs"},
            ).status_code
            == 409
        )
        assert (
            authed.delete(
                f"/api/ai/outbound/tasks/{task_id}/items/{item1['item_id']}",
            ).status_code
            == 409
        )

    # 6. Recreate app on the same test DB (simulating container/server restart) and retry commit
    restarted_app = create_app(settings)
    with _login_client(restarted_app) as restarted_authed:
        retry_after_restart = restarted_authed.post(
            "/api/inventory/batch-outbound/commit",
            json={
                "items": commit_items,
                "remark": remark,
                "outbound_task_id": task_id,
            },
        )
        assert retry_after_restart.status_code == 200
        assert retry_after_restart.json() == {"movement_count": 2, "total_cartons": 4, "total_loose_qty": 0}
        assert restarted_authed.get(f"/api/products/{p1['id']}").json()["total_carton_count"] == 8
        assert restarted_authed.get(f"/api/products/{p2['id']}").json()["total_carton_count"] == 6
        assert (
            restarted_authed.get("/api/inventory-movements?page_size=100").json()["total"]
            == movements_before + 2
        )


def test_visual_outbound_loose_qty_parsing_and_comparison() -> None:
    parsed_pcs = parse_quantity_spec("50pcs")
    assert parsed_pcs.is_loose is True
    assert parsed_pcs.loose_qty == 50
    assert parsed_pcs.unit == "pcs"
    assert parsed_pcs.total == 50

    parsed_zh = parse_quantity_spec("100个")
    assert parsed_zh.is_loose is True
    assert parsed_zh.loose_qty == 100
    assert parsed_zh.unit == "pcs"

    cmp_match = compare_quantities("50pcs", "50个")
    assert cmp_match.status == "MATCH"
    assert cmp_match.field_total == 50
    assert cmp_match.delivery_total == 50

    cmp_diff = compare_quantities("60set", "45set")
    assert cmp_diff.status == "DIFF"
    assert "少发 15set" in cmp_diff.primary_label

    prefill = extract_outbound_prefill_qty("50pcs", "40pcs")
    assert prefill == {
        "cartons": None,
        "packing_qty": None,
        "loose_qty": 40,
        "source": "delivery",
        "is_clearance": False,
        "is_split_carton": False,
        "raw_text": "40pcs",
    }


def test_merge_field_and_delivery_n4100019_shorthand_and_fuzzy_cases() -> None:
    field_items = [
        {
            "customer_code": "UNKNOWN_1",
            "field_qty": "2箱×12pcs",
            "remark": "-17",
            "crop_image": "crops/001.jpg",
        },
        {
            "customer_code": "UNKNOWN_2",
            "field_qty": "2箱×8pcs",
            "remark": "-33; 完",
            "crop_image": "crops/002.jpg",
        },
        {
            "customer_code": "XM1O-99",
            "field_qty": "2箱×48pcs",
            "remark": "",
            "crop_image": "crops/003.jpg",
        },
        {
            "customer_code": "XMI0-100",
            "field_qty": "2箱×48pcs",
            "remark": "",
            "crop_image": "crops/004.jpg",
        },
        {
            "customer_code": "am10-103",
            "field_qty": "2箱×36pcs",
            "remark": "单色",
            "crop_image": "crops/005.jpg",
        },
        # Two ambiguous field items sharing tail -99 and qty 2x48 MUST NOT falsely merge
        {"customer_code": "A-88", "field_qty": "1箱×10pcs", "remark": "", "crop_image": "crops/006.jpg"},
        {"customer_code": "B-88", "field_qty": "1箱×10pcs", "remark": "", "crop_image": "crops/007.jpg"},
    ]
    delivery_items = [
        {"customer_code": "xm10-103", "delivery_qty": "2箱×36", "remark": "50×50×50"},
        {"customer_code": "xm10-99", "delivery_qty": "2箱×48", "remark": "40×29×44"},
        {"customer_code": "xm10-100", "delivery_qty": "2箱×48", "remark": "40×29×44"},
        {"customer_code": "-33", "delivery_qty": "2箱×8", "remark": "70×35×28"},
        {"customer_code": "-17", "delivery_qty": "2箱×12", "remark": "49×40×21"},
        {"customer_code": "C-88", "delivery_qty": "1箱×10", "remark": ""},
    ]

    merged = merge_field_and_delivery(field_items, delivery_items)
    # First 5 field items should all merge 1-to-1 cleanly without phantom delivery rows
    assert [(m["customer_code"], m["field_qty"], m["delivery_qty"], m["remark"]) for m in merged[:5]] == [
        ("-17", "2箱×12pcs", "2箱×12pcs", "49×40×21"),
        ("-33", "2箱×8pcs", "2箱×8pcs", "完; 70×35×28"),
        ("xm10-99", "2箱×48pcs", "2箱×48pcs", "40×29×44"),
        ("xm10-100", "2箱×48pcs", "2箱×48pcs", "40×29×44"),
        ("xm10-103", "2箱×36pcs", "2箱×36pcs", "单色; 50×50×50"),
    ]
    # Ambiguous A-88 / B-88 / C-88 remain separated for manual check
    assert merged[5]["customer_code"] == "A-88"
    assert "出库单未见此款" in merged[5]["remark"]
    assert merged[6]["customer_code"] == "B-88"
    assert "出库单未见此款" in merged[6]["remark"]
    assert len(merged) == 8
    assert merged[7]["customer_code"] == "C-88"
    assert "现场下单图未见此款" in merged[7]["remark"]


def test_parse_carton_dimensions() -> None:
    assert parse_carton_dimensions("49×40×21") == {
        "carton_length_cm": "49",
        "carton_width_cm": "40",
        "carton_height_cm": "21",
    }
    assert parse_carton_dimensions("50x50.5x30cm") == {
        "carton_length_cm": "50",
        "carton_width_cm": "50.5",
        "carton_height_cm": "30",
    }
    assert parse_carton_dimensions("40.5*29*44; 现场下单图未见此款") == {
        "carton_length_cm": "40.5",
        "carton_width_cm": "29",
        "carton_height_cm": "44",
    }
    assert parse_carton_dimensions("2箱×48pcs") is None
    assert parse_carton_dimensions("0×10×10") is None


def test_batch_outbound_commit_backfills_carton_dimensions(auth_client: TestClient) -> None:
    wh = auth_client.post("/api/warehouses", json={"name": "回填仓"}).json()
    root = auth_client.post("/api/categories", json={"name": "容器"}).json()
    child = auth_client.post("/api/categories", json={"name": "罐子", "parent_id": root["id"]}).json()

    p_carton = auth_client.post(
        "/api/products",
        json={
            "category_id": child["id"],
            "warehouse_id": wh["id"],
            "unit": "pcs",
            "packagings": [{"stock_unit_type": "carton", "packing_qty": 12}],
        },
    ).json()
    pkg_carton_id = p_carton["packagings"][0]["id"]
    auth_client.post(
        f"/api/products/{p_carton['id']}/stock/in",
        json={"product_packaging_id": pkg_carton_id, "quantity": 10},
    )

    p_loose = auth_client.post(
        "/api/products",
        json={
            "category_id": child["id"],
            "warehouse_id": wh["id"],
            "unit": "pcs",
            "packagings": [{"stock_unit_type": "loose", "packing_qty": None}],
        },
    ).json()
    pkg_loose_id = p_loose["packagings"][0]["id"]
    auth_client.post(
        f"/api/products/{p_loose['id']}/stock/in",
        json={"stock_unit_type": "loose", "quantity": 50},
    )

    prev = auth_client.post(
        "/api/inventory/batch-outbound/preview",
        json={"product_ids": [p_carton["id"], p_loose["id"]]},
    )
    assert prev.status_code == 200
    assert prev.json()["products"][0]["packagings"][0]["carton_length_cm"] is None

    # Reject dimensions on loose packaging
    bad_loose = auth_client.post(
        "/api/inventory/batch-outbound/commit",
        json={
            "items": [
                {
                    "product_id": p_loose["id"],
                    "product_packaging_id": pkg_loose_id,
                    "quantity": 5,
                    "carton_length_cm": "10",
                    "carton_width_cm": "10",
                    "carton_height_cm": "10",
                }
            ]
        },
    )
    assert bad_loose.status_code == 422

    # Commit carton outbound + backfill dimensions + verify idempotent replay
    payload = {
        "items": [
            {
                "product_id": p_carton["id"],
                "product_packaging_id": pkg_carton_id,
                "quantity": 2,
                "carton_length_cm": "49",
                "carton_width_cm": "40",
                "carton_height_cm": "21",
            }
        ],
        "remark": "送货单 N4100019",
        "idempotency_key": "backfill-idem-1",
    }
    commit_res = auth_client.post("/api/inventory/batch-outbound/commit", json=payload)
    assert commit_res.status_code == 200, commit_res.text
    assert commit_res.json() == {"movement_count": 1, "total_cartons": 2, "total_loose_qty": 0}

    reloaded = auth_client.get(f"/api/products/{p_carton['id']}").json()
    assert reloaded["total_carton_count"] == 8
    assert reloaded["packagings"][0]["carton_length_cm"] == "49.00"
    assert reloaded["packagings"][0]["carton_width_cm"] == "40.00"
    assert reloaded["packagings"][0]["carton_height_cm"] == "21.00"

    replay = auth_client.post("/api/inventory/batch-outbound/commit", json=payload)
    assert replay.status_code == 200
    assert replay.json() == {"movement_count": 1, "total_cartons": 2, "total_loose_qty": 0}
    assert auth_client.get(f"/api/products/{p_carton['id']}").json()["total_carton_count"] == 8
