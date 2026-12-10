"""Single-account bcrypt authentication, signed session cookies, and IP rate limiting."""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import threading
import time
from collections import defaultdict, deque

import bcrypt
from fastapi import HTTPException, Request, status

from app.config import Settings


SESSION_COOKIE_NAME = "inventory_session"
_MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_AGENT_READONLY_POST_PATHS = frozenset(
    {
        "/api/products/batch/export-quote",
        "/api/inventory/batch-outbound/preview",
    }
)


def hash_password(password: str) -> str:
    if not password:
        raise ValueError("Password cannot be empty")
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("ascii")


def verify_password(password: str, password_hash: str) -> bool:
    if not password or not password_hash:
        return False
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("ascii"))
    except (ValueError, UnicodeEncodeError):
        return False


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64decode(encoded: str) -> bytes:
    padding = "=" * (-len(encoded) % 4)
    return base64.urlsafe_b64decode(encoded + padding)


def create_session_token(username: str, secret_key: str, *, ttl_seconds: int, now: int | None = None) -> str:
    issued_at = int(time.time()) if now is None else now
    payload = json.dumps(
        {"sub": username, "exp": issued_at + ttl_seconds},
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("utf-8")
    body = _b64encode(payload)
    signature = hmac.new(secret_key.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest()
    return f"{body}.{_b64encode(signature)}"


def verify_session_token(token: str, secret_key: str, *, now: int | None = None) -> str | None:
    if not token or not secret_key or "." not in token:
        return None
    body, signature_text = token.split(".", 1)
    expected = hmac.new(secret_key.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest()
    if not hmac.compare_digest(signature_text, _b64encode(expected)):
        return None
    try:
        payload = json.loads(_b64decode(body).decode("utf-8"))
    except (ValueError, UnicodeDecodeError, TypeError):
        return None
    if not isinstance(payload, dict):
        return None
    subject = payload.get("sub")
    expires_at = payload.get("exp")
    current_time = int(time.time()) if now is None else now
    if not isinstance(subject, str) or not subject or type(expires_at) is not int:
        return None
    if expires_at <= current_time:
        return None
    return subject


class LoginRateLimiter:
    """Thread-safe sliding window failure limiter per client IP."""

    def __init__(self, max_attempts: int = 10, window_seconds: int = 900) -> None:
        self.max_attempts = max_attempts
        self.window_seconds = window_seconds
        self._lock = threading.Lock()
        self._failures: dict[str, deque[float]] = defaultdict(deque)

    def _prune(self, bucket: deque[float], now: float) -> None:
        cutoff = now - self.window_seconds
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()

    def check(self, client_ip: str, *, now: float | None = None) -> None:
        current = time.monotonic() if now is None else now
        with self._lock:
            bucket = self._failures.get(client_ip)
            if not bucket:
                return
            self._prune(bucket, current)
            if not bucket:
                del self._failures[client_ip]
                return
            if len(bucket) >= self.max_attempts:
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail="登录失败次数过多，请稍后再试。",
                )

    def record_failure(self, client_ip: str, *, now: float | None = None) -> None:
        current = time.monotonic() if now is None else now
        with self._lock:
            bucket = self._failures[client_ip]
            self._prune(bucket, current)
            bucket.append(current)

    def clear(self, client_ip: str) -> None:
        with self._lock:
            self._failures.pop(client_ip, None)


def _valid_ip(candidate: str) -> str | None:
    try:
        return str(ipaddress.ip_address(candidate.strip()))
    except ValueError:
        return None


def extract_client_ip(request: Request, *, trust_proxy_headers: bool) -> str:
    if trust_proxy_headers:
        for header in ("x-real-ip", "x-forwarded-for"):
            raw = request.headers.get(header)
            if raw:
                first = raw.split(",", 1)[0]
                parsed = _valid_ip(first)
                if parsed:
                    return parsed
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def _ensure_auth_configured(settings: Settings) -> None:
    if not settings.auth_username or not settings.auth_password_hash or not settings.auth_secret_key:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="系统认证尚未配置，请联系管理员。",
        )


def require_auth(request: Request) -> str:
    settings: Settings = request.app.state.settings
    _ensure_auth_configured(settings)

    auth_header = request.headers.get("authorization", "").strip()
    if auth_header:
        parts = auth_header.split(None, 1)
        if (
            len(parts) != 2
            or parts[0].lower() != "bearer"
            or not parts[1].strip()
            or not settings.agent_api_token
            or not hmac.compare_digest(parts[1].strip(), settings.agent_api_token)
        ):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="API Token 无效或未启用。",
            )
        if (
            settings.agent_api_readonly
            and request.method in _MUTATING_METHODS
            and request.url.path not in _AGENT_READONLY_POST_PATHS
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="当前 API Token 处于只读模式（AGENT_API_READONLY=true），禁止写入操作。",
            )
        return settings.auth_username

    if (
        request.method in _MUTATING_METHODS
        and request.headers.get("sec-fetch-site") == "cross-site"
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="禁止跨站提交请求。",
        )

    token = request.cookies.get(SESSION_COOKIE_NAME, "")
    subject = verify_session_token(token, settings.auth_secret_key)
    if subject is None or not hmac.compare_digest(subject, settings.auth_username):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="请先登录。",
        )
    return subject
