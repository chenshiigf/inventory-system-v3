"""Authentication routes: login, logout, current session check."""

from __future__ import annotations

import hmac
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field

from app.auth import (
    SESSION_COOKIE_NAME,
    LoginRateLimiter,
    _ensure_auth_configured,
    create_session_token,
    extract_client_ip,
    require_auth,
    verify_password,
)
from app.config import Settings


router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=1, max_length=200)


class AuthUserRead(BaseModel):
    authenticated: bool
    username: str


@router.post("/login", response_model=AuthUserRead)
def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
) -> AuthUserRead:
    settings: Settings = request.app.state.settings
    _ensure_auth_configured(settings)

    limiter: LoginRateLimiter = request.app.state.login_rate_limiter
    client_ip = extract_client_ip(request, trust_proxy_headers=settings.trust_proxy_headers)
    limiter.check(client_ip)

    username_ok = hmac.compare_digest(payload.username.strip(), settings.auth_username)
    password_ok = verify_password(payload.password, settings.auth_password_hash)
    if not (username_ok and password_ok):
        limiter.record_failure(client_ip)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="用户名或密码错误。",
        )

    limiter.clear(client_ip)
    ttl_seconds = settings.session_ttl_days * 86400
    token = create_session_token(
        settings.auth_username,
        settings.auth_secret_key,
        ttl_seconds=ttl_seconds,
    )
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=ttl_seconds,
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
        path="/",
    )
    return AuthUserRead(authenticated=True, username=settings.auth_username)


@router.post("/logout")
def logout(request: Request, response: Response) -> dict[str, bool]:
    settings: Settings = request.app.state.settings
    response.delete_cookie(
        key=SESSION_COOKIE_NAME,
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
        path="/",
    )
    return {"ok": True}


@router.get("/me", response_model=AuthUserRead)
def me(username: Annotated[str, Depends(require_auth)]) -> AuthUserRead:
    return AuthUserRead(authenticated=True, username=username)
