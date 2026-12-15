"""Tests for the customer backfill CLI script."""

from __future__ import annotations

from pathlib import Path
import sqlite3

from scripts.backfill_customers import classify_outbound_remark, main as backfill_main


def test_classify_outbound_remark_rules() -> None:
    created = "2026-12-02 07:00:00"

    # Part 1 standard
    r_std = classify_outbound_remark("11.28信大\n", created)
    assert (r_std.customer_name, r_std.outbound_date, r_std.bucket, r_std.known) == (
        "信大",
        "2026-11-28",
        "standard",
        True,
    )

    r_bb = classify_outbound_remark("10.14BB88", "2026-10-25 02:00:00")
    assert (r_bb.customer_name, r_bb.outbound_date, r_bb.bucket) == (
        "BB88",
        "2026-10-14",
        "standard",
    )

    # New post-12/4 standard & visual outbound
    r_new = classify_outbound_remark("12.10 新客户", "2026-12-12 03:00:00")
    assert (r_new.customer_name, r_new.outbound_date, r_new.bucket, r_new.known) == (
        "新客户",
        "2026-12-10",
        "standard",
        False,
    )

    r_vis = classify_outbound_remark("客户：王总 送货单 88", "2026-12-12 03:00:00")
    assert (r_vis.customer_name, r_vis.outbound_date, r_vis.bucket) == (
        "王总",
        None,
        "visual_outbound",
    )

    # 2A approved suffixed
    r_sr = classify_outbound_remark("11.1 SR装柜 12*48紫盘售完", "2026-11-02 03:00:00")
    assert (r_sr.customer_name, r_sr.outbound_date, r_sr.bucket) == (
        "SR",
        "2026-11-01",
        "approved_2a",
    )

    # 2B KLD merged to KLD, undated
    for raw in ("KLD潮州", "kld潮州，1箱*48个", "kld佛山\n", "KLD"):
        r_kld = classify_outbound_remark(raw, "2026-10-15 03:00:00")
        assert (r_kld.customer_name, r_kld.outbound_date, r_kld.bucket) == (
            "KLD",
            None,
            "approved_2b",
        )

    # 2C pure date
    r_date = classify_outbound_remark("11.29", created)
    assert (r_date.customer_name, r_date.outbound_date, r_date.bucket) == (
        None,
        "2026-11-29",
        "date_only",
    )

    # 2D 6个柜 -> 煮鸡蛋, others skipped
    r_6 = classify_outbound_remark("6个柜：红-100 黑-69已完", "2026-10-22 03:00:00")
    assert (r_6.customer_name, r_6.outbound_date, r_6.bucket) == (
        "煮鸡蛋",
        None,
        "approved_2d",
    )
    r_err = classify_outbound_remark("入仓错误", created)
    assert (r_err.customer_name, r_err.outbound_date, r_err.bucket) == (
        None,
        None,
        "skipped_non_customer",
    )

    # Unknown non-standard remark safely skipped
    r_unk = classify_outbound_remark("临时调拨测试批次", created)
    assert (r_unk.customer_name, r_unk.outbound_date, r_unk.bucket) == (
        None,
        None,
        "unknown_needs_review",
    )


def test_backfill_cli_dry_run_apply_and_idempotency(auth_client, app_settings, capsys) -> None:
    wh = auth_client.post("/api/warehouses", json={"name": "主仓"}).json()
    root = auth_client.post("/api/categories", json={"name": "家居"}).json()
    cat = auth_client.post(
        "/api/categories", json={"name": "杯具", "parent_id": root["id"]}
    ).json()
    prod = auth_client.post(
        "/api/products",
        json={
            "category_id": cat["id"],
            "warehouse_id": wh["id"],
            "unit": "pcs",
            "packagings": [{"packing_qty": 12}],
        },
    ).json()
    pack_id = prod["packagings"][0]["id"]

    auth_client.post(
        f"/api/products/{prod['id']}/stock/in",
        json={"product_packaging_id": pack_id, "quantity": 100, "remark": "11.1 采购"},
    )
    for remark in (
        "11.28 信大",
        "kld潮州",
        "6个柜",
        "11.29",
        "入仓错误",
        "12.10 新客户",
        "未知特殊备注XYZ",
    ):
        assert (
            auth_client.post(
                f"/api/products/{prod['id']}/stock/out",
                json={"product_packaging_id": pack_id, "quantity": 1, "remark": remark},
            ).status_code
            == 201
        )

    db_url = app_settings.database_url
    db_path = Path(app_settings.data_dir) / "inventory.db"

    # Dry-run writes nothing
    assert backfill_main(["--database-url", db_url]) == 0
    out_dry = capsys.readouterr().out
    assert "DRY-RUN" in out_dry
    assert "未知特殊备注XYZ" in out_dry
    assert auth_client.get("/api/customers").json() == []

    # Apply writes expected customers & movement attribution, preserves remark & stock
    assert backfill_main(["--database-url", db_url, "--apply"]) == 0
    capsys.readouterr()

    customers = {c["name"]: c for c in auth_client.get("/api/customers").json()}
    assert set(customers.keys()) == {"信大", "KLD", "煮鸡蛋", "新客户"}
    assert auth_client.get(f"/api/products/{prod['id']}").json()["total_carton_count"] == 93

    with sqlite3.connect(db_path) as con:
        rows = {
            r[0]: (r[1], r[2], r[3])
            for r in con.execute(
                "SELECT remark, movement_type, customer_id, outbound_date "
                "FROM inventory_movements ORDER BY id"
            ).fetchall()
        }
    assert rows["11.1 采购"][1:] == (None, None)
    assert rows["11.28 信大"][1] == customers["信大"]["id"]
    assert rows["11.28 信大"][2] is not None
    assert rows["kld潮州"][1:] == (customers["KLD"]["id"], None)
    assert rows["6个柜"][1:] == (customers["煮鸡蛋"]["id"], None)
    assert rows["11.29"][1] is None and rows["11.29"][2] is not None
    assert rows["入仓错误"][1:] == (None, None)
    assert rows["未知特殊备注XYZ"][1:] == (None, None)

    # Re-running apply is idempotent (0 new updates)
    assert backfill_main(["--database-url", db_url, "--apply"]) == 0
    out_second = capsys.readouterr().out
    assert "Rows updated: 0" in out_second
