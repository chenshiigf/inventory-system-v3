"""Tests for stock IN/OUT/ADJUST, batch outbound, Beijing date filter, and original code search."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

from fastapi.testclient import TestClient

from app.models import InventoryMovement
from tests.conftest import TEST_PASSWORD, TEST_USERNAME


def _create_product(auth_client: TestClient, *, original_code: str | None = None) -> dict:
    wh = auth_client.post("/api/warehouses", json={"name": "测试仓"}).json()
    root = auth_client.post("/api/categories", json={"name": "大类"}).json()
    child = auth_client.post("/api/categories", json={"name": "小类", "parent_id": root["id"]}).json()
    return auth_client.post(
        "/api/products",
        json={
            "category_id": child["id"],
            "warehouse_id": wh["id"],
            "original_product_code": original_code,
            "unit": "pcs",
            "packagings": [{"packing_qty": 12}],
        },
    ).json()


def test_stock_in_out_adjust_and_batch_outbound(auth_client: TestClient) -> None:
    prod = _create_product(auth_client, original_code="LEGACY-88")
    pid = prod["id"]
    pack1_id = prod["packagings"][0]["id"]

    # IN existing packaging
    in1 = auth_client.post(
        f"/api/products/{pid}/stock/in",
        json={"product_packaging_id": pack1_id, "quantity": 10, "remark": "首单入库"},
    )
    assert in1.status_code == 201
    assert in1.json()["after_carton_count"] == 10

    # IN with new packing_qty auto-creates packaging
    in2 = auth_client.post(
        f"/api/products/{pid}/stock/in",
        json={"packing_qty": 24, "quantity": 4},
    )
    assert in2.status_code == 201
    pack2_id = in2.json()["product_packaging_id"]
    assert pack2_id != pack1_id

    # OUT beyond current stock is allowed and creates negative stock
    out_neg = auth_client.post(
        f"/api/products/{pid}/stock/out",
        json={"product_packaging_id": pack2_id, "quantity": 5, "remark": "超发"},
    )
    assert out_neg.status_code == 201
    assert out_neg.json()["before_carton_count"] == 4
    assert out_neg.json()["after_carton_count"] == -1

    # Filter products by negative stock
    neg_list = auth_client.get("/api/products?stock_max=-1").json()
    assert neg_list["total"] == 0  # total_carton_count = 10 + (-1) = 9 > -1

    # OUT back up via IN so subsequent assertions start from clean positive stock (4 cartons)
    restock = auth_client.post(
        f"/api/products/{pid}/stock/in",
        json={"product_packaging_id": pack2_id, "quantity": 5},
    )
    assert restock.status_code == 201
    assert restock.json()["after_carton_count"] == 4

    # OUT valid
    out1 = auth_client.post(
        f"/api/products/{pid}/stock/out",
        json={"product_packaging_id": pack1_id, "quantity": 3},
    )
    assert out1.status_code == 201
    assert out1.json()["after_carton_count"] == 7

    # Batch outbound preview & atomic rollback / commit (including going negative)
    preview = auth_client.post(
        "/api/inventory/batch-outbound/preview",
        json={"product_ids": [pid]},
    )
    assert preview.status_code == 200
    assert len(preview.json()["products"][0]["packagings"]) == 2

    # Second line references non-existent packaging -> whole batch rolls back, first line NOT deducted
    bad_batch = auth_client.post(
        "/api/inventory/batch-outbound/commit",
        json={
            "items": [
                {"product_id": pid, "product_packaging_id": pack1_id, "quantity": 2},
                {"product_id": pid, "product_packaging_id": 999999, "quantity": 1},
            ],
            "remark": "装柜",
        },
    )
    assert bad_batch.status_code == 409
    assert auth_client.get(f"/api/products/{pid}").json()["total_carton_count"] == 11

    ok_batch = auth_client.post(
        "/api/inventory/batch-outbound/commit",
        json={
            "items": [
                {"product_id": pid, "product_packaging_id": pack1_id, "quantity": 2},
                {"product_id": pid, "product_packaging_id": pack2_id, "quantity": 5},
            ],
            "remark": "整批出货允许负库存",
        },
    )
    assert ok_batch.status_code == 200
    assert ok_batch.json() == {"movement_count": 2, "total_cartons": 7, "total_loose_qty": 0}
    after_batch = auth_client.get(f"/api/products/{pid}").json()
    assert after_batch["total_carton_count"] == 4  # pack1=5, pack2=-1

    # Deactivate: IN/OUT rejected, ADJUST to negative & back to 0 still allowed!
    auth_client.post(f"/api/products/{pid}/deactivate")
    assert (
        auth_client.post(
            f"/api/products/{pid}/stock/in",
            json={"product_packaging_id": pack1_id, "quantity": 1},
        ).status_code
        == 409
    )
    assert (
        auth_client.post(
            f"/api/products/{pid}/stock/adjust",
            json={"product_packaging_id": pack1_id, "actual_carton_count": 0, "remark": "   "},
        ).status_code
        == 422
    )
    adj_neg = auth_client.post(
        f"/api/products/{pid}/stock/adjust",
        json={"product_packaging_id": pack1_id, "actual_carton_count": -2, "remark": "停用负盘点"},
    )
    assert adj_neg.status_code == 201
    assert adj_neg.json()["quantity"] == 7
    assert adj_neg.json()["after_carton_count"] == -2

    # Product total stock is now -3 (< 0), so stock_max=-1 finds it (with status=inactive)
    assert auth_client.get("/api/products?status=inactive&stock_max=-1").json()["total"] == 1

    adj_zero = auth_client.post(
        f"/api/products/{pid}/stock/adjust",
        json={"product_packaging_id": pack1_id, "actual_carton_count": 0, "remark": "停用清零"},
    )
    assert adj_zero.status_code == 201
    assert adj_zero.json()["quantity"] == 2
    assert adj_zero.json()["after_carton_count"] == 0

    # Delete empty packaging preserves movement snapshots with product_packaging_id=None
    auth_client.patch(
        f"/api/products/{pid}",
        json={"packagings": [{"id": pack2_id, "packing_qty": 24}]},
    )
    history = auth_client.get(f"/api/inventory-movements?product_id={pid}").json()
    assert history["total"] == 9
    assert any(
        row["product_packaging_id"] is None and row["packing_qty_snapshot"] == 12
        for row in history["items"]
    )


def test_movements_beijing_timezone_date_filter_and_original_code_search(
    auth_client: TestClient,
    db_session,
) -> None:
    prod = _create_product(auth_client, original_code="OLD-TZ-99")
    pid = prod["id"]
    pack_id = prod["packagings"][0]["id"]

    # Insert two movements straddling UTC midnight / Beijing 08:00 and Beijing midnight:
    # 1) 2026-12-03 15:30:00 UTC == 2026-12-03 23:30:00 Beijing
    # 2) 2026-12-03 16:30:00 UTC == 2026-12-04 00:30:00 Beijing
    m_dec3 = InventoryMovement(
        product_id=pid,
        product_packaging_id=pack_id,
        warehouse_id=prod["warehouse_id"],
        movement_type="IN",
        quantity=1,
        before_carton_count=0,
        after_carton_count=1,
        packing_qty_snapshot=12,
        unit_snapshot="pcs",
        remark="before-beijing-midnight",
        created_at=datetime(2026, 12, 3, 15, 30, 0),
    )
    m_dec4 = InventoryMovement(
        product_id=pid,
        product_packaging_id=pack_id,
        warehouse_id=prod["warehouse_id"],
        movement_type="IN",
        quantity=2,
        before_carton_count=1,
        after_carton_count=3,
        packing_qty_snapshot=12,
        unit_snapshot="pcs",
        remark="after-beijing-midnight",
        created_at=datetime(2026, 12, 3, 16, 30, 0),
    )
    db_session.add_all([m_dec3, m_dec4])
    db_session.commit()

    # Filtering 2026-12-04 in Beijing time must include 16:30Z and exclude 15:30Z
    dec4_res = auth_client.get(
        "/api/inventory-movements?start_date=2026-12-04&end_date=2026-12-04"
    ).json()
    assert dec4_res["total"] == 1
    assert dec4_res["items"][0]["remark"] == "after-beijing-midnight"

    dec3_res = auth_client.get(
        "/api/inventory-movements?start_date=2026-12-03&end_date=2026-12-03"
    ).json()
    assert dec3_res["total"] == 1
    assert dec3_res["items"][0]["remark"] == "before-beijing-midnight"

    # Search by original_product_code
    by_orig = auth_client.get("/api/inventory-movements?search=TZ-99").json()
    assert by_orig["total"] == 2
    assert by_orig["items"][0]["original_product_code"] == "OLD-TZ-99"


def test_batch_outbound_idempotency_conflict_and_concurrency(auth_client: TestClient, app) -> None:
    prod = _create_product(auth_client, original_code="IDEMP-1")
    pid = prod["id"]
    pack_id = prod["packagings"][0]["id"]

    in_res = auth_client.post(
        f"/api/products/{pid}/stock/in",
        json={"product_packaging_id": pack_id, "quantity": 10},
    )
    assert in_res.status_code == 201
    movements_before = auth_client.get(f"/api/inventory-movements?product_id={pid}").json()["total"]

    # 1. Failed commit must not poison the idempotency_key
    bad = auth_client.post(
        "/api/inventory/batch-outbound/commit",
        json={
            "items": [
                {"product_id": pid, "product_packaging_id": pack_id, "quantity": 3},
                {"product_id": pid, "product_packaging_id": 999999, "quantity": 1},
            ],
            "remark": "失败重试验证",
            "idempotency_key": "batch-key-1",
        },
    )
    assert bad.status_code == 409
    assert auth_client.get(f"/api/products/{pid}").json()["total_carton_count"] == 10

    # 2. First valid commit with the same key succeeds
    first = auth_client.post(
        "/api/inventory/batch-outbound/commit",
        json={
            "items": [{"product_id": pid, "product_packaging_id": pack_id, "quantity": 3}],
            "remark": "失败重试验证",
            "idempotency_key": "batch-key-1",
        },
    )
    assert first.status_code == 200
    assert first.json() == {"movement_count": 1, "total_cartons": 3, "total_loose_qty": 0}
    assert auth_client.get(f"/api/products/{pid}").json()["total_carton_count"] == 7
    assert (
        auth_client.get(f"/api/inventory-movements?product_id={pid}").json()["total"]
        == movements_before + 1
    )

    # 3. Retrying exact same payload with same key replays stored result with no extra deduction
    replay = auth_client.post(
        "/api/inventory/batch-outbound/commit",
        json={
            "items": [{"product_id": pid, "product_packaging_id": pack_id, "quantity": 3}],
            "remark": "失败重试验证",
            "idempotency_key": "batch-key-1",
        },
    )
    assert replay.status_code == 200
    assert replay.json() == {"movement_count": 1, "total_cartons": 3, "total_loose_qty": 0}
    assert auth_client.get(f"/api/products/{pid}").json()["total_carton_count"] == 7
    assert (
        auth_client.get(f"/api/inventory-movements?product_id={pid}").json()["total"]
        == movements_before + 1
    )

    # 4. Same key with modified quantity or remark returns 409 conflict without touching stock
    diff_qty = auth_client.post(
        "/api/inventory/batch-outbound/commit",
        json={
            "items": [{"product_id": pid, "product_packaging_id": pack_id, "quantity": 4}],
            "remark": "失败重试验证",
            "idempotency_key": "batch-key-1",
        },
    )
    assert diff_qty.status_code == 409
    diff_remark = auth_client.post(
        "/api/inventory/batch-outbound/commit",
        json={
            "items": [{"product_id": pid, "product_packaging_id": pack_id, "quantity": 3}],
            "remark": "另一条备注",
            "idempotency_key": "batch-key-1",
        },
    )
    assert diff_remark.status_code == 409
    assert auth_client.get(f"/api/products/{pid}").json()["total_carton_count"] == 7
    assert (
        auth_client.get(f"/api/inventory-movements?product_id={pid}").json()["total"]
        == movements_before + 1
    )

    # 5. Concurrent duplicate submissions with same key deduct stock only once
    def _submit_concurrent() -> tuple[int, dict]:
        with TestClient(app) as c:
            login = c.post(
                "/api/auth/login",
                json={"username": TEST_USERNAME, "password": TEST_PASSWORD},
            )
            assert login.status_code == 200
            resp = c.post(
                "/api/inventory/batch-outbound/commit",
                json={
                    "items": [{"product_id": pid, "product_packaging_id": pack_id, "quantity": 2}],
                    "remark": "并发重复提交",
                    "idempotency_key": "concurrent-batch-key",
                },
            )
            return resp.status_code, resp.json()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: _submit_concurrent(), range(2)))

    assert results == [
        (200, {"movement_count": 1, "total_cartons": 2, "total_loose_qty": 0}),
        (200, {"movement_count": 1, "total_cartons": 2, "total_loose_qty": 0}),
    ]
    assert auth_client.get(f"/api/products/{pid}").json()["total_carton_count"] == 5
    assert (
        auth_client.get(f"/api/inventory-movements?product_id={pid}").json()["total"]
        == movements_before + 2
    )


def test_loose_stock_lifecycle_and_mixed_batch_outbound(auth_client: TestClient) -> None:
    wh = auth_client.post("/api/warehouses", json={"name": "散货测试仓"}).json()
    root = auth_client.post("/api/categories", json={"name": "散货大类"}).json()
    child = auth_client.post("/api/categories", json={"name": "散货小类", "parent_id": root["id"]}).json()

    # Reject invalid loose packaging definitions
    bad_loose_qty = auth_client.post(
        "/api/products",
        json={
            "category_id": child["id"],
            "warehouse_id": wh["id"],
            "packagings": [{"stock_unit_type": "loose", "packing_qty": 12}],
        },
    )
    assert bad_loose_qty.status_code == 422

    bad_dup_loose = auth_client.post(
        "/api/products",
        json={
            "category_id": child["id"],
            "warehouse_id": wh["id"],
            "packagings": [
                {"stock_unit_type": "loose", "packing_qty": None},
                {"stock_unit_type": "loose", "packing_qty": None},
            ],
        },
    )
    assert bad_dup_loose.status_code == 422

    # Create carton product, then add loose stock via IN(stock_unit_type="loose")
    prod = auth_client.post(
        "/api/products",
        json={
            "category_id": child["id"],
            "warehouse_id": wh["id"],
            "unit": "pcs",
            "packagings": [{"stock_unit_type": "carton", "packing_qty": 24}],
        },
    ).json()
    pid = prod["id"]
    carton_pkg_id = prod["packagings"][0]["id"]

    # Loose OUT before loose bucket exists -> 422
    no_loose_out = auth_client.post(
        f"/api/products/{pid}/stock/out",
        json={"stock_unit_type": "loose", "quantity": 5},
    )
    assert no_loose_out.status_code == 422

    # First loose IN auto-creates single loose bucket
    in_loose_1 = auth_client.post(
        f"/api/products/{pid}/stock/in",
        json={"stock_unit_type": "loose", "quantity": 100, "remark": "散件采购"},
    )
    assert in_loose_1.status_code == 201
    mv1 = in_loose_1.json()
    loose_pkg_id = mv1["product_packaging_id"]
    assert mv1["stock_unit_type_snapshot"] == "loose"
    assert mv1["packing_qty_snapshot"] is None
    assert mv1["after_carton_count"] == 100

    # Second loose IN reuses the same loose bucket
    in_loose_2 = auth_client.post(
        f"/api/products/{pid}/stock/in",
        json={"stock_unit_type": "loose", "quantity": 25},
    )
    assert in_loose_2.status_code == 201
    assert in_loose_2.json()["product_packaging_id"] == loose_pkg_id
    assert in_loose_2.json()["after_carton_count"] == 125

    detail = auth_client.get(f"/api/products/{pid}").json()
    assert detail["total_carton_count"] == 0
    assert detail["loose_qty"] == 125

    # Cannot switch stocked loose packaging to carton
    bad_switch = auth_client.patch(
        f"/api/products/{pid}",
        json={
            "packagings": [
                {"id": carton_pkg_id, "stock_unit_type": "carton", "packing_qty": 24},
                {"id": loose_pkg_id, "stock_unit_type": "carton", "packing_qty": 12},
            ]
        },
    )
    assert bad_switch.status_code == 409

    # Batch edit rejects setting packing_qty on loose packaging
    bad_batch_edit = auth_client.post(
        "/api/products/batch/edit",
        json={
            "items": [
                {
                    "product_id": pid,
                    "updated_at": detail["updated_at"],
                    "packagings": [{"id": loose_pkg_id, "previous_packing_qty": None, "packing_qty": 12}],
                }
            ],
            "confirm_stocked_packing": True,
        },
    )
    assert bad_batch_edit.status_code == 422

    # Loose-only batch stock-out (succeeds with total_cartons=0, total_loose_qty=140 -> negative -15)
    loose_batch = auth_client.post(
        "/api/inventory/batch-outbound/commit",
        json={
            "items": [{"product_id": pid, "product_packaging_id": loose_pkg_id, "quantity": 140}],
            "remark": "散件整批出库",
            "idempotency_key": "loose-batch-1",
        },
    )
    assert loose_batch.status_code == 200
    assert loose_batch.json() == {"movement_count": 1, "total_cartons": 0, "total_loose_qty": 140}

    # Replay returns exact stored loose total
    loose_replay = auth_client.post(
        "/api/inventory/batch-outbound/commit",
        json={
            "items": [{"product_id": pid, "product_packaging_id": loose_pkg_id, "quantity": 140}],
            "remark": "散件整批出库",
            "idempotency_key": "loose-batch-1",
        },
    )
    assert loose_replay.status_code == 200
    assert loose_replay.json() == {"movement_count": 1, "total_cartons": 0, "total_loose_qty": 140}

    # Negative loose stock appears under stock_max=-1
    assert auth_client.get("/api/products?stock_max=-1").json()["total"] == 1

    # Stock adjust loose back to 10, then mixed carton + loose batch stock-out
    adj = auth_client.post(
        f"/api/products/{pid}/stock/adjust",
        json={"product_packaging_id": loose_pkg_id, "actual_carton_count": 10, "remark": "散件实盘"},
    )
    assert adj.status_code == 201
    assert adj.json()["stock_unit_type_snapshot"] == "loose"
    assert adj.json()["after_carton_count"] == 10

    auth_client.post(
        f"/api/products/{pid}/stock/in",
        json={"product_packaging_id": carton_pkg_id, "quantity": 4},
    )
    mixed_batch = auth_client.post(
        "/api/inventory/batch-outbound/commit",
        json={
            "items": [
                {"product_id": pid, "product_packaging_id": carton_pkg_id, "quantity": 2},
                {"product_id": pid, "product_packaging_id": loose_pkg_id, "quantity": 3},
            ],
            "remark": "混合出库",
        },
    )
    assert mixed_batch.status_code == 200
    assert mixed_batch.json() == {"movement_count": 2, "total_cartons": 2, "total_loose_qty": 3}

    final_prod = auth_client.get(f"/api/products/{pid}").json()
    assert final_prod["total_carton_count"] == 2
    assert final_prod["loose_qty"] == 7
