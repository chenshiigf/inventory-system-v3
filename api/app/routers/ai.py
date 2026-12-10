"""AI assistant HTTP routes."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy.orm import Session

from app.auth import require_auth
from app.config import Settings
from app.database import get_db
from app.services import ai_assistant


router = APIRouter(
    prefix="/api/ai",
    tags=["ai"],
    dependencies=[Depends(require_auth)],
)


class AiStatusRead(BaseModel):
    enabled: bool
    model: str | None = None


class AiChatMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=4000)

    @field_validator("content")
    @classmethod
    def strip_content(cls, value: str) -> str:
        trimmed = value.strip()
        if not trimmed:
            raise ValueError("消息内容不能为空。")
        return trimmed


class AiChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    messages: list[AiChatMessage] = Field(min_length=1, max_length=30)

    @model_validator(mode="after")
    def last_message_must_be_user(self) -> "AiChatRequest":
        if self.messages[-1].role != "user":
            raise ValueError("最后一条消息必须来自用户。")
        return self


class AiToolTraceRead(BaseModel):
    name: str
    label: str


class AiActionProductPreviewRead(BaseModel):
    product_code: str
    image_path: str | None = None


class AiPendingActionRead(BaseModel):
    action_token: str
    action_type: str
    title: str
    tone: Literal["primary", "warning"]
    summary_lines: list[str]
    warnings: list[str]
    expires_at: str
    image_path: str | None = None
    product_previews: list[AiActionProductPreviewRead] = Field(default_factory=list)


class AiProductCardPackagingRead(BaseModel):
    stock_unit_type: Literal["carton", "loose"] = "carton"
    packing_qty: int | None
    carton_count: int
    carton_length_cm: str | None = None
    carton_width_cm: str | None = None
    carton_height_cm: str | None = None


class AiProductCardRead(BaseModel):
    id: int
    product_code: str | None
    original_product_code: str | None
    is_active: bool
    image_path: str | None
    warehouse_name: str | None
    category_name: str | None
    size: str
    unit: str | None
    price: str | None
    total_carton_count: int
    loose_qty: int = 0
    packagings: list[AiProductCardPackagingRead]


class AiChatResponse(BaseModel):
    reply: str
    tool_calls: list[AiToolTraceRead]
    pending_actions: list[AiPendingActionRead]
    referenced_products: list[AiProductCardRead] = Field(default_factory=list)


class AiActionConfirmRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action_token: str = Field(min_length=1, max_length=16384)

    @field_validator("action_token")
    @classmethod
    def strip_token(cls, value: str) -> str:
        trimmed = value.strip()
        if not trimmed:
            raise ValueError("action_token 不能为空。")
        return trimmed


class AiActionConfirmResponse(BaseModel):
    status: Literal["executed"]
    action_type: str
    summary: str
    result: dict[str, Any]


@router.get("/status", response_model=AiStatusRead)
def get_ai_status(request: Request) -> AiStatusRead:
    settings: Settings = request.app.state.settings
    return AiStatusRead(
        enabled=settings.ai_enabled,
        model=settings.ai_model if settings.ai_enabled else None,
    )


@router.post("/chat", response_model=AiChatResponse)
def chat_with_assistant(
    payload: AiChatRequest,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
) -> AiChatResponse:
    settings: Settings = request.app.state.settings
    transport = getattr(request.app.state, "ai_http_transport", None)
    result = ai_assistant.run_chat(
        db,
        messages=[msg.model_dump() for msg in payload.messages],
        settings=settings,
        http_transport=transport,
    )
    return AiChatResponse(**result)


@router.post("/actions/confirm", response_model=AiActionConfirmResponse)
def confirm_ai_action(
    payload: AiActionConfirmRequest,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
) -> AiActionConfirmResponse:
    settings: Settings = request.app.state.settings
    store: ai_assistant.ConfirmedActionStore = request.app.state.ai_confirmed_actions
    result = ai_assistant.confirm_action_token(
        db,
        action_token=payload.action_token,
        settings=settings,
        store=store,
    )
    return AiActionConfirmResponse(**result)
