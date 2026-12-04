"""Application settings loaded from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


API_DIR = Path(__file__).resolve().parent.parent


def _parse_bool(value: str | None, *, default: bool) -> bool:
    if value is None or not value.strip():
        return default
    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"Invalid boolean setting: {value!r}")


def _parse_int(value: str | None, *, default: int, minimum: int = 1) -> int:
    if value is None or not value.strip():
        return default
    parsed = int(value.strip())
    if parsed < minimum:
        raise ValueError(f"Integer setting must be >= {minimum}, got {parsed}")
    return parsed


def _default_data_dir() -> Path:
    env_dir = os.getenv("DATA_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    return (API_DIR / "data").resolve()


def _default_database_url(data_dir: Path) -> str:
    env_url = os.getenv("DATABASE_URL", "").strip()
    if env_url:
        return env_url
    return f"sqlite:///{(data_dir / 'inventory.db').as_posix()}"


@dataclass(frozen=True)
class Settings:
    data_dir: Path = field(default_factory=_default_data_dir)
    database_url: str = ""
    auth_username: str = ""
    auth_password_hash: str = field(default="", repr=False)
    auth_secret_key: str = field(default="", repr=False)
    session_ttl_days: int = 7
    cookie_secure: bool = True
    trust_proxy_headers: bool = True
    login_rate_limit_max: int = 10
    login_rate_limit_window_seconds: int = 900
    quote_overseas_title: str = "XINMAO HOME CRAFTS — WHOLESALE QUOTATION"
    cors_origins: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        resolved_data_dir = Path(self.data_dir).expanduser().resolve()
        object.__setattr__(self, "data_dir", resolved_data_dir)
        if not self.database_url:
            object.__setattr__(
                self,
                "database_url",
                f"sqlite:///{(resolved_data_dir / 'inventory.db').as_posix()}",
            )

    @property
    def uploads_dir(self) -> Path:
        return self.data_dir / "uploads"

    @property
    def product_images_dir(self) -> Path:
        return self.uploads_dir / "products"

    @property
    def backups_dir(self) -> Path:
        return self.data_dir / "backups"

    @classmethod
    def from_env(cls) -> "Settings":
        data_dir = _default_data_dir()
        cors_raw = os.getenv("CORS_ORIGINS", "")
        cors_origins = tuple(
            origin.strip().rstrip("/")
            for origin in cors_raw.split(",")
            if origin.strip()
        )
        overseas_title = (
            os.getenv("QUOTE_OVERSEAS_TITLE", "").strip()
            or "XINMAO HOME CRAFTS — WHOLESALE QUOTATION"
        )
        return cls(
            data_dir=data_dir,
            database_url=_default_database_url(data_dir),
            auth_username=os.getenv("AUTH_USERNAME", "").strip(),
            auth_password_hash=os.getenv("AUTH_PASSWORD_HASH", "").strip(),
            auth_secret_key=os.getenv("AUTH_SECRET_KEY", "").strip(),
            session_ttl_days=_parse_int(os.getenv("SESSION_TTL_DAYS"), default=7, minimum=1),
            cookie_secure=_parse_bool(os.getenv("COOKIE_SECURE"), default=True),
            trust_proxy_headers=_parse_bool(os.getenv("TRUST_PROXY_HEADERS"), default=True),
            login_rate_limit_max=_parse_int(os.getenv("LOGIN_RATE_LIMIT_MAX"), default=10, minimum=1),
            login_rate_limit_window_seconds=_parse_int(
                os.getenv("LOGIN_RATE_LIMIT_WINDOW_SECONDS"), default=900, minimum=1
            ),
            quote_overseas_title=overseas_title,
            cors_origins=cors_origins,
        )
