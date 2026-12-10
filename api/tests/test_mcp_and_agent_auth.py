"""Tests for Agent Bearer auth, single-movement idempotency, expected_carton_count, and stdio MCP."""

from __future__ import annotations

from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys

from fastapi.testclient import TestClient
from PIL import Image

from app.main import create_app
from scripts.inventory_mcp import InventoryApiClient, InventoryMcpServer, TOOL_DEFINITIONS


def _make_png(color: tuple[int, int, int] = (40, 120, 200)) -> bytes:
    buf = BytesIO()
    Image.new("RGB", (120, 120), color).save(buf, format="PNG")
    return buf.getvalue()


def _seed_base(client: TestClient, headers: dict[str, str]) -> tuple[dict, dict, dict]:
    wh = client.post("/api/warehouses", json={"name": "测试一仓"}, headers=headers).json()
    root = client.post("/api/categories", json={"name": "陶瓷"}, headers=headers).json()
    child = client.post(
        "/api/categories",
        json={"name": "花瓶", "parent_id": root["id"]},
        headers=headers,
    ).json()
    up = client.post(
        "/api/product-images",
        files={"file": ("vase.png", _make_png(), "image/png")},
        headers=headers,
    ).json()
    prod = client.post(
        "/api/products",
        json={
            "category_id": child["id"],
            "warehouse_id": wh["id"],
            "image_path": up["image_path"],
            "size": "20*20cm",
            "unit": "pcs",
            "price": "18.50",
            "packagings": [{"packing_qty": 24}],
        },
        headers=headers,
    ).json()
    return wh, child, prod


def test_agent_bearer_token_and_readonly_guard(settings_factory) -> None:
    token = "secret-agent-token-123"
    readonly_settings = settings_factory(agent_api_token=token, agent_api_readonly=True)
    app_ro = create_app(readonly_settings)

    with TestClient(app_ro) as client:
        # Bad or missing token
        assert client.get("/api/dashboard/summary").status_code == 401
        assert (
            client.get(
                "/api/dashboard/summary",
                headers={"Authorization": "Bearer wrong-token"},
            ).status_code
            == 401
        )

        auth_h = {"Authorization": f"Bearer {token}"}
        assert client.get("/api/dashboard/summary", headers=auth_h).status_code == 200
        assert client.get("/api/products", headers=auth_h).status_code == 200

        # Mutating endpoints blocked in readonly mode (403)
        assert (
            client.post("/api/warehouses", json={"name": "新仓"}, headers=auth_h).status_code
            == 403
        )
        assert (
            client.post(
                "/api/inventory/batch-outbound/commit",
                json={"items": [{"product_id": 1, "product_packaging_id": 1, "quantity": 1}]},
                headers=auth_h,
            ).status_code
            == 403
        )

        # Read-only POST allowlist (batch-outbound preview & export-quote) allowed
        assert (
            client.post(
                "/api/inventory/batch-outbound/preview",
                json={"product_ids": [999]},
                headers=auth_h,
            ).status_code
            == 404  # passed auth/readonly check and hit business lookup
        )

    # Unconfigured token rejects Bearer requests
    unconfigured_app = create_app(settings_factory(agent_api_token=""))
    with TestClient(unconfigured_app) as client:
        assert (
            client.get(
                "/api/dashboard/summary",
                headers={"Authorization": f"Bearer {token}"},
            ).status_code
            == 401
        )

    # Writable token allows full operations
    rw_app = create_app(settings_factory(agent_api_token=token, agent_api_readonly=False))
    with TestClient(rw_app) as client:
        auth_h = {"Authorization": f"Bearer {token}"}
        _, _, prod = _seed_base(client, auth_h)
        in_res = client.post(
            f"/api/products/{prod['id']}/stock/in",
            json={"product_packaging_id": prod["packagings"][0]["id"], "quantity": 5},
            headers=auth_h,
        )
        assert in_res.status_code == 201
        quote_res = client.post(
            "/api/products/batch/export-quote",
            json={"product_ids": [prod["id"]]},
            headers=auth_h,
        )
        assert quote_res.status_code == 200


def test_single_movement_idempotency_and_expected_cartons(settings_factory) -> None:
    token = "idemp-token"
    app = create_app(settings_factory(agent_api_token=token, agent_api_readonly=False))
    auth_h = {"Authorization": f"Bearer {token}"}

    with TestClient(app) as client:
        _, _, prod = _seed_base(client, auth_h)
        pid = prod["id"]
        pkg_id = prod["packagings"][0]["id"]

        # 1. stock_in with expected_carton_count=0 and idempotency_key
        in1 = client.post(
            f"/api/products/{pid}/stock/in",
            json={
                "product_packaging_id": pkg_id,
                "quantity": 10,
                "expected_carton_count": 0,
                "idempotency_key": "in-key-1",
                "remark": "初批入库",
            },
            headers=auth_h,
        )
        assert in1.status_code == 201
        mv_in_id = in1.json()["id"]
        assert in1.json()["after_carton_count"] == 10

        # Retry exact same request (with original expected_carton_count=0) replays without duplicating
        in_replay = client.post(
            f"/api/products/{pid}/stock/in",
            json={
                "product_packaging_id": pkg_id,
                "quantity": 10,
                "expected_carton_count": 0,
                "idempotency_key": "in-key-1",
                "remark": "初批入库",
            },
            headers=auth_h,
        )
        assert in_replay.status_code == 201
        assert in_replay.json()["id"] == mv_in_id
        assert client.get(f"/api/products/{pid}", headers=auth_h).json()["total_carton_count"] == 10

        # Same key with different quantity -> 409
        assert (
            client.post(
                f"/api/products/{pid}/stock/in",
                json={
                    "product_packaging_id": pkg_id,
                    "quantity": 12,
                    "idempotency_key": "in-key-1",
                },
                headers=auth_h,
            ).status_code
            == 409
        )

        # New key with stale expected_carton_count -> 409
        assert (
            client.post(
                f"/api/products/{pid}/stock/out",
                json={
                    "product_packaging_id": pkg_id,
                    "quantity": 2,
                    "expected_carton_count": 99,
                    "idempotency_key": "stale-out",
                },
                headers=auth_h,
            ).status_code
            == 409
        )

        # 2. stock_out replay & conflict
        out1 = client.post(
            f"/api/products/{pid}/stock/out",
            json={
                "product_packaging_id": pkg_id,
                "quantity": 3,
                "expected_carton_count": 10,
                "idempotency_key": "out-key-1",
            },
            headers=auth_h,
        )
        assert out1.status_code == 201
        out_replay = client.post(
            f"/api/products/{pid}/stock/out",
            json={
                "product_packaging_id": pkg_id,
                "quantity": 3,
                "expected_carton_count": 10,
                "idempotency_key": "out-key-1",
            },
            headers=auth_h,
        )
        assert out_replay.status_code == 201
        assert out_replay.json()["id"] == out1.json()["id"]
        assert client.get(f"/api/products/{pid}", headers=auth_h).json()["total_carton_count"] == 7

        # 3. stock_adjust replay & stale expected_carton_count
        assert (
            client.post(
                f"/api/products/{pid}/stock/adjust",
                json={
                    "product_packaging_id": pkg_id,
                    "actual_carton_count": 5,
                    "remark": "盘点",
                    "expected_carton_count": 10,
                    "idempotency_key": "adj-stale",
                },
                headers=auth_h,
            ).status_code
            == 409
        )
        adj1 = client.post(
            f"/api/products/{pid}/stock/adjust",
            json={
                "product_packaging_id": pkg_id,
                "actual_carton_count": 5,
                "remark": "盘点",
                "expected_carton_count": 7,
                "idempotency_key": "adj-key-1",
            },
            headers=auth_h,
        )
        assert adj1.status_code == 201
        adj_replay = client.post(
            f"/api/products/{pid}/stock/adjust",
            json={
                "product_packaging_id": pkg_id,
                "actual_carton_count": 5,
                "remark": "盘点",
                "expected_carton_count": 7,
                "idempotency_key": "adj-key-1",
            },
            headers=auth_h,
        )
        assert adj_replay.status_code == 201
        assert adj_replay.json()["id"] == adj1.json()["id"]
        assert client.get(f"/api/products/{pid}", headers=auth_h).json()["total_carton_count"] == 5

        # 4. batch-outbound with stale expected_carton_count -> 409
        assert (
            client.post(
                "/api/inventory/batch-outbound/commit",
                json={
                    "items": [
                        {
                            "product_id": pid,
                            "product_packaging_id": pkg_id,
                            "quantity": 1,
                            "expected_carton_count": 99,
                        }
                    ],
                    "idempotency_key": "batch-stale",
                },
                headers=auth_h,
            ).status_code
            == 409
        )
        assert client.get(f"/api/products/{pid}", headers=auth_h).json()["total_carton_count"] == 5


def test_mcp_protocol_full_operational_workflow(settings_factory, tmp_path: Path) -> None:
    token = "mcp-e2e-token"
    app = create_app(settings_factory(agent_api_token=token, agent_api_readonly=False))
    auth_h = {"Authorization": f"Bearer {token}"}

    with TestClient(app) as client:
        client.headers.update(auth_h)
        wh, child, prod = _seed_base(client, auth_h)

        mcp = InventoryMcpServer(InventoryApiClient(client=client))

        # Protocol lifecycle
        init_res = mcp.handle_message(
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}}
        )
        assert init_res is not None and init_res["result"]["serverInfo"]["name"] == "inventory-v3"
        assert mcp.handle_message({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
        assert mcp.handle_message({"jsonrpc": "2.0", "id": 2, "method": "ping"})["result"] == {}

        listed = mcp.handle_message({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
        tool_names = [t["name"] for t in listed["result"]["tools"]]
        assert len(tool_names) == len(TOOL_DEFINITIONS) == 14

        def call(tool_name: str, arguments: dict | None = None) -> tuple[dict, list[dict]]:
            resp = mcp.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 99,
                    "method": "tools/call",
                    "params": {"name": tool_name, "arguments": arguments or {}},
                }
            )
            assert resp is not None
            return resp["result"], resp["result"]["content"]

        # Read tools
        dash_res, dash_content = call("get_dashboard_summary")
        assert not dash_res["isError"]
        assert json.loads(dash_content[0]["text"])["active_product_count"] == 1

        meta_res, meta_content = call("list_warehouses_and_categories")
        assert not meta_res["isError"]
        assert len(json.loads(meta_content[0]["text"])["warehouses"]) == 1

        search_res, search_content = call("search_products", {"search": prod["product_code"]})
        assert not search_res["isError"]
        assert json.loads(search_content[0]["text"])["total"] == 1

        detail_res, detail_content = call(
            "get_product_detail", {"product_code": prod["product_code"], "include_image": True}
        )
        assert not detail_res["isError"]
        assert len(detail_content) == 2
        assert detail_content[1]["type"] == "image"
        assert detail_content[1]["mimeType"] == "image/jpeg"

        # Export quote Excel
        quote_path = tmp_path / "quotes" / "mcp-quote.xlsx"
        exp_res, exp_content = call(
            "export_quote_excel",
            {
                "product_ids": [prod["id"]],
                "output_path": str(quote_path),
                "customer_name": "测试客户",
            },
        )
        assert not exp_res["isError"]
        assert quote_path.is_file() and quote_path.stat().st_size > 1000
        assert json.loads(exp_content[0]["text"])["product_count"] == 1

        # Missing idempotency_key on commit fails cleanly with isError=True
        err_res, _ = call(
            "stock_in",
            {"product_code": prod["product_code"], "quantity": 5, "dry_run": False},
        )
        assert err_res["isError"] is True

        # stock_in preview -> commit -> retry same key
        _, in_prev_c = call(
            "stock_in",
            {"product_code": prod["product_code"], "quantity": 10, "remark": "MCP入库"},
        )
        in_prev = json.loads(in_prev_c[0]["text"])
        assert in_prev["dry_run"] is True and in_prev["after_carton_count"] == 10
        assert client.get(f"/api/products/{prod['id']}").json()["total_carton_count"] == 0

        for _ in range(2):
            in_ok, _ = call(
                "stock_in",
                {
                    "product_code": prod["product_code"],
                    "quantity": 10,
                    "remark": "MCP入库",
                    "expected_carton_count": in_prev["expected_carton_count"],
                    "idempotency_key": in_prev["idempotency_key"],
                    "dry_run": False,
                },
            )
            assert not in_ok["isError"]
        assert client.get(f"/api/products/{prod['id']}").json()["total_carton_count"] == 10

        # stock_out preview -> commit -> retry
        _, out_prev_c = call("stock_out", {"product_code": prod["product_code"], "quantity": 3})
        out_prev = json.loads(out_prev_c[0]["text"])
        for _ in range(2):
            out_ok, _ = call(
                "stock_out",
                {
                    "product_code": prod["product_code"],
                    "quantity": 3,
                    "expected_carton_count": out_prev["expected_carton_count"],
                    "idempotency_key": out_prev["idempotency_key"],
                    "dry_run": False,
                },
            )
            assert not out_ok["isError"]
        assert client.get(f"/api/products/{prod['id']}").json()["total_carton_count"] == 7

        # stock_adjust preview -> commit -> retry
        _, adj_prev_c = call(
            "stock_adjust",
            {"product_code": prod["product_code"], "actual_carton_count": 9, "remark": "MCP盘点"},
        )
        adj_prev = json.loads(adj_prev_c[0]["text"])
        for _ in range(2):
            adj_ok, _ = call(
                "stock_adjust",
                {
                    "product_code": prod["product_code"],
                    "actual_carton_count": 9,
                    "remark": "MCP盘点",
                    "expected_carton_count": adj_prev["expected_carton_count"],
                    "idempotency_key": adj_prev["idempotency_key"],
                    "dry_run": False,
                },
            )
            assert not adj_ok["isError"]
        assert client.get(f"/api/products/{prod['id']}").json()["total_carton_count"] == 9

        # batch_stock_out preview -> commit -> retry
        _, b_prev_c = call(
            "batch_stock_out",
            {"items": [{"product_code": prod["product_code"], "quantity": 2}], "remark": "MCP批量出"},
        )
        b_prev = json.loads(b_prev_c[0]["text"])
        for _ in range(2):
            b_ok, _ = call(
                "batch_stock_out",
                {
                    "items": b_prev["commit_items"],
                    "remark": "MCP批量出",
                    "idempotency_key": b_prev["idempotency_key"],
                    "dry_run": False,
                },
            )
            assert not b_ok["isError"]
        assert client.get(f"/api/products/{prod['id']}").json()["total_carton_count"] == 7

        # list_inventory_movements verifies 4 movements (1 in + 1 out + 1 adjust + 1 batch out)
        mv_res, mv_c = call("list_inventory_movements", {"search": prod["product_code"]})
        assert not mv_res["isError"]
        assert json.loads(mv_c[0]["text"])["total"] == 4

        # create_product with local image upload (dry_run -> commit)
        local_img = tmp_path / "new_item.png"
        local_img.write_bytes(_make_png((200, 50, 50)))
        cp_prev, _ = call(
            "create_product",
            {
                "category_id": child["id"],
                "warehouse_id": wh["id"],
                "packing_qtys": [48],
                "size": "15cm",
                "unit": "pcs",
                "price": 12.5,
                "image_file_path": str(local_img),
            },
        )
        assert not cp_prev["isError"]
        cp_ok, cp_ok_c = call(
            "create_product",
            {
                "category_id": child["id"],
                "warehouse_id": wh["id"],
                "packing_qtys": [48],
                "size": "15cm",
                "unit": "pcs",
                "price": 12.5,
                "image_file_path": str(local_img),
                "dry_run": False,
            },
        )
        assert not cp_ok["isError"]
        new_prod = json.loads(cp_ok_c[0]["text"])["product"]
        assert new_prod["image_path"]

        # batch_edit_products
        be_ok, _ = call(
            "batch_edit_products",
            {
                "items": [{"product_id": new_prod["id"], "size": "16cm", "price": "13.00"}],
                "dry_run": False,
            },
        )
        assert not be_ok["isError"]
        assert client.get(f"/api/products/{new_prod['id']}").json()["size"] == "16cm"

        # batch_update_products_status_or_category (deactivate)
        deact_ok, _ = call(
            "batch_update_products_status_or_category",
            {"action": "deactivate", "product_ids": [new_prod["id"]], "dry_run": False},
        )
        assert not deact_ok["isError"]
        assert client.get(f"/api/products/{new_prod['id']}").json()["is_active"] is False

        # update_product_image: invalid args -> dry_run preview -> replace (+sync_vectors warning) -> clear
        bad_img_args, _ = call(
            "update_product_image",
            {"product_id": new_prod["id"], "image_file_path": str(local_img), "clear_image": True},
        )
        assert bad_img_args["isError"] is True

        replacement_img = tmp_path / "replacement.png"
        replacement_img.write_bytes(_make_png((20, 180, 90)))
        old_image_path = new_prod["image_path"]
        img_prev, img_prev_c = call(
            "update_product_image",
            {"product_id": new_prod["id"], "image_file_path": str(replacement_img)},
        )
        assert not img_prev["isError"]
        assert json.loads(img_prev_c[0]["text"])["before_image_path"] == old_image_path
        assert client.get(f"/api/products/{new_prod['id']}").json()["image_path"] == old_image_path

        img_rep, img_rep_c = call(
            "update_product_image",
            {
                "product_id": new_prod["id"],
                "image_file_path": str(replacement_img),
                "sync_vectors": True,
                "dry_run": False,
            },
        )
        assert not img_rep["isError"]
        img_rep_data = json.loads(img_rep_c[0]["text"])
        assert img_rep_data["product"]["image_path"]
        assert img_rep_data["product"]["image_path"] != old_image_path
        assert "vector_sync_warning" in img_rep_data

        img_clr, img_clr_c = call(
            "update_product_image",
            {"product_id": new_prod["id"], "clear_image": True, "dry_run": False},
        )
        assert not img_clr["isError"]
        assert json.loads(img_clr_c[0]["text"])["product"]["image_path"] is None

        # Loose stock MCP workflow: create loose product -> stock_in -> stock_out -> stock_adjust
        cp_loose, cp_loose_c = call(
            "create_product",
            {
                "category_id": child["id"],
                "warehouse_id": wh["id"],
                "stock_unit_type": "loose",
                "unit": "pcs",
                "dry_run": False,
            },
        )
        assert not cp_loose["isError"]
        loose_prod = json.loads(cp_loose_c[0]["text"])["product"]
        assert loose_prod["packagings"][0]["stock_unit_type"] == "loose"

        l_in_prev, l_in_prev_c = call(
            "stock_in",
            {
                "product_code": loose_prod["product_code"],
                "stock_unit_type": "loose",
                "quantity": 60,
            },
        )
        assert not l_in_prev["isError"]
        l_in_data = json.loads(l_in_prev_c[0]["text"])
        assert l_in_data["stock_unit_type"] == "loose"

        l_in_ok, _ = call(
            "stock_in",
            {
                "product_code": loose_prod["product_code"],
                "stock_unit_type": "loose",
                "quantity": 60,
                "expected_carton_count": l_in_data["expected_carton_count"],
                "idempotency_key": l_in_data["idempotency_key"],
                "dry_run": False,
            },
        )
        assert not l_in_ok["isError"]
        assert client.get(f"/api/products/{loose_prod['id']}").json()["loose_qty"] == 60

        l_out_prev, l_out_prev_c = call(
            "stock_out",
            {
                "product_code": loose_prod["product_code"],
                "stock_unit_type": "loose",
                "quantity": 15,
            },
        )
        l_out_data = json.loads(l_out_prev_c[0]["text"])
        l_out_ok, _ = call(
            "stock_out",
            {
                "product_code": loose_prod["product_code"],
                "stock_unit_type": "loose",
                "quantity": 15,
                "expected_carton_count": l_out_data["expected_carton_count"],
                "idempotency_key": l_out_data["idempotency_key"],
                "dry_run": False,
            },
        )
        assert not l_out_ok["isError"]
        assert client.get(f"/api/products/{loose_prod['id']}").json()["loose_qty"] == 45

        # Carton dimensions MCP workflow: create_product with dims -> stock_in -> dim-only batch_edit
        cp_dim, cp_dim_c = call(
            "create_product",
            {
                "category_id": child["id"],
                "warehouse_id": wh["id"],
                "unit": "pcs",
                "packagings": [
                    {
                        "stock_unit_type": "carton",
                        "packing_qty": 24,
                        "carton_length_cm": "48",
                        "carton_width_cm": "38",
                        "carton_height_cm": "28",
                    }
                ],
                "dry_run": False,
            },
        )
        assert not cp_dim["isError"], cp_dim_c
        dim_prod = json.loads(cp_dim_c[0]["text"])["product"]
        assert dim_prod["packagings"][0]["carton_length_cm"] == "48.00"

        dim_in_prev, dim_in_prev_c = call(
            "stock_in",
            {"product_code": dim_prod["product_code"], "quantity": 3},
        )
        dim_in_data = json.loads(dim_in_prev_c[0]["text"])
        dim_in_ok, _ = call(
            "stock_in",
            {
                "product_code": dim_prod["product_code"],
                "quantity": 3,
                "expected_carton_count": dim_in_data["expected_carton_count"],
                "idempotency_key": dim_in_data["idempotency_key"],
                "dry_run": False,
            },
        )
        assert not dim_in_ok["isError"]

        dim_edit, dim_edit_c = call(
            "batch_edit_products",
            {
                "items": [
                    {
                        "product_code": dim_prod["product_code"],
                        "packagings": [
                            {
                                "id": dim_prod["packagings"][0]["id"],
                                "carton_length_cm": "50.5",
                                "carton_width_cm": "40",
                                "carton_height_cm": "30",
                            }
                        ],
                    }
                ],
                "confirm_stocked_packing": False,
                "dry_run": False,
            },
        )
        assert not dim_edit["isError"], dim_edit_c
        assert json.loads(dim_edit_c[0]["text"])["result"] == {"updated_count": 1}
        reloaded_dim = client.get(f"/api/products/{dim_prod['id']}").json()
        assert reloaded_dim["packagings"][0]["carton_length_cm"] == "50.50"


def test_mcp_stdio_subprocess_smoke() -> None:
    script = Path(__file__).resolve().parents[1] / "scripts" / "inventory_mcp.py"
    stdin_payload = "\n".join(
        [
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}}),
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
        ]
    ) + "\n"
    proc = subprocess.run(
        [sys.executable, str(script)],
        input=stdin_payload,
        text=True,
        encoding="utf-8",
        capture_output=True,
        timeout=15,
        check=True,
    )
    lines = [json.loads(line) for line in proc.stdout.strip().splitlines() if line.strip()]
    assert len(lines) == 2
    assert lines[0]["id"] == 1 and lines[0]["result"]["serverInfo"]["name"] == "inventory-v3"
    assert lines[1]["id"] == 2 and len(lines[1]["result"]["tools"]) == 14
