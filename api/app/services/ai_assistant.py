"""OpenAI-compatible AI assistant orchestrator and signed write-action confirmation."""

from __future__ import annotations

import base64
from datetime import datetime, timezone
import hashlib
import hmac
import json
import logging
import threading
import time
from typing import Any
from uuid import uuid4

import httpx
from sqlalchemy.orm import Session

from app.config import Settings
from app.errors import DomainError
from app.services import ai_tools
from app.services.product_codes import BEIJING


logger = logging.getLogger(__name__)

ACTION_TOKEN_TTL_SECONDS = 600
MAX_TOOL_ROUNDS = 6
_WEEKDAY_ZH = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64decode(encoded: str) -> bytes:
    padding = "=" * (-len(encoded) % 4)
    return base64.urlsafe_b64decode(encoded + padding)


class ConfirmedActionStore:
    """Thread-safe single-use jti guard for confirmed AI actions."""

    # shortcut: single-worker in-memory replay guard; move to SQLite if scaled beyond 1 worker.
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._consumed: dict[str, int] = {}
        self._in_flight: set[str] = set()

    def _prune(self, current_time: int) -> None:
        expired = [jti for jti, exp in self._consumed.items() if exp <= current_time]
        for jti in expired:
            del self._consumed[jti]

    def acquire(self, jti: str, *, now: int | None = None) -> None:
        current_time = int(time.time()) if now is None else now
        with self._lock:
            self._prune(current_time)
            if jti in self._consumed or jti in self._in_flight:
                raise DomainError("该操作已执行或正在执行，请勿重复确认。", status_code=409)
            self._in_flight.add(jti)

    def mark_consumed(self, jti: str, exp: int) -> None:
        with self._lock:
            self._in_flight.discard(jti)
            self._consumed[jti] = exp

    def release(self, jti: str) -> None:
        with self._lock:
            self._in_flight.discard(jti)


def sign_action_token(
    proposal: ai_tools.ActionProposal,
    *,
    secret_key: str,
    now: int | None = None,
) -> tuple[str, str]:
    if not secret_key:
        raise DomainError("系统密钥未配置，无法生成操作确认令牌。", status_code=503)
    issued_at = int(time.time()) if now is None else now
    expires_at = issued_at + ACTION_TOKEN_TTL_SECONDS
    envelope = {
        "scope": "ai_action",
        "jti": uuid4().hex,
        "exp": expires_at,
        "action_type": proposal.action_type,
        "payload": proposal.payload,
        "snapshots": proposal.snapshots,
    }
    raw = json.dumps(envelope, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    body = _b64encode(raw)
    signature = hmac.new(secret_key.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest()
    expires_iso = (
        datetime.fromtimestamp(expires_at, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    )
    return f"{body}.{_b64encode(signature)}", expires_iso


def verify_action_token(
    token: str,
    *,
    secret_key: str,
    now: int | None = None,
) -> dict[str, Any]:
    if not secret_key:
        raise DomainError("系统密钥未配置，无法校验操作确认令牌。", status_code=503)
    if not token or "." not in token:
        raise DomainError("无效的操作确认令牌，请重新生成。", status_code=400)

    body, signature_text = token.split(".", 1)
    expected = hmac.new(secret_key.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest()
    if not hmac.compare_digest(signature_text, _b64encode(expected)):
        raise DomainError("操作确认令牌签名无效，请重新生成。", status_code=400)

    try:
        envelope = json.loads(_b64decode(body).decode("utf-8"))
    except (ValueError, UnicodeDecodeError, TypeError) as exc:
        raise DomainError("操作确认令牌损坏，请重新生成。", status_code=400) from exc

    if (
        not isinstance(envelope, dict)
        or envelope.get("scope") != "ai_action"
        or not isinstance(envelope.get("jti"), str)
        or not envelope["jti"]
        or type(envelope.get("exp")) is not int
        or not isinstance(envelope.get("action_type"), str)
        or not isinstance(envelope.get("payload"), dict)
        or not isinstance(envelope.get("snapshots"), list)
    ):
        raise DomainError("操作确认令牌格式无效，请重新生成。", status_code=400)

    current_time = int(time.time()) if now is None else now
    if envelope["exp"] <= current_time:
        raise DomainError("该确认卡片已过期，请重新让助手生成。", status_code=400)
    return envelope


def confirm_action_token(
    db: Session,
    *,
    action_token: str,
    settings: Settings,
    store: ConfirmedActionStore,
    now: int | None = None,
) -> dict[str, Any]:
    envelope = verify_action_token(action_token, secret_key=settings.auth_secret_key, now=now)
    jti = envelope["jti"]
    exp = envelope["exp"]
    action_type = envelope["action_type"]

    store.acquire(jti, now=now)
    try:
        summary, result = ai_tools.commit_action(
            db,
            action_type=action_type,
            payload=envelope["payload"],
            snapshots=envelope["snapshots"],
            settings=settings,
        )
    except Exception:
        store.release(jti)
        raise

    store.mark_consumed(jti, exp)
    return {
        "status": "executed",
        "action_type": action_type,
        "summary": summary,
        "result": result,
    }


def _build_system_prompt() -> str:
    now_beijing = datetime.now(BEIJING)
    weekday = _WEEKDAY_ZH[now_beijing.weekday()]
    return (
        "你是「库存系统 v3」的 AI 助手，用简洁准确的中文帮助用户查询库存、流水和准备出入库/商品操作。\n"
        f"当前北京时间：{now_beijing.strftime('%Y-%m-%d %H:%M')}（{weekday}）。\n"
        "核心业务规则：\n"
        "1. 商品统一通过系统编号 product_code（如 250001、261201）唯一标识，多包装规格通过 packing_qty（每箱装箱数）区分；严禁猜测或编造任何编号、仓库或分类名称。\n"
        "2. 商品必须归属「二级分类」（不能直接挂在一级分类下）和某个「仓库」，库存支持「整箱规格（stock_unit_type='carton'，按箱记账）」和「散件规格（stock_unit_type='loose'，按 pcs/set 个数记账）」，同一商品可同时持有整箱与散件；按个数/散件入出库或盘点时须传 stock_unit_type='loose'（不要填 packing_qty）。每个整箱规格可单独记录外箱长宽高（carton_length_cm / carton_width_cm / carton_height_cm，单位 cm，需三者同填或同空，散件无外箱尺寸）。\n"
        "3. 严禁编造或猜测任何字段：仓库名、分类名必须直接取工具返回的 warehouse_name 和 category_name；若信息缺失或不确定，必须先调用只读工具查询后再回答或操作。\n"
        "4. 所有写操作（propose_* 工具）都只会生成待确认卡片，不会直接改动数据库。只要目标商品、包装规格（单包装可省略）和数量已经明确，必须在同一轮直接调用对应的 propose_* 工具生成卡片，严禁只口头回复「我将为您生成卡片」却不调用工具；若货号匹配多个商品、多包装未指明或参数不明确，必须先向用户确认。\n"
        "5. 回复使用简洁自然的纯文本（可用「- 」或数字换行分段），不要使用 Markdown 标记（如 **、``、#）。\n"
        "6. 成功生成待确认卡片后，回复内容必须严格依据工具返回的 summary_lines 和 warnings 总结，严禁沿用旧对话记忆编造或改写商品编号与箱数，并提示用户核对下方卡片后点击「确认执行」。"
    )


def _call_chat_completions(
    client: httpx.Client,
    settings: Settings,
    messages: list[dict[str, Any]],
) -> dict[str, Any]:
    url = f"{settings.ai_base_url}/chat/completions"
    headers = {
        "Authorization": f"Bearer {settings.ai_api_key}",
        "Content-Type": "application/json",
    }
    body = {
        "model": settings.ai_model,
        "messages": messages,
        "tools": ai_tools.TOOL_DEFINITIONS,
        "tool_choice": "auto",
    }
    try:
        response = client.post(url, headers=headers, json=body)
    except httpx.TimeoutException as exc:
        raise DomainError("AI 服务响应超时，请稍后重试。", status_code=504) from exc
    except httpx.HTTPError as exc:
        logger.warning("AI upstream HTTP transport error: %s", type(exc).__name__)
        raise DomainError("AI 服务请求失败，请检查模型地址配置或稍后重试。", status_code=502) from exc

    if response.status_code >= 400:
        logger.warning("AI upstream returned HTTP %s", response.status_code)
        raise DomainError(
            f"AI 服务返回异常（HTTP {response.status_code}），请检查模型配置或稍后重试。",
            status_code=502,
        )

    try:
        data = response.json()
        choices = data["choices"]
        message = choices[0]["message"]
        if not isinstance(message, dict):
            raise TypeError("message must be dict")
        return message
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise DomainError("AI 服务返回格式异常，请稍后重试。", status_code=502) from exc


def run_chat(
    db: Session,
    *,
    messages: list[dict[str, str]],
    settings: Settings,
    http_transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    if not settings.ai_enabled:
        raise DomainError("AI 助手尚未配置，请先在服务器环境变量中设置 AI_API_KEY。", status_code=503)

    conversation: list[dict[str, Any]] = [
        {"role": "system", "content": _build_system_prompt()},
        *messages,
    ]
    tool_traces: list[dict[str, str]] = []
    seen_traces: set[str] = set()
    pending_actions: list[dict[str, Any]] = []
    queried_product_cards: dict[str, dict[str, Any]] = {}

    with httpx.Client(timeout=settings.ai_timeout_seconds, transport=http_transport) as client:
        for _ in range(MAX_TOOL_ROUNDS):
            assistant_message = _call_chat_completions(client, settings, conversation)
            conversation.append(assistant_message)

            raw_tool_calls = assistant_message.get("tool_calls") or []
            if not raw_tool_calls:
                content = assistant_message.get("content")
                reply = content.strip() if isinstance(content, str) and content.strip() else "已完成处理。"
                return {
                    "reply": reply,
                    "tool_calls": tool_traces,
                    "pending_actions": pending_actions,
                    "referenced_products": _select_referenced_products(
                        reply,
                        queried_product_cards,
                        pending_actions,
                    ),
                }

            for call in raw_tool_calls:
                call_id = str(call.get("id") or uuid4().hex)
                function_obj = call.get("function") or {}
                tool_name = str(function_obj.get("name") or "")
                raw_args = function_obj.get("arguments") or "{}"

                try:
                    parsed_args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                    if not isinstance(parsed_args, dict):
                        raise ValueError("arguments must be a JSON object")
                except (ValueError, TypeError):
                    tool_output: dict[str, Any] = {"error": "工具参数不是有效的 JSON 对象，请检查参数后重试。"}
                else:
                    tool_output = _dispatch_tool(
                        db,
                        tool_name=tool_name,
                        args=parsed_args,
                        settings=settings,
                        tool_traces=tool_traces,
                        seen_traces=seen_traces,
                        pending_actions=pending_actions,
                        queried_product_cards=queried_product_cards,
                    )

                conversation.append(
                    {
                        "role": "tool",
                        "tool_call_id": call_id,
                        "content": json.dumps(tool_output, ensure_ascii=False),
                    }
                )

    fallback_reply = "本次查询或操作步骤较多，已先为你整理当前进度；请补充更具体的条件后继续。"
    return {
        "reply": fallback_reply,
        "tool_calls": tool_traces,
        "pending_actions": pending_actions,
        "referenced_products": _select_referenced_products(
            fallback_reply,
            queried_product_cards,
            pending_actions,
        ),
    }


def _select_referenced_products(
    reply: str,
    queried_cards: dict[str, dict[str, Any]],
    pending_actions: list[dict[str, Any]],
    *,
    limit: int = 8,
) -> list[dict[str, Any]]:
    if not queried_cards:
        return []
    action_codes = {
        preview["product_code"]
        for action in pending_actions
        for preview in action.get("product_previews", [])
        if preview.get("product_code")
    }
    candidates = [
        card
        for key, card in queried_cards.items()
        if (card.get("product_code") or key) not in action_codes
    ]
    if not candidates:
        return []

    matched = [
        card
        for card in candidates
        if card.get("product_code") and card["product_code"] in reply
    ]
    if matched:
        return matched[:limit]
    if not pending_actions and len(candidates) <= 4:
        return candidates[:limit]
    return []


def _dispatch_tool(
    db: Session,
    *,
    tool_name: str,
    args: dict[str, Any],
    settings: Settings,
    tool_traces: list[dict[str, str]],
    seen_traces: set[str],
    pending_actions: list[dict[str, Any]],
    queried_product_cards: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    if tool_name in ai_tools.READ_TOOL_NAMES:
        if tool_name not in seen_traces:
            seen_traces.add(tool_name)
            tool_traces.append(
                {
                    "name": tool_name,
                    "label": ai_tools.TOOL_LABELS.get(tool_name, tool_name),
                }
            )
        try:
            return ai_tools.execute_read_tool(
                db,
                tool_name,
                args,
                product_cards=queried_product_cards,
            )
        except DomainError as exc:
            return {"error": str(exc.detail)}

    if tool_name in ai_tools.WRITE_TOOL_TO_ACTION:
        try:
            proposal = ai_tools.build_action_proposal(db, tool_name, args)
            action_token, expires_at = sign_action_token(
                proposal,
                secret_key=settings.auth_secret_key,
            )
        except DomainError as exc:
            return {"error": str(exc.detail)}

        pending_actions.append(
            {
                "action_token": action_token,
                "action_type": proposal.action_type,
                "title": proposal.title,
                "tone": proposal.tone,
                "summary_lines": proposal.summary_lines,
                "warnings": proposal.warnings,
                "expires_at": expires_at,
                "image_path": proposal.image_path,
                "product_previews": proposal.product_previews,
            }
        )
        return {
            "status": "pending_confirmation",
            "message": "已生成待确认操作卡片（尚未写入数据库），请向用户简述并提醒点击「确认执行」。",
            "summary_lines": proposal.summary_lines,
            "warnings": proposal.warnings,
        }

    return {"error": f"不支持的工具名称：{tool_name}"}
