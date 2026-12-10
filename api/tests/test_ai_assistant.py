"""Tests for OpenAI-compatible AI assistant chat, tools, signed action cards, and safety guards."""

from __future__ import annotations

import json
import time
from typing import Any, Callable

from fastapi.testclient import TestClient
import httpx

from app.main import create_app
from app.services.ai_assistant import sign_action_token
from app.services.ai_tools import ActionProposal
from tests.conftest import TEST_PASSWORD, TEST_USERNAME


def _login_client(app) -> TestClient:
    client = TestClient(app)
    res = client.post("/api/auth/login", json={"username": TEST_USERNAME, "password": TEST_PASSWORD})
    assert res.status_code == 200, res.text
    return client


def _build_ai_app(
    settings_factory,
    handler: Callable[[httpx.Request, dict[str, Any]], httpx.Response] | None = None,
    **setting_overrides,
):
    settings = settings_factory(
        ai_api_key=setting_overrides.pop("ai_api_key", "sk-secret-test-key"),
        ai_base_url=setting_overrides.pop("ai_base_url", "https://mock.ai.local/v1"),
        ai_model=setting_overrides.pop("ai_model", "qwen-plus"),
        **setting_overrides,
    )
    app = create_app(settings)
    if handler is not None:

        def _transport_handler(request: httpx.Request) -> httpx.Response:
            payload = json.loads(request.content.decode("utf-8"))
            return handler(request, payload)

        app.state.ai_http_transport = httpx.MockTransport(_transport_handler)
    return app


def _tool_response(tool_calls: list[dict[str, Any]]) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": tool_calls,
                    }
                }
            ]
        },
    )


def _text_response(text: str) -> httpx.Response:
    return httpx.Response(
        200,
        json={"choices": [{"message": {"role": "assistant", "content": text}}]},
    )


def _seed_catalog(client: TestClient) -> dict[str, Any]:
    wh1 = client.post("/api/warehouses", json={"name": "一号仓"}).json()
    wh2 = client.post("/api/warehouses", json={"name": "二号仓"}).json()
    root_cat = client.post("/api/categories", json={"name": "厨房用品"}).json()
    child_cat1 = client.post(
        "/api/categories", json={"name": "盘子", "parent_id": root_cat["id"]}
    ).json()
    child_cat2 = client.post(
        "/api/categories", json={"name": "碗", "parent_id": root_cat["id"]}
    ).json()

    prod1 = client.post(
        "/api/products",
        json={
            "category_id": child_cat1["id"],
            "warehouse_id": wh1["id"],
            "original_product_code": "OLD-A1",
            "image_path": "products/0123456789abcdef0123456789abcdef.webp",
            "size": "20cm",
            "unit": "pcs",
            "price": "12.50",
            "remark": "热卖盘",
            "packagings": [{"packing_qty": 24}],
        },
    ).json()
    client.post(
        f"/api/products/{prod1['id']}/stock/in",
        json={"product_packaging_id": prod1["packagings"][0]["id"], "quantity": 10, "remark": "初始化"},
    )

    prod2 = client.post(
        "/api/products",
        json={
            "category_id": child_cat1["id"],
            "warehouse_id": wh2["id"],
            "unit": "set",
            "packagings": [{"packing_qty": 12}, {"packing_qty": 24}],
        },
    ).json()
    client.post(
        f"/api/products/{prod2['id']}/stock/in",
        json={"product_packaging_id": prod2["packagings"][0]["id"], "quantity": 5},
    )

    return {
        "wh1": wh1,
        "wh2": wh2,
        "root_cat": root_cat,
        "child_cat1": child_cat1,
        "child_cat2": child_cat2,
        "prod1": prod1,
        "prod2": prod2,
    }


def test_ai_auth_and_unconfigured_status(client: TestClient) -> None:
    assert client.get("/api/ai/status").status_code == 401
    assert (
        client.post("/api/ai/chat", json={"messages": [{"role": "user", "content": "hi"}]}).status_code
        == 401
    )
    assert client.post("/api/ai/actions/confirm", json={"action_token": "abc"}).status_code == 401


def test_ai_disabled_without_api_key(app) -> None:
    with _login_client(app) as authed:
        status_res = authed.get("/api/ai/status")
        assert status_res.status_code == 200
        assert status_res.json() == {"enabled": False, "model": None}

        chat_res = authed.post(
            "/api/ai/chat",
            json={"messages": [{"role": "user", "content": "看看概览"}]},
        )
        assert chat_res.status_code == 503


def test_ai_read_only_tools_multi_round(settings_factory) -> None:
    captured_tool_results: list[dict[str, Any]] = []
    round_counter = {"count": 0}

    def handler(request: httpx.Request, payload: dict[str, Any]) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer sk-secret-test-key"
        assert str(request.url) == "https://mock.ai.local/v1/chat/completions"
        round_counter["count"] += 1
        step = round_counter["count"]
        if step == 1:
            return _tool_response(
                [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "get_dashboard_summary", "arguments": "{}"},
                    },
                    {
                        "id": "call_2",
                        "type": "function",
                        "function": {"name": "list_warehouses_and_categories", "arguments": "{}"},
                    },
                ]
            )
        if step == 2:
            for msg in payload["messages"]:
                if msg.get("role") == "tool":
                    captured_tool_results.append(json.loads(msg["content"]))
            return _tool_response(
                [
                    {
                        "id": "call_3",
                        "type": "function",
                        "function": {"name": "search_products", "arguments": '{"search": "OLD-A1"}'},
                    },
                    {
                        "id": "call_4",
                        "type": "function",
                        "function": {"name": "list_inventory_movements", "arguments": '{"movement_type": "IN"}'},
                    },
                ]
            )
        if step == 3:
            search_res = json.loads(payload["messages"][-2]["content"])
            first_item = search_res["items"][0]
            assert first_item["warehouse_name"] == "一号仓"
            assert first_item["category_name"] == "厨房用品 / 盘子"
            assert "id" not in first_item
            prod_code = first_item["product_code"]
            return _tool_response(
                [
                    {
                        "id": "call_5",
                        "type": "function",
                        "function": {
                            "name": "get_product_detail",
                            "arguments": json.dumps({"product_code": prod_code}),
                        },
                    }
                ]
            )
        detail = json.loads(payload["messages"][-1]["content"])
        assert detail["warehouse_name"] == "一号仓"
        assert detail["category_name"] == "厨房用品 / 盘子"
        return _text_response(f"查到商品 {detail['product_code']} 当前共有 {detail['total_carton_count']} 箱。")

    app = _build_ai_app(settings_factory, handler=handler)
    with _login_client(app) as authed:
        seed = _seed_catalog(authed)
        status_res = authed.get("/api/ai/status")
        assert status_res.status_code == 200
        assert status_res.json() == {"enabled": True, "model": "qwen-plus"}

        res = authed.post(
            "/api/ai/chat",
            json={"messages": [{"role": "user", "content": "查一下 OLD-A1 库存和入库记录"}]},
        )
        assert res.status_code == 200, res.text
        body = res.json()
        assert seed["prod1"]["product_code"] in body["reply"]
        assert body["pending_actions"] == []
        assert [t["name"] for t in body["tool_calls"]] == [
            "get_dashboard_summary",
            "list_warehouses_and_categories",
            "search_products",
            "list_inventory_movements",
            "get_product_detail",
        ]
        assert captured_tool_results[0]["active_product_count"] == 2
        assert len(captured_tool_results[1]["warehouses"]) == 2
        assert len(body["referenced_products"]) == 1
        ref = body["referenced_products"][0]
        assert ref["product_code"] == seed["prod1"]["product_code"]
        assert ref["image_path"] == "products/0123456789abcdef0123456789abcdef.webp"
        assert ref["warehouse_name"] == "一号仓"
        assert ref["category_name"] == "厨房用品 / 盘子"
        assert ref["packagings"] == [
            {
                "stock_unit_type": "carton",
                "packing_qty": 24,
                "carton_count": 10,
                "carton_length_cm": None,
                "carton_width_cm": None,
                "carton_height_cm": None,
            }
        ]


def test_ai_all_eight_write_proposals_and_confirm_flows(settings_factory) -> None:
    queued_calls: list[tuple[str, dict[str, Any]]] = []

    def handler(_request: httpx.Request, payload: dict[str, Any]) -> httpx.Response:
        if payload["messages"][-1]["role"] == "user":
            tool_name, args = queued_calls.pop(0)
            return _tool_response(
                [
                    {
                        "id": "call_write",
                        "type": "function",
                        "function": {"name": tool_name, "arguments": json.dumps(args)},
                    }
                ]
            )
        tool_msg = json.loads(payload["messages"][-1]["content"])
        assert tool_msg["status"] == "pending_confirmation"
        return _text_response("已生成待确认卡片，请点击确认。")

    app = _build_ai_app(settings_factory, handler=handler)
    with _login_client(app) as authed:
        seed = _seed_catalog(authed)
        p1_id = seed["prod1"]["id"]
        p1_code = seed["prod1"]["product_code"]
        p2_id = seed["prod2"]["id"]
        p2_code = seed["prod2"]["product_code"]

        # 1. stock_in (existing + new packing_qty)
        queued_calls.append(
            ("propose_stock_in", {"product_code": p1_code, "packing_qty": 36, "quantity": 4, "remark": "新规格入库"})
        )
        r1 = authed.post("/api/ai/chat", json={"messages": [{"role": "user", "content": "入库"}]})
        assert r1.status_code == 200
        card1 = r1.json()["pending_actions"][0]
        assert card1["action_type"] == "stock_in"
        assert card1["image_path"] == "products/0123456789abcdef0123456789abcdef.webp"
        assert card1["product_previews"] == [
            {"product_code": p1_code, "image_path": "products/0123456789abcdef0123456789abcdef.webp"}
        ]
        assert r1.json()["referenced_products"] == []
        # DB untouched before confirm
        assert authed.get(f"/api/products/{p1_id}").json()["total_carton_count"] == 10
        c1 = authed.post("/api/ai/actions/confirm", json={"action_token": card1["action_token"]})
        assert c1.status_code == 200
        assert authed.get(f"/api/products/{p1_id}").json()["total_carton_count"] == 14

        # 2. stock_out (triggers negative stock warning when > 10)
        queued_calls.append(
            ("propose_stock_out", {"product_code": p1_code, "packing_qty": 24, "quantity": 12, "remark": "超发测试"})
        )
        r2 = authed.post("/api/ai/chat", json={"messages": [{"role": "user", "content": "出库"}]})
        card2 = r2.json()["pending_actions"][0]
        assert len(card2["warnings"]) == 1
        assert "-2 箱" in card2["warnings"][0]
        assert authed.get(f"/api/products/{p1_id}").json()["total_carton_count"] == 14
        c2 = authed.post("/api/ai/actions/confirm", json={"action_token": card2["action_token"]})
        assert c2.status_code == 200
        assert c2.json()["result"]["after_carton_count"] == -2

        # 3. stock_adjust
        queued_calls.append(
            ("propose_stock_adjust", {"product_code": p1_code, "packing_qty": 24, "actual_carton_count": 6, "remark": "实盘复核"})
        )
        r3 = authed.post("/api/ai/chat", json={"messages": [{"role": "user", "content": "盘点"}]})
        card3 = r3.json()["pending_actions"][0]
        assert card3["action_type"] == "stock_adjust"
        c3 = authed.post("/api/ai/actions/confirm", json={"action_token": card3["action_token"]})
        assert c3.status_code == 200
        assert c3.json()["result"]["after_carton_count"] == 6

        # 4. batch_stock_out
        queued_calls.append(
            (
                "propose_batch_stock_out",
                {
                    "items": [
                        {"product_code": p1_code, "packing_qty": 24, "quantity": 2},
                        {"product_code": p2_code, "packing_qty": 12, "quantity": 3},
                    ],
                    "remark": "批量装车",
                },
            )
        )
        r4 = authed.post("/api/ai/chat", json={"messages": [{"role": "user", "content": "批量出库"}]})
        card4 = r4.json()["pending_actions"][0]
        assert card4["action_type"] == "batch_stock_out"
        assert len(card4["product_previews"]) == 2
        assert card4["product_previews"][0] == {
            "product_code": p1_code,
            "image_path": "products/0123456789abcdef0123456789abcdef.webp",
        }
        assert card4["product_previews"][1]["product_code"] == p2_code
        assert authed.get(f"/api/products/{p2_id}").json()["total_carton_count"] == 5
        c4 = authed.post("/api/ai/actions/confirm", json={"action_token": card4["action_token"]})
        assert c4.status_code == 200
        assert c4.json()["result"] == {"movement_count": 2, "total_cartons": 5, "total_loose_qty": 0}
        assert authed.get(f"/api/products/{p2_id}").json()["total_carton_count"] == 2

        # 5. create_product
        queued_calls.append(
            (
                "propose_create_product",
                {
                    "category_id": seed["child_cat2"]["id"],
                    "warehouse_id": seed["wh1"]["id"],
                    "original_product_code": "NEW-BOWL",
                    "size": "15cm",
                    "unit": "pcs",
                    "price": "8.80",
                    "packing_qtys": [48],
                    "remark": "AI建档",
                },
            )
        )
        r5 = authed.post("/api/ai/chat", json={"messages": [{"role": "user", "content": "新建商品"}]})
        card5 = r5.json()["pending_actions"][0]
        c5 = authed.post("/api/ai/actions/confirm", json={"action_token": card5["action_token"]})
        assert c5.status_code == 200
        p3_id = c5.json()["result"]["product_id"]
        p3_code = c5.json()["result"]["product_code"]
        assert authed.get(f"/api/products/{p3_id}").json()["original_product_code"] == "NEW-BOWL"

        # 6. update_product
        queued_calls.append(
            ("propose_update_product", {"product_code": p3_code, "price": "9.90", "remark": None})
        )
        r6 = authed.post("/api/ai/chat", json={"messages": [{"role": "user", "content": "改价清备注"}]})
        card6 = r6.json()["pending_actions"][0]
        c6 = authed.post("/api/ai/actions/confirm", json={"action_token": card6["action_token"]})
        assert c6.status_code == 200
        p3_detail = authed.get(f"/api/products/{p3_id}").json()
        assert p3_detail["price"] == "9.90"
        assert p3_detail["remark"] is None

        # 7. batch_update_category
        queued_calls.append(
            (
                "propose_batch_update_category",
                {"product_codes": [p1_code, p2_code], "category_id": seed["child_cat2"]["id"]},
            )
        )
        r7 = authed.post("/api/ai/chat", json={"messages": [{"role": "user", "content": "批量改分类"}]})
        card7 = r7.json()["pending_actions"][0]
        assert len(card7["product_previews"]) == 2
        c7 = authed.post("/api/ai/actions/confirm", json={"action_token": card7["action_token"]})
        assert c7.status_code == 200
        assert c7.json()["result"] == {"updated_count": 2}
        assert authed.get(f"/api/products/{p1_id}").json()["category_id"] == seed["child_cat2"]["id"]

        # 8. set_product_active (deactivate then reactivate)
        queued_calls.append(("propose_set_product_active", {"product_codes": [p3_code], "is_active": False}))
        r8 = authed.post("/api/ai/chat", json={"messages": [{"role": "user", "content": "停用"}]})
        card8 = r8.json()["pending_actions"][0]
        assert card8["product_previews"] == [{"product_code": p3_code, "image_path": None}]
        c8 = authed.post("/api/ai/actions/confirm", json={"action_token": card8["action_token"]})
        assert c8.status_code == 200
        assert authed.get(f"/api/products/{p3_id}").json()["is_active"] is False


def test_ai_security_replay_tamper_expiry_and_stock_drift(settings_factory) -> None:
    def handler(_request: httpx.Request, payload: dict[str, Any]) -> httpx.Response:
        if payload["messages"][-1]["role"] == "user":
            return _tool_response(
                [
                    {
                        "id": "call_out",
                        "type": "function",
                        "function": {
                            "name": "propose_stock_out",
                            "arguments": payload["messages"][-1]["content"],
                        },
                    }
                ]
            )
        return _text_response("请确认。")

    app = _build_ai_app(settings_factory, handler=handler)
    with _login_client(app) as authed:
        seed = _seed_catalog(authed)
        p1_id = seed["prod1"]["id"]
        p1_code = seed["prod1"]["product_code"]
        p1_pkg_id = seed["prod1"]["packagings"][0]["id"]

        args_json = json.dumps({"product_code": p1_code, "packing_qty": 24, "quantity": 2})
        chat_res = authed.post("/api/ai/chat", json={"messages": [{"role": "user", "content": args_json}]})
        token = chat_res.json()["pending_actions"][0]["action_token"]

        # Tampered token rejected
        tampered = token[:-4] + ("AAAA" if not token.endswith("AAAA") else "BBBB")
        assert authed.post("/api/ai/actions/confirm", json={"action_token": tampered}).status_code == 400

        # Expired token rejected
        expired_token, _ = sign_action_token(
            ActionProposal(
                action_type="stock_out",
                title="商品出库",
                tone="warning",
                summary_lines=[],
                warnings=[],
                payload={"product_id": p1_id, "product_packaging_id": p1_pkg_id, "quantity": 1},
                snapshots=[{"product_id": p1_id, "product_packaging_id": p1_pkg_id, "expected_carton_count": 10}],
            ),
            secret_key=app.state.settings.auth_secret_key,
            now=int(time.time()) - 700,
        )
        assert (
            authed.post("/api/ai/actions/confirm", json={"action_token": expired_token}).status_code
            == 400
        )

        # Stock drift between preview and confirm rejected with 409
        authed.post(
            f"/api/products/{p1_id}/stock/in",
            json={"product_packaging_id": p1_pkg_id, "quantity": 1},
        )
        drift_res = authed.post("/api/ai/actions/confirm", json={"action_token": token})
        assert drift_res.status_code == 409
        assert "库存已发生变化" in drift_res.json()["detail"]

        # Fresh proposal succeeds once, replay blocked with 409
        fresh_res = authed.post("/api/ai/chat", json={"messages": [{"role": "user", "content": args_json}]})
        fresh_token = fresh_res.json()["pending_actions"][0]["action_token"]
        assert authed.post("/api/ai/actions/confirm", json={"action_token": fresh_token}).status_code == 200
        replay_res = authed.post("/api/ai/actions/confirm", json={"action_token": fresh_token})
        assert replay_res.status_code == 409


def test_ai_proposal_validation_feedback_and_upstream_errors(settings_factory) -> None:
    seen_tool_errors: list[str] = []
    mode = {"current": "ambiguous_pkg"}

    def handler(_request: httpx.Request, payload: dict[str, Any]) -> httpx.Response:
        if mode["current"] == "timeout":
            raise httpx.ReadTimeout("timed out")
        if mode["current"] == "upstream_401":
            return httpx.Response(401, json={"error": {"message": "bad key sk-secret-test-key"}})

        if payload["messages"][-1]["role"] == "tool":
            err_obj = json.loads(payload["messages"][-1]["content"])
            seen_tool_errors.append(err_obj["error"])
            return _text_response(err_obj["error"])

        return _tool_response(
            [
                {
                    "id": "call_bad",
                    "type": "function",
                    "function": {
                        "name": mode["current"][0],
                        "arguments": json.dumps(mode["current"][1]),
                    },
                }
            ]
        )

    app = _build_ai_app(settings_factory, handler=handler)
    with _login_client(app) as authed:
        seed = _seed_catalog(authed)

        # Multi-packaging product without specifying packing_qty
        mode["current"] = ("propose_stock_out", {"product_code": seed["prod2"]["product_code"], "quantity": 1})
        res1 = authed.post("/api/ai/chat", json={"messages": [{"role": "user", "content": "出库"}]})
        assert res1.status_code == 200
        assert res1.json()["pending_actions"] == []
        assert "多个库存规格" in seen_tool_errors[-1]

        # Non-existent product_code rejected clearly
        mode["current"] = ("propose_stock_out", {"product_code": "999999", "quantity": 1})
        res_missing = authed.post("/api/ai/chat", json={"messages": [{"role": "user", "content": "出库"}]})
        assert res_missing.status_code == 200
        assert res_missing.json()["pending_actions"] == []
        assert "不存在" in seen_tool_errors[-1]

        # Invalid packing_qty on multi-packaging product rejected clearly
        mode["current"] = ("propose_stock_out", {"product_code": seed["prod2"]["product_code"], "packing_qty": 99, "quantity": 1})
        res_bad_pkg = authed.post("/api/ai/chat", json={"messages": [{"role": "user", "content": "出库"}]})
        assert res_bad_pkg.status_code == 200
        assert res_bad_pkg.json()["pending_actions"] == []
        assert "不存在装箱数为 99" in seen_tool_errors[-1]

        # Level-1 category rejected gracefully when creating product
        mode["current"] = (
            "propose_create_product",
            {"category_id": seed["root_cat"]["id"], "warehouse_id": seed["wh1"]["id"]},
        )
        res2 = authed.post("/api/ai/chat", json={"messages": [{"role": "user", "content": "建品"}]})
        assert res2.status_code == 200
        assert res2.json()["pending_actions"] == []
        assert "二级分类" in seen_tool_errors[-1]

        # Upstream timeout -> 504
        mode["current"] = "timeout"
        res3 = authed.post("/api/ai/chat", json={"messages": [{"role": "user", "content": "超时"}]})
        assert res3.status_code == 504

        # Upstream 401 -> 502 without leaking AI_API_KEY
        mode["current"] = "upstream_401"
        res4 = authed.post("/api/ai/chat", json={"messages": [{"role": "user", "content": "鉴权失败"}]})
        assert res4.status_code == 502
        assert "sk-secret-test-key" not in res4.text


def test_ai_loose_stock_proposals_and_confirm(settings_factory) -> None:
    queued_calls: list[tuple[str, dict[str, Any]]] = []

    def handler(_request: httpx.Request, payload: dict[str, Any]) -> httpx.Response:
        if payload["messages"][-1]["role"] == "user":
            tool_name, args = queued_calls.pop(0)
            return _tool_response(
                [
                    {
                        "id": "call_loose",
                        "type": "function",
                        "function": {"name": tool_name, "arguments": json.dumps(args)},
                    }
                ]
            )
        return _text_response("已生成散件操作卡片。")

    app = _build_ai_app(settings_factory, handler=handler)
    with _login_client(app) as authed:
        seed = _seed_catalog(authed)
        wh1_id = seed["wh1"]["id"]
        child_id = seed["child_cat2"]["id"]

        # 1. Create loose product
        queued_calls.append(
            (
                "propose_create_product",
                {
                    "category_id": child_id,
                    "warehouse_id": wh1_id,
                    "unit": "pcs",
                    "stock_unit_type": "loose",
                    "remark": "散件款",
                },
            )
        )
        r1 = authed.post("/api/ai/chat", json={"messages": [{"role": "user", "content": "建散件款"}]})
        c1 = authed.post("/api/ai/actions/confirm", json={"action_token": r1.json()["pending_actions"][0]["action_token"]})
        assert c1.status_code == 200
        p_id = c1.json()["result"]["product_id"]
        p_code = c1.json()["result"]["product_code"]

        # 2. Loose stock in
        queued_calls.append(("propose_stock_in", {"product_code": p_code, "stock_unit_type": "loose", "quantity": 50}))
        r2 = authed.post("/api/ai/chat", json={"messages": [{"role": "user", "content": "散件入库"}]})
        card2 = r2.json()["pending_actions"][0]
        assert "50 pcs" in " ".join(card2["summary_lines"])
        c2 = authed.post("/api/ai/actions/confirm", json={"action_token": card2["action_token"]})
        assert c2.status_code == 200
        assert authed.get(f"/api/products/{p_id}").json()["loose_qty"] == 50

        # 3. Loose stock out
        queued_calls.append(("propose_stock_out", {"product_code": p_code, "stock_unit_type": "loose", "quantity": 20}))
        r3 = authed.post("/api/ai/chat", json={"messages": [{"role": "user", "content": "散件出库"}]})
        c3 = authed.post("/api/ai/actions/confirm", json={"action_token": r3.json()["pending_actions"][0]["action_token"]})
        assert c3.status_code == 200
        assert authed.get(f"/api/products/{p_id}").json()["loose_qty"] == 30

        # 4. Loose stock adjust
        queued_calls.append(
            (
                "propose_stock_adjust",
                {
                    "product_code": p_code,
                    "stock_unit_type": "loose",
                    "actual_carton_count": 45,
                    "remark": "散件复盘",
                },
            )
        )
        r4 = authed.post("/api/ai/chat", json={"messages": [{"role": "user", "content": "散件盘点"}]})
        c4 = authed.post("/api/ai/actions/confirm", json={"action_token": r4.json()["pending_actions"][0]["action_token"]})
        assert c4.status_code == 200
        assert authed.get(f"/api/products/{p_id}").json()["loose_qty"] == 45

        # 5. Batch stock out with loose item
        queued_calls.append(
            (
                "propose_batch_stock_out",
                {
                    "items": [{"product_code": p_code, "stock_unit_type": "loose", "quantity": 10}],
                    "remark": "批量散件",
                },
            )
        )
        r5 = authed.post("/api/ai/chat", json={"messages": [{"role": "user", "content": "批量散件出库"}]})
        c5 = authed.post("/api/ai/actions/confirm", json={"action_token": r5.json()["pending_actions"][0]["action_token"]})
        assert c5.status_code == 200
        assert c5.json()["result"] == {"movement_count": 1, "total_cartons": 0, "total_loose_qty": 10}
        assert authed.get(f"/api/products/{p_id}").json()["loose_qty"] == 35

        # 6. Create carton product with outer carton dimensions, then update dimensions via AI
        queued_calls.append(
            (
                "propose_create_product",
                {
                    "category_id": seed["child_cat1"]["id"],
                    "warehouse_id": seed["wh1"]["id"],
                    "unit": "pcs",
                    "packing_qtys": [24],
                    "carton_length_cm": "50",
                    "carton_width_cm": "40",
                    "carton_height_cm": "30",
                },
            )
        )
        r6 = authed.post("/api/ai/chat", json={"messages": [{"role": "user", "content": "建带外箱尺寸款"}]})
        card6 = r6.json()["pending_actions"][0]
        assert "50×40×30 cm" in " ".join(card6["summary_lines"])
        c6 = authed.post("/api/ai/actions/confirm", json={"action_token": card6["action_token"]})
        assert c6.status_code == 200
        dim_prod_id = c6.json()["result"]["product_id"]
        dim_prod_code = c6.json()["result"]["product_code"]
        assert authed.get(f"/api/products/{dim_prod_id}").json()["packagings"][0]["carton_length_cm"] == "50.00"

        queued_calls.append(
            (
                "propose_update_product",
                {
                    "product_code": dim_prod_code,
                    "packaging_dimensions": [
                        {
                            "packing_qty": 24,
                            "carton_length_cm": "52.5",
                            "carton_width_cm": "41",
                            "carton_height_cm": "32",
                        }
                    ],
                },
            )
        )
        r7 = authed.post("/api/ai/chat", json={"messages": [{"role": "user", "content": "改外箱尺寸"}]})
        card7 = r7.json()["pending_actions"][0]
        assert "50×40×30 cm → 52.5×41×32 cm" in " ".join(card7["summary_lines"])
        c7 = authed.post("/api/ai/actions/confirm", json={"action_token": card7["action_token"]})
        assert c7.status_code == 200
        updated_pkg = authed.get(f"/api/products/{dim_prod_id}").json()["packagings"][0]
        assert updated_pkg["carton_length_cm"] == "52.50"
        assert updated_pkg["carton_width_cm"] == "41.00"
        assert updated_pkg["carton_height_cm"] == "32.00"
