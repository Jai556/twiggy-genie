"""Streaming SSE routes for Genie chat (M4 + G1) and live order tracking (G3)."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.agent.confirmation import session_store
from app.agent.engine import run_agent_turn
from app.auth.dependencies import AuthenticatedUser, get_current_user
from app.db import get_conn
from app.services import commerce, memory
from app.services.errors import ServiceError

router = APIRouter(prefix="/api", tags=["agent"])
logger = logging.getLogger(__name__)

_TERMINAL_ORDER_STATUSES = {"DELIVERED", "CANCELLED"}


class ChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=2000)
    session_id: str | None = None


def _sse_frame(event: dict[str, Any]) -> str:
    return f"data: {json.dumps(event, ensure_ascii=False)}\n\n"


def _prepare_chat_turn_sync(
    user_id: str, session_id: str | None, user_message: str
) -> tuple[str, dict[str, Any] | None, list[dict[str, Any]], str]:
    """Ensure DB session exists, load history/confirmation state, save extracted memories & prompt context."""
    with get_conn() as conn:
        sid = memory.ensure_chat_session(conn, user_id, session_id, user_message)
        detail = memory.get_chat_session_detail(conn, user_id, sid)
        saved_memories: list[dict[str, Any]] = []
        for cat, text in memory.extract_memories_from_text(user_message):
            item = memory.add_memory(conn, user_id, text, category=cat, source="chat")
            if item:
                saved_memories.append(item)
        mem_ctx = memory.build_memory_context(conn, user_id)
    return sid, detail, saved_memories, mem_ctx


def _persist_chat_turn_sync(
    *,
    user_id: str,
    session_id: str,
    user_message: str,
    assistant_reply: str,
    tool_trace: list[dict[str, Any]],
    metrics: dict[str, Any] | None,
    turn_index: int,
    pending_confirmation_id: str | None,
    pending_preview_turn: int | None,
    pending_requires_high_value: bool,
    pending_total: float | None,
    confirmation_acks: int,
) -> None:
    with get_conn() as conn:
        memory.append_chat_message(
            conn,
            session_id=session_id,
            user_id=user_id,
            role="user",
            content=user_message,
        )
        if assistant_reply or tool_trace:
            memory.append_chat_message(
                conn,
                session_id=session_id,
                user_id=user_id,
                role="assistant",
                content=assistant_reply,
                tool_trace=tool_trace,
                metrics=metrics,
            )
        memory.save_session_confirmation_state(
            conn,
            session_id=session_id,
            user_id=user_id,
            turn_index=turn_index,
            pending_confirmation_id=pending_confirmation_id,
            pending_preview_turn=pending_preview_turn,
            pending_requires_high_value=pending_requires_high_value,
            pending_total=pending_total,
            confirmation_acks=confirmation_acks,
            title=user_message,
        )


@router.post("/chat")
async def chat_stream(
    body: ChatRequest,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> StreamingResponse:
    """Stream Genie's reply, visible tool trace, memory saves & live cart updates via SSE."""
    user_text = body.message.strip()
    sid, detail, saved_memories, mem_ctx = await asyncio.to_thread(
        _prepare_chat_turn_sync, current_user.id, body.session_id, user_text
    )
    session = session_store.get_or_create(current_user.id, sid)

    # Hydrate in-memory context from Postgres after a refresh or server restart!
    if detail and not session.messages and detail.get("messages"):
        session.messages = [
            {"role": m["role"], "content": m["content"]}
            for m in detail["messages"][-24:]
            if m.get("content")
        ]
        session.turn_index = detail["turn_index"]
        session.pending_confirmation_id = detail["pending_confirmation_id"]
        session.pending_preview_turn = detail["pending_preview_turn"]
        session.pending_requires_high_value = detail["pending_requires_high_value"]
        session.pending_total = detail["pending_total"]
        session.confirmation_acks = detail["confirmation_acks"]

    async def event_gen() -> AsyncIterator[str]:
        if saved_memories:
            yield _sse_frame({"type": "memory_saved", "items": saved_memories})
        reply_buf: list[str] = []
        done_reply = ""
        tool_trace: list[dict[str, Any]] = []
        pending_args: dict[str, Any] = {}
        final_metrics: dict[str, Any] | None = None

        async for event in run_agent_turn(
            user=current_user,
            session=session,
            user_message=user_text,
            memory_context=mem_ctx,
        ):
            etype = event.get("type")
            if etype == "token":
                reply_buf.append(event.get("text", ""))
            elif etype == "tool_call":
                pending_args = event.get("args") or {}
            elif etype == "tool_result":
                tool_trace.append(
                    {
                        "name": event.get("name"),
                        "is_error": event.get("is_error"),
                        "summary": event.get("summary"),
                        "args": pending_args,
                    }
                )
            elif etype == "done":
                done_reply = event.get("reply") or ""
                final_metrics = event.get("metrics")
            yield _sse_frame(event)

        final_text = ("".join(reply_buf) or done_reply).strip()
        try:
            await asyncio.to_thread(
                _persist_chat_turn_sync,
                user_id=current_user.id,
                session_id=session.session_id,
                user_message=user_text,
                assistant_reply=final_text,
                tool_trace=tool_trace,
                metrics=final_metrics,
                turn_index=session.turn_index,
                pending_confirmation_id=session.pending_confirmation_id,
                pending_preview_turn=session.pending_preview_turn,
                pending_requires_high_value=session.pending_requires_high_value,
                pending_total=session.pending_total,
                confirmation_acks=session.confirmation_acks,
            )
        except Exception:
            logger.exception("Failed to persist chat turn for session=%s user=%s", session.session_id, current_user.id)

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.delete("/chat/{session_id}")
def reset_chat(
    session_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, str]:
    session_store.reset(current_user.id, session_id)
    return {"status": "reset", "session_id": session_id}


def _fetch_order_sync(user: AuthenticatedUser, order_id: str) -> dict[str, Any]:
    with get_conn() as conn:
        return commerce.get_order(conn, user, order_id)


@router.get("/orders/{order_id}/stream")
async def stream_order_status(
    order_id: str,
    request: Request,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> StreamingResponse:
    """Push live order status updates via SSE until DELIVERED or CANCELLED (G3)."""
    # Fail fast with 404/400 if order doesn't exist or belongs to another user.
    initial_order = await asyncio.to_thread(_fetch_order_sync, current_user, order_id)

    async def status_gen() -> AsyncIterator[str]:
        last_status = initial_order["status"]
        last_rider_pos = (
            (initial_order["delivery_partner"]["lat"], initial_order["delivery_partner"]["lng"])
            if initial_order.get("delivery_partner")
            else None
        )
        yield _sse_frame({"type": "order", "order": initial_order})
        if last_status in _TERMINAL_ORDER_STATUSES:
            return

        # Poll Postgres every 2.5s and emit whenever status OR live rider GPS moves (max ~12 min).
        for _ in range(300):
            if await request.is_disconnected():
                return
            await asyncio.sleep(2.5)
            try:
                order = await asyncio.to_thread(_fetch_order_sync, current_user, order_id)
            except ServiceError as exc:
                yield _sse_frame({"type": "error", "message": exc.message})
                return
            rider_pos = (
                (order["delivery_partner"]["lat"], order["delivery_partner"]["lng"])
                if order.get("delivery_partner")
                else None
            )
            if order["status"] != last_status or rider_pos != last_rider_pos:
                last_status = order["status"]
                last_rider_pos = rider_pos
                yield _sse_frame({"type": "order", "order": order})
            if last_status in _TERMINAL_ORDER_STATUSES:
                return

    return StreamingResponse(
        status_gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
