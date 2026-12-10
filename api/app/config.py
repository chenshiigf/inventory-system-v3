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


def _parse_int(
    value: str | None,
    *,
    default: int,
    minimum: int = 1,
    maximum: int | None = None,
) -> int:
    if value is None or not value.strip():
        return default
    parsed = int(value.strip())
    if parsed < minimum or (maximum is not None and parsed > maximum):
        raise ValueError(f"Integer setting out of range [{minimum}, {maximum}]: {parsed}")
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
    backup_enabled: bool = True
    backup_db_retention_days: int = 14
    backup_full_retention_weeks: int = 8
    backup_daily_hour: int = 3
    backup_daily_minute: int = 30
    backup_weekly_weekday: int = 6
    backup_weekly_hour: int = 4
    backup_weekly_minute: int = 0
    static_dir: Path | None = None
    ai_api_key: str = field(default="", repr=False)
    ai_base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    ai_model: str = "qwen-plus"
    ai_timeout_seconds: int = 60
    ai_vl_model: str = "qwen3-vl-plus"
    ai_embed_model: str = "qwen3-vl-embedding"
    ai_embed_endpoint: str = (
        "https://dashscope.aliyuncs.com/api/v1/services/embeddings/multimodal-embedding/multimodal-embedding"
    )
    ai_outbound_ttl_days: int = 7
    agent_api_token: str = field(default="", repr=False)
    agent_api_readonly: bool = True

    def __post_init__(self) -> None:
        resolved_data_dir = Path(self.data_dir).expanduser().resolve()
        object.__setattr__(self, "data_dir", resolved_data_dir)
        if not self.database_url:
            object.__setattr__(
                self,
                "database_url",
                f"sqlite:///{(resolved_data_dir / 'inventory.db').as_posix()}",
            )
        if self.static_dir is not None:
            object.__setattr__(
                self,
                "static_dir",
                Path(self.static_dir).expanduser().resolve(),
            )
        object.__setattr__(self, "ai_base_url", self.ai_base_url.strip().rstrip("/"))
        object.__setattr__(self, "ai_model", self.ai_model.strip())
        object.__setattr__(self, "ai_vl_model", self.ai_vl_model.strip())
        object.__setattr__(self, "ai_embed_model", self.ai_embed_model.strip())
        object.__setattr__(self, "ai_embed_endpoint", self.ai_embed_endpoint.strip().rstrip("/"))

    @property
    def uploads_dir(self) -> Path:
        return self.data_dir / "uploads"

    @property
    def product_images_dir(self) -> Path:
        return self.uploads_dir / "products"

    @property
    def backups_dir(self) -> Path:
        return self.data_dir / "backups"

    @property
    def ai_enabled(self) -> bool:
        return bool(self.ai_api_key and self.ai_base_url and self.ai_model)

    @property
    def ai_vectors_db_path(self) -> Path:
        return self.data_dir / "ai_vectors.sqlite"

    @property
    def ai_outbound_work_dir(self) -> Path:
        return self.data_dir / "ai_outbound_work"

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
        static_env = os.getenv("STATIC_DIR", "").strip()
        if static_env:
            static_dir: Path | None = Path(static_env).expanduser().resolve()
        else:
            default_static = (API_DIR.parent / "web" / "dist").resolve()
            static_dir = default_static if (default_static / "index.html").is_file() else None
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
            backup_enabled=_parse_bool(os.getenv("BACKUP_ENABLED"), default=True),
            backup_db_retention_days=_parse_int(
                os.getenv("BACKUP_DB_RETENTION_DAYS"), default=14, minimum=1
            ),
            backup_full_retention_weeks=_parse_int(
                os.getenv("BACKUP_FULL_RETENTION_WEEKS"), default=8, minimum=1
            ),
            backup_daily_hour=_parse_int(
                os.getenv("BACKUP_DAILY_HOUR"), default=3, minimum=0, maximum=23
            ),
            backup_daily_minute=_parse_int(
                os.getenv("BACKUP_DAILY_MINUTE"), default=30, minimum=0, maximum=59
            ),
            backup_weekly_weekday=_parse_int(
                os.getenv("BACKUP_WEEKLY_WEEKDAY"), default=6, minimum=0, maximum=6
            ),
            backup_weekly_hour=_parse_int(
                os.getenv("BACKUP_WEEKLY_HOUR"), default=4, minimum=0, maximum=23
            ),
            backup_weekly_minute=_parse_int(
                os.getenv("BACKUP_WEEKLY_MINUTE"), default=0, minimum=0, maximum=59
            ),
            static_dir=static_dir,
            ai_api_key=os.getenv("AI_API_KEY", "").strip(),
            ai_base_url=(
                os.getenv("AI_BASE_URL", "").strip()
                or "https://dashscope.aliyuncs.com/compatible-mode/v1"
            ),
            ai_model=os.getenv("AI_MODEL", "").strip() or "qwen-plus",
            ai_timeout_seconds=_parse_int(
                os.getenv("AI_TIMEOUT_SECONDS"), default=60, minimum=5, maximum=300
            ),
            ai_vl_model=os.getenv("AI_VL_MODEL", "").strip() or "qwen3-vl-plus",
            ai_embed_model=os.getenv("AI_EMBED_MODEL", "").strip() or "qwen3-vl-embedding",
            ai_embed_endpoint=(
                os.getenv("AI_EMBED_ENDPOINT", "").strip()
                or "https://dashscope.aliyuncs.com/api/v1/services/embeddings/multimodal-embedding/multimodal-embedding"
            ),
            ai_outbound_ttl_days=_parse_int(
                os.getenv("AI_OUTBOUND_TTL_DAYS"), default=7, minimum=1, maximum=365
            ),
            agent_api_token=os.getenv("AGENT_API_TOKEN", "").strip(),
            agent_api_readonly=_parse_bool(os.getenv("AGENT_API_READONLY"), default=True),
        )
