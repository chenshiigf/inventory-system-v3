"""Tests for customer management, outbound order aggregation, merge, and movement attribution."""

from __future__ import annotations

from fastapi.testclient import TestClient


def _seed_products(auth_client: TestClient) -> tuple[dict, dict]:
    wh = auth_client.post("/api/warehouses", json={"name": "1号仓"}).json()
    root = auth_client.post("/api/categories", json={"name": "家居"}).json()
    child = auth_client.post(
        "/api/categories", json={"name": "杯具", "parent_id": root["id"]}
    ).json()

    p1 = auth_client.post(
        "/api/products",
        json={
            "category_id": child["id"],
            "warehouse_id": wh["id"],
            "original_product_code": "A-001",
            "size": "10cm",
            "unit": "pcs",
            "packagings": [{"packing_qty": 12}],
        },
    ).json()
    auth_client.post(
        f"/api/products/{p1['id']}/stock/in",
        json={"product_packaging_id": p1["packagings"][0]["id"], "quantity": 50},
    )
    # Also create a loose bucket with 30 pcs
    auth_client.post(
        f"/api/products/{p1['id']}/stock/in",
        json={"stock_unit_type": "loose", "quantity": 30},
    )
    p1 = auth_client.get(f"/api/products/{p1['id']}").json()

    p2 = auth_client.post(
        "/api/products",
        json={
            "category_id": child["id"],
            "warehouse_id": wh["id"],
            "original_product_code": "B-002",
            "size": "20cm",
            "unit": "set",
            "packagings": [{"packing_qty": None}],
        },
    ).json()
    auth_client.post(
        f"/api/products/{p2['id']}/stock/in",
        json={"product_packaging_id": p2["packagings"][0]["id"], "quantity": 20},
    )
    p2 = auth_client.get(f"/api/products/{p2['id']}").json()
    return p1, p2


def test_customer_crud_uniqueness_and_delete_guards(auth_client: TestClient) -> None:
    p1, _ = _seed_products(auth_client)
    pack_id = next(p["id"] for p in p1["packagings"] if p["stock_unit_type"] == "carton")

    c1 = auth_client.post(
        "/api/customers",
        json={"name": "月光", "remark": "广东客户"},
    )
    assert c1.status_code == 201
    c1_id = c1.json()["id"]

    # Case-insensitive duplicate rejected
    dup = auth_client.post("/api/customers", json={"name": "Moon"})
    assert dup.status_code == 201
    assert auth_client.post("/api/customers", json={"name": "moon"}).status_code == 409

    # Unused customer can be deleted
    assert auth_client.delete(f"/api/customers/{dup.json()['id']}").status_code == 200

    # Rename customer
    patched = auth_client.patch(
        f"/api/customers/{c1_id}",
        json={"name": "月光贸易", "remark": None},
    )
    assert patched.status_code == 200
    assert patched.json()["name"] == "月光贸易"
    assert patched.json()["remark"] is None

    # Link an OUT movement -> delete blocked (409)
    out = auth_client.post(
        f"/api/products/{p1['id']}/stock/out",
        json={
            "product_packaging_id": pack_id,
            "quantity": 2,
            "customer_id": c1_id,
            "outbound_date": "2026-11-25",
        },
    )
    assert out.status_code == 201
    assert auth_client.delete(f"/api/customers/{c1_id}").status_code == 409


def test_outbound_auto_create_order_aggregation_and_in_guard(auth_client: TestClient) -> None:
    p1, p2 = _seed_products(auth_client)
    p1_carton_id = next(p["id"] for p in p1["packagings"] if p["stock_unit_type"] == "carton")
    p1_loose_id = next(p["id"] for p in p1["packagings"] if p["stock_unit_type"] == "loose")
    p2_carton_id = p2["packagings"][0]["id"]

    # IN cannot specify customer or outbound_date
    bad_in = auth_client.post(
        f"/api/products/{p1['id']}/stock/in",
        json={
            "product_packaging_id": p1_carton_id,
            "quantity": 1,
            "customer_name": "月光",
        },
    )
    assert bad_in.status_code == 422

    # Single OUT auto-creates customer "信大"
    out1 = auth_client.post(
        f"/api/products/{p1['id']}/stock/out",
        json={
            "product_packaging_id": p1_carton_id,
            "quantity": 3,
            "customer_name": "信大",
            "outbound_date": "2026-11-28",
            "remark": "第一批",
        },
    )
    assert out1.status_code == 201
    cust_id = out1.json()["customer_id"]
    assert cust_id is not None
    assert out1.json()["customer_name"] == "信大"
    assert out1.json()["outbound_date"] == "2026-11-28"

    # Batch OUT with same customer_name + same outbound_date aggregates into the same order
    batch1 = auth_client.post(
        "/api/inventory/batch-outbound/commit",
        json={
            "items": [
                {"product_id": p1["id"], "product_packaging_id": p1_loose_id, "quantity": 5},
                {"product_id": p2["id"], "product_packaging_id": p2_carton_id, "quantity": 4},
            ],
            "customer_name": "信大",
            "outbound_date": "2026-11-28",
            "remark": "补录同日单",
            "idempotency_key": "batch-xinda-1",
        },
    )
    assert batch1.status_code == 200

    # Idempotency replay returns same result, conflict with different customer_name returns 409
    replay = auth_client.post(
        "/api/inventory/batch-outbound/commit",
        json={
            "items": [
                {"product_id": p1["id"], "product_packaging_id": p1_loose_id, "quantity": 5},
                {"product_id": p2["id"], "product_packaging_id": p2_carton_id, "quantity": 4},
            ],
            "customer_name": "信大",
            "outbound_date": "2026-11-28",
            "remark": "补录同日单",
            "idempotency_key": "batch-xinda-1",
        },
    )
    assert replay.status_code == 200
    conflict = auth_client.post(
        "/api/inventory/batch-outbound/commit",
        json={
            "items": [
                {"product_id": p1["id"], "product_packaging_id": p1_loose_id, "quantity": 5},
                {"product_id": p2["id"], "product_packaging_id": p2_carton_id, "quantity": 4},
            ],
            "customer_name": "其他客户",
            "outbound_date": "2026-11-28",
            "remark": "补录同日单",
            "idempotency_key": "batch-xinda-1",
        },
    )
    assert conflict.status_code == 409

    # Another OUT on a different date and one with no date
    auth_client.post(
        f"/api/products/{p1['id']}/stock/out",
        json={
            "product_packaging_id": p1_carton_id,
            "quantity": 2,
            "customer_id": cust_id,
            "outbound_date": "2026-12-01",
        },
    )
    auth_client.post(
        f"/api/products/{p1['id']}/stock/out",
        json={
            "product_packaging_id": p1_carton_id,
            "quantity": 1,
            "customer_id": cust_id,
        },
    )

    customers_resp = auth_client.get("/api/customers")
    assert customers_resp.status_code == 200
    assert len(customers_resp.json()) == 1
    summary = customers_resp.json()[0]
    assert summary["order_count"] == 3
    assert summary["product_count"] == 2
    assert summary["total_cartons"] == 10  # 3 + 4 + 2 + 1
    assert summary["total_loose_qty"] == 5
    # p1 cartons = (3+2+1)*12 = 72, p1 loose = 5, p2 packing_qty=None -> 0
    assert summary["total_pieces"] == 77
    assert summary["last_outbound_date"] == "2026-12-01"

    detail_resp = auth_client.get(f"/api/customers/{cust_id}")
    assert detail_resp.status_code == 200
    detail = detail_resp.json()
    order_dates = [o["outbound_date"] for o in detail["orders"]]
    assert order_dates == ["2026-12-01", "2026-11-28", None]

    nov28 = detail["orders"][1]
    assert nov28["product_count"] == 2
    assert nov28["item_count"] == 3
    assert nov28["total_cartons"] == 7
    assert nov28["total_loose_qty"] == 5
    assert nov28["total_pieces"] == 41  # 3*12 + 5

    p1_summary = next(p for p in detail["products"] if p["product_id"] == p1["id"])
    assert p1_summary["order_count"] == 3
    assert p1_summary["movement_count"] == 4
    assert p1_summary["total_cartons"] == 6
    assert p1_summary["total_loose_qty"] == 5
    assert p1_summary["total_pieces"] == 77


def test_customer_merge_and_movement_attribution_editing(auth_client: TestClient) -> None:
    p1, _ = _seed_products(auth_client)
    pack_id = next(p["id"] for p in p1["packagings"] if p["stock_unit_type"] == "carton")

    # Create unattributed OUT movement and an IN movement
    out_unattr = auth_client.post(
        f"/api/products/{p1['id']}/stock/out",
        json={"product_packaging_id": pack_id, "quantity": 4, "remark": "漏选客户"},
    ).json()
    in_mv = auth_client.post(
        f"/api/products/{p1['id']}/stock/in",
        json={"product_packaging_id": pack_id, "quantity": 2},
    ).json()

    # Verify unattributed filter returns only OUT with no customer
    unattr_list = auth_client.get("/api/inventory-movements?unattributed_only=true").json()
    assert unattr_list["total"] == 1
    assert unattr_list["items"][0]["id"] == out_unattr["id"]

    # IN movement cannot be attributed
    assert (
        auth_client.patch(
            f"/api/inventory-movements/{in_mv['id']}/attribution",
            json={"customer_name": "测试"},
        ).status_code
        == 409
    )

    # Single attribution auto-creates customer "信凯" without touching stock
    before_stock = auth_client.get(f"/api/products/{p1['id']}").json()["total_carton_count"]
    patched = auth_client.patch(
        f"/api/inventory-movements/{out_unattr['id']}/attribution",
        json={"customer_name": "信凯", "outbound_date": "2026-11-28"},
    )
    assert patched.status_code == 200
    assert patched.json()["customer_name"] == "信凯"
    assert patched.json()["outbound_date"] == "2026-11-28"
    assert auth_client.get(f"/api/products/{p1['id']}").json()["total_carton_count"] == before_stock
    xinkai_id = patched.json()["customer_id"]

    # Create another OUT movement under typo customer "新凯" and merge into "信凯"
    typo_cust = auth_client.post(
        "/api/customers", json={"name": "新凯", "remark": "义乌客户"}
    ).json()
    out2 = auth_client.post(
        f"/api/products/{p1['id']}/stock/out",
        json={
            "product_packaging_id": pack_id,
            "quantity": 3,
            "customer_id": typo_cust["id"],
            "outbound_date": "2026-11-29",
        },
    ).json()

    # Self-merge rejected
    assert (
        auth_client.post(
            f"/api/customers/{xinkai_id}/merge",
            json={"source_customer_id": xinkai_id},
        ).status_code
        == 422
    )

    merged = auth_client.post(
        f"/api/customers/{xinkai_id}/merge",
        json={"source_customer_id": typo_cust["id"]},
    )
    assert merged.status_code == 200
    assert merged.json()["merged_movement_count"] == 1
    assert merged.json()["target_customer"]["remark"] == "义乌客户"
    assert auth_client.get(f"/api/customers/{typo_cust['id']}").status_code == 404

    detail = auth_client.get(f"/api/customers/{xinkai_id}").json()
    assert detail["customer"]["total_cartons"] == 7

    # Batch attribution can reassign or clear customer
    batch_attr = auth_client.post(
        "/api/inventory-movements/batch-attribution",
        json={
            "movement_ids": [out_unattr["id"], out2["id"]],
            "customer_id": None,
            "outbound_date": "2026-12-02",
        },
    )
    assert batch_attr.status_code == 200
    assert batch_attr.json() == {"updated_count": 2}

    unattr_after = auth_client.get("/api/inventory-movements?unattributed_only=true").json()
    assert unattr_after["total"] == 2
    assert all(row["outbound_date"] == "2026-12-02" for row in unattr_after["items"])


def test_customers_sorted_by_cumulative_outbound_desc(auth_client: TestClient) -> None:
    p1, _ = _seed_products(auth_client)
    carton_id = next(p["id"] for p in p1["packagings"] if p["stock_unit_type"] == "carton")
    loose_id = next(p["id"] for p in p1["packagings"] if p["stock_unit_type"] == "loose")

    auth_client.post(
        f"/api/products/{p1['id']}/stock/out",
        json={"product_packaging_id": carton_id, "quantity": 2, "customer_name": "小单客户"},
    )
    auth_client.post(
        f"/api/products/{p1['id']}/stock/out",
        json={"product_packaging_id": carton_id, "quantity": 10, "customer_name": "大单客户"},
    )
    auth_client.post(
        f"/api/products/{p1['id']}/stock/out",
        json={"product_packaging_id": carton_id, "quantity": 10, "customer_name": "大单带散件"},
    )
    auth_client.post(
        f"/api/products/{p1['id']}/stock/out",
        json={"product_packaging_id": loose_id, "quantity": 5, "customer_name": "大单带散件"},
    )

    names = [c["name"] for c in auth_client.get("/api/customers").json()]
    assert names == ["大单带散件", "大单客户", "小单客户"]
