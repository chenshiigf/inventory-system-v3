"""Tests for Alembic initial schema, SQLite pragmas, and single-account auth."""

from __future__ import annotations

import sqlite3
import time

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from app.auth import SESSION_COOKIE_NAME, create_session_token, verify_session_token
from app.database import begin_write_transaction
from app.main import create_app
from app.models import Category, Product, ProductPackaging, Warehouse
from tests.conftest import TEST_PASSWORD, TEST_SECRET_KEY, TEST_USERNAME


def test_alembic_creates_six_tables_and_sqlite_pragmas(app, db_session) -> None:
    tables = set(inspect(app.state.engine).get_table_names())
    assert tables == {
        "alembic_version",
        "warehouses",
        "categories",
        "customers",
        "products",
        "product_packagings",
        "inventory_movements",
        "product_code_months",
        "batch_outbound_commits",
    }

    assert db_session.execute(text("PRAGMA foreign_keys")).scalar_one() == 1
    assert db_session.execute(text("PRAGMA journal_mode")).scalar_one().lower() == "wal"

    # Verify BEGIN IMMEDIATE works cleanly at transaction start.
    begin_write_transaction(db_session)
    assert db_session.in_transaction()
    db_session.rollback()


def test_sqlite_autoincrement_prevents_packaging_id_reuse(db_session) -> None:
    wh = Warehouse(name="主仓")
    parent = Category(name="家居")
    db_session.add_all([wh, parent])
    db_session.flush()
    child = Category(name="杯具", parent_id=parent.id)
    db_session.add(child)
    db_session.flush()

    product = Product(category_id=child.id, warehouse_id=wh.id, product_code="261201", size="10cm")
    db_session.add(product)
    db_session.flush()

    first = ProductPackaging(product_id=product.id, packing_qty=12, carton_count=0, sort_order=0)
    db_session.add(first)
    db_session.commit()
    first_id = first.id

    db_session.delete(first)
    db_session.commit()

    second = ProductPackaging(product_id=product.id, packing_qty=24, carton_count=0, sort_order=0)
    db_session.add(second)
    db_session.commit()
    assert second.id > first_id


def test_case_insensitive_unique_constraints_on_warehouse_and_category(db_session) -> None:
    db_session.add(Warehouse(name="MainWarehouse"))
    db_session.commit()

    db_session.add(Warehouse(name="mainwarehouse"))
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    parent = Category(name="Kitchen")
    db_session.add(parent)
    db_session.commit()

    db_session.add(Category(name="kitchen"))
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    db_session.add(Category(name="Mugs", parent_id=parent.id))
    db_session.commit()

    db_session.add(Category(name="mugs", parent_id=parent.id))
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_health_is_public_and_auth_flow_works(client: TestClient) -> None:
    assert client.get("/api/health").json() == {"status": "ok"}
    assert client.get("/api/auth/me").status_code == 401

    bad = client.post(
        "/api/auth/login",
        json={"username": TEST_USERNAME, "password": "wrong-password"},
    )
    assert bad.status_code == 401

    ok = client.post(
        "/api/auth/login",
        json={"username": TEST_USERNAME, "password": TEST_PASSWORD},
    )
    assert ok.status_code == 200
    assert ok.json() == {"authenticated": True, "username": TEST_USERNAME}
    assert SESSION_COOKIE_NAME in ok.cookies

    me = client.get("/api/auth/me")
    assert me.status_code == 200
    assert me.json() == {"authenticated": True, "username": TEST_USERNAME}

    cross_site = client.post(
        "/api/auth/logout",
        headers={"Sec-Fetch-Site": "cross-site"},
    )
    assert cross_site.status_code == 200  # logout does not depend on require_auth

    out = client.post("/api/auth/logout")
    assert out.status_code == 200
    assert client.get("/api/auth/me").status_code == 401


def test_session_token_expiry_and_tampering(client: TestClient) -> None:
    now = int(time.time())
    valid = create_session_token(TEST_USERNAME, TEST_SECRET_KEY, ttl_seconds=60, now=now)
    assert verify_session_token(valid, TEST_SECRET_KEY, now=now + 10) == TEST_USERNAME
    assert verify_session_token(valid, TEST_SECRET_KEY, now=now + 61) is None

    tampered = valid[:-1] + ("A" if valid[-1] != "A" else "B")
    assert verify_session_token(tampered, TEST_SECRET_KEY, now=now) is None

    # Explicitly cover base64url trailing-bit malleability (last char 'A' -> 'B').
    fixed_now = 1796361381
    fixed_token = create_session_token(TEST_USERNAME, TEST_SECRET_KEY, ttl_seconds=60, now=fixed_now)
    assert fixed_token.endswith("A")
    assert verify_session_token(fixed_token[:-1] + "B", TEST_SECRET_KEY, now=fixed_now) is None

    client.cookies.set(SESSION_COOKIE_NAME, tampered)
    assert client.get("/api/auth/me").status_code == 401


def test_login_rate_limiter_blocks_after_threshold_and_resets(settings_factory) -> None:
    settings = settings_factory(login_rate_limit_max=2, login_rate_limit_window_seconds=60)
    app = create_app(settings)
    with TestClient(app) as c:
        headers = {"X-Real-IP": "203.0.113.10"}
        assert c.post("/api/auth/login", json={"username": TEST_USERNAME, "password": "bad"}, headers=headers).status_code == 401
        assert c.post("/api/auth/login", json={"username": TEST_USERNAME, "password": "bad"}, headers=headers).status_code == 401
        assert c.post("/api/auth/login", json={"username": TEST_USERNAME, "password": "bad"}, headers=headers).status_code == 429

        # Another IP is unaffected and succeeds, clearing its own limiter.
        other_headers = {"X-Real-IP": "203.0.113.11"}
        assert c.post("/api/auth/login", json={"username": TEST_USERNAME, "password": TEST_PASSWORD}, headers=other_headers).status_code == 200


def test_unconfigured_auth_returns_503(settings_factory) -> None:
    settings = settings_factory(auth_username="", auth_password_hash="", auth_secret_key="")
    app = create_app(settings)
    with TestClient(app) as c:
        assert c.post("/api/auth/login", json={"username": "a", "password": "b"}).status_code == 503
        assert c.get("/api/auth/me").status_code == 503
