"""Shared pytest fixtures for isolated SQLite + Alembic + FastAPI testing."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient

API_DIR = Path(__file__).resolve().parent.parent
if str(API_DIR) not in sys.path:
    sys.path.insert(0, str(API_DIR))

from app.auth import hash_password  # noqa: E402
from app.config import Settings  # noqa: E402
from app.main import create_app  # noqa: E402


TEST_USERNAME = "admin"
TEST_PASSWORD = "v3-test-password"
TEST_PASSWORD_HASH = hash_password(TEST_PASSWORD)
TEST_SECRET_KEY = "test-secret-key-at-least-32-bytes-long"


def run_alembic_upgrade(database_url: str) -> None:
    alembic_cfg = Config(str(API_DIR / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(API_DIR / "alembic"))
    alembic_cfg.set_main_option("sqlalchemy.url", database_url)
    command.upgrade(alembic_cfg, "head")


@pytest.fixture()
def settings_factory(tmp_path: Path):
    def _build(**overrides) -> Settings:
        data_dir = overrides.pop("data_dir", tmp_path / "data")
        database_url = overrides.pop(
            "database_url",
            f"sqlite:///{(data_dir / 'inventory.db').as_posix()}",
        )
        run_alembic_upgrade(database_url)
        defaults = dict(
            data_dir=data_dir,
            database_url=database_url,
            auth_username=TEST_USERNAME,
            auth_password_hash=TEST_PASSWORD_HASH,
            auth_secret_key=TEST_SECRET_KEY,
            session_ttl_days=7,
            cookie_secure=False,
            trust_proxy_headers=True,
            login_rate_limit_max=10,
            login_rate_limit_window_seconds=900,
            quote_overseas_title="XINMAO HOME CRAFTS — WHOLESALE QUOTATION",
            backup_enabled=False,
            static_dir=None,
        )
        defaults.update(overrides)
        return Settings(**defaults)

    return _build


@pytest.fixture()
def app_settings(settings_factory) -> Settings:
    return settings_factory()


@pytest.fixture()
def app(app_settings: Settings):
    return create_app(app_settings)


@pytest.fixture()
def client(app):
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture()
def auth_client(app):
    with TestClient(app) as test_client:
        response = test_client.post(
            "/api/auth/login",
            json={"username": TEST_USERNAME, "password": TEST_PASSWORD},
        )
        assert response.status_code == 200, response.text
        yield test_client


@pytest.fixture()
def db_session(app):
    session = app.state.session_factory()
    try:
        yield session
    finally:
        session.close()
