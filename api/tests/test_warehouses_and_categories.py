"""Tests for warehouses and two-level categories."""

from __future__ import annotations

from fastapi.testclient import TestClient


def test_warehouses_and_categories_require_auth(client: TestClient) -> None:
    assert client.get("/api/warehouses").status_code == 401
    assert client.get("/api/categories").status_code == 401
    assert client.get("/api/dashboard/summary").status_code == 401
    assert client.get("/api/products").status_code == 401
    assert client.get("/api/inventory-movements").status_code == 401


def test_warehouse_crud_uniqueness_and_delete_protection(auth_client: TestClient) -> None:
    created = auth_client.post("/api/warehouses", json={"name": " 主仓 "})
    assert created.status_code == 201
    wh = created.json()
    assert wh["name"] == "主仓"

    # Case-insensitive duplicate rejected
    dup = auth_client.post("/api/warehouses", json={"name": "EastBay"})
    assert dup.status_code == 201
    assert auth_client.post("/api/warehouses", json={"name": "eastbay"}).status_code == 409

    # Rename conflict vs success
    assert auth_client.patch(f"/api/warehouses/{wh['id']}", json={"name": "EASTBAY"}).status_code == 409
    renamed = auth_client.patch(f"/api/warehouses/{wh['id']}", json={"name": "义乌主仓"})
    assert renamed.status_code == 200
    assert renamed.json()["name"] == "义乌主仓"

    # Create category + product to test delete protection
    cat1 = auth_client.post("/api/categories", json={"name": "日用"}).json()
    cat2 = auth_client.post("/api/categories", json={"name": "收纳", "parent_id": cat1["id"]}).json()
    prod = auth_client.post(
        "/api/products",
        json={
            "category_id": cat2["id"],
            "warehouse_id": wh["id"],
            "packagings": [{"packing_qty": 12}],
        },
    )
    assert prod.status_code == 201

    assert auth_client.delete(f"/api/warehouses/{wh['id']}").status_code == 409
    assert auth_client.delete(f"/api/warehouses/{dup.json()['id']}").status_code == 200

    summary = auth_client.get("/api/warehouses/summary").json()
    assert len(summary) == 1
    assert summary[0]["product_count"] == 1
    assert summary[0]["carton_count"] == 0


def test_category_two_level_tree_uniqueness_and_warehouse_filter(auth_client: TestClient) -> None:
    wh1 = auth_client.post("/api/warehouses", json={"name": "A仓"}).json()
    wh2 = auth_client.post("/api/warehouses", json={"name": "B仓"}).json()

    root1 = auth_client.post("/api/categories", json={"name": "Home"})
    assert root1.status_code == 201
    root1_data = root1.json()
    assert "code" not in root1_data

    # Case-insensitive root duplicate
    assert auth_client.post("/api/categories", json={"name": "home"}).status_code == 409

    child1 = auth_client.post(
        "/api/categories",
        json={"name": "Cups", "parent_id": root1_data["id"]},
    )
    assert child1.status_code == 201
    child1_data = child1.json()

    # Case-insensitive sibling duplicate, and 3rd level rejected
    assert (
        auth_client.post(
            "/api/categories",
            json={"name": "cups", "parent_id": root1_data["id"]},
        ).status_code
        == 409
    )
    assert (
        auth_client.post(
            "/api/categories",
            json={"name": "TooDeep", "parent_id": child1_data["id"]},
        ).status_code
        == 422
    )

    root2 = auth_client.post("/api/categories", json={"name": "Decor"}).json()
    child2 = auth_client.post(
        "/api/categories",
        json={"name": "Lamps", "parent_id": root2["id"]},
    ).json()

    # Create product only in wh1 under child1
    auth_client.post(
        "/api/products",
        json={
            "category_id": child1_data["id"],
            "warehouse_id": wh1["id"],
            "packagings": [{"packing_qty": 10}],
        },
    )

    # Full tree has 2 roots
    full_tree = auth_client.get("/api/categories").json()
    assert len(full_tree) == 2

    # Filtered by wh1 returns only root1 -> child1
    wh1_tree = auth_client.get(f"/api/categories?warehouse_id={wh1['id']}").json()
    assert len(wh1_tree) == 1
    assert wh1_tree[0]["id"] == root1_data["id"]
    assert [c["id"] for c in wh1_tree[0]["children"]] == [child1_data["id"]]

    # Filtered by wh2 is empty
    assert auth_client.get(f"/api/categories?warehouse_id={wh2['id']}").json() == []

    # Delete protection: parent with children, child with product
    assert auth_client.delete(f"/api/categories/{root1_data['id']}").status_code == 409
    assert auth_client.delete(f"/api/categories/{child1_data['id']}").status_code == 409
    assert auth_client.delete(f"/api/categories/{child2['id']}").status_code == 200
    assert auth_client.delete(f"/api/categories/{root2['id']}").status_code == 200
