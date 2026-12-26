"""Streaming tool-calling loop for Twiggy Genie (M4 + G1).

Yields typed event dicts formatted as SSE by `app/routes/agent.py`:
- session:     {type, session_id}
- token:       {type, text}
- tool_call:   {type, name, args}
- tool_result: {type, name, is_error, summary, data}
- cart:        {type, cart}
- order:       {type, order}
- done:        {type, reply, metrics}
- error:       {type, message}
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import AsyncIterator
from typing import Any

from app.agent.app_tools import APP_TOOL_NAMES, call_app_tool_as_user, get_app_tool_schemas
from app.agent.confirmation import AgentSession
from app.agent.llm import (
    USER_SAFE_UNAVAILABLE_MSG,
    AssistantUnavailableError,
    LLMStreamResult,
    estimate_cost_usd,
    stream_chat_completion,
)
from app.agent.mcp_bridge import call_mcp_tool_as_user, get_openai_tool_schemas
from app.agent.prompts import build_system_prompt
from app.auth.dependencies import AuthenticatedUser

logger = logging.getLogger(__name__)
MAX_TOOL_ROUNDS = 10


def _summarize_tool_result(name: str, is_error: bool, data: dict[str, Any] | str) -> str:
    if is_error:
        return str(data)[:220]
    if not isinstance(data, dict):
        return str(data)[:160]
    if name == "search_restaurants":
        return f"Found {data.get('count', 0)} restaurant(s) in {data.get('city', '')}"
    if name == "get_menu":
        rest = data.get("restaurant") or {}
        flag = " (prompt injection stripped)" if rest.get("untrusted_content_stripped") else ""
        return f"{rest.get('name', '')}: {data.get('count', 0)} dishes{flag}"
    if name in ("add_to_cart", "view_cart"):
        return f"Cart: {data.get('item_count', 0)} item(s), total ₹{data.get('total', 0)}"
    if name == "preview_order":
        hv = " [>₹2,000 re-confirm required]" if data.get("requires_high_value_confirm") else ""
        return f"Preview ready (₹{data.get('cart', {}).get('total', 0)}, ETA {data.get('cart', {}).get('eta_minutes', 0)} min){hv}"
    if name in ("place_order", "track_order", "cancel_order"):
        return f"Order {data.get('status', '')} — ₹{data.get('total', 0)}"
    if name == "search_app_help":
        return f"Checked Twiggy Genie guide ({data.get('count', 0)} topic(s))"
    if name == "get_my_orders":
        return f"Checked your order history ({data.get('total_count', data.get('count', 0))} order(s))"
    if name == "get_my_transactions":
        return f"Checked your transactions ({data.get('total_count', 0)} receipt(s))"
    if name == "get_my_account_info":
        return f"Checked your account ({str(data.get('section', 'overview')).replace('_', ' ')})"
    return "Done"


async def run_agent_turn(
    *,
    user: AuthenticatedUser,
    session: AgentSession,
    user_message: str,
    memory_context: str = "",
) -> AsyncIterator[dict[str, Any]]:
    start_ts = time.perf_counter()
    yield {"type": "session", "session_id": session.session_id}

    session.register_user_turn(user_message)
    session.messages.append({"role": "user", "content": user_message})
    session.trim_history()

    tools = (await get_openai_tool_schemas()) + get_app_tool_schemas()
    total_tool_calls = 0
    tool_events: list[dict[str, Any]] = []
    prompt_tokens = 0
    completion_tokens = 0
    full_reply = ""

    try:
        for _round in range(MAX_TOOL_ROUNDS):
            llm_messages = [
                {"role": "system", "content": build_system_prompt(user, memory_context)}
            ] + session.messages
            llm_result: LLMStreamResult | None = None

            async for kind, payload in stream_chat_completion(messages=llm_messages, tools=tools):
                if kind == "token":
                    yield {"type": "token", "text": payload}
                elif kind == "result":
                    llm_result = payload

            if llm_result is None:
                break

            prompt_tokens += llm_result.prompt_tokens
            completion_tokens += llm_result.completion_tokens

            if not llm_result.tool_calls:
                full_reply = llm_result.content
                session.messages.append({"role": "assistant", "content": full_reply})
                break

            # Save assistant tool-call message to history before appending tool responses.
            session.messages.append(
                {
                    "role": "assistant",
                    "content": llm_result.content or None,
                    "tool_calls": [
                        {
                            "id": tc.id,
                            "type": "function",
                            "function": {
                                "name": tc.name,
                                "arguments": tc.arguments_text or "{}",
                            },
                        }
                        for tc in llm_result.tool_calls
                    ],
                }
            )
            if llm_result.content:
                full_reply += llm_result.content

            for tc in llm_result.tool_calls:
                total_tool_calls += 1
                try:
                    args = tc.parsed_args()
                except json.JSONDecodeError:
                    is_err, result_data = True, "[VALIDATION_ERROR] Invalid JSON arguments for tool call."
                    args = {}
                else:
                    yield {"type": "tool_call", "name": tc.name, "args": args}

                    # Code-side confirmation gate on top of Postgres ticket validation:
                    # prevents the LLM from calling preview_order + place_order in one turn
                    # or bypassing the ₹2,000 second confirmation.
                    if tc.name == "place_order":
                        allowed, block_msg, allow_hv = session.check_place_order_gate(
                            str(args.get("confirmation_id", ""))
                        )
                        if not allowed:
                            is_err, result_data = True, block_msg or "[CONFIRMATION_REQUIRED]"
                        else:
                            safe_args = {
                                "confirmation_id": str(args.get("confirmation_id", "")),
                                # Always driven by server-side confirmation count, never LLM claim.
                                "high_value_confirmed": allow_hv,
                            }
                            is_err, result_data = await call_mcp_tool_as_user(user, tc.name, safe_args)
                    elif tc.name in APP_TOOL_NAMES:
                        is_err, result_data = await call_app_tool_as_user(user, tc.name, args)
                    else:
                        is_err, result_data = await call_mcp_tool_as_user(user, tc.name, args)

                summary = _summarize_tool_result(tc.name, is_err, result_data)
                tool_events.append({"name": tc.name, "is_error": is_err, "summary": summary})
                yield {
                    "type": "tool_result",
                    "name": tc.name,
                    "is_error": is_err,
                    "summary": summary,
                    "data": result_data,
                }

                # Update session confirmation state & push live UI events.
                if not is_err and isinstance(result_data, dict):
                    if tc.name == "add_to_cart":
                        session.clear_preview()
                        yield {"type": "cart", "cart": result_data}
                    elif tc.name == "view_cart":
                        yield {"type": "cart", "cart": result_data}
                    elif tc.name == "preview_order":
                        session.record_preview(
                            confirmation_id=result_data["confirmation_id"],
                            requires_high_value=bool(result_data.get("requires_high_value_confirm")),
                            total=float(result_data.get("cart", {}).get("total", 0)),
                        )
                        if result_data.get("cart"):
                            yield {"type": "cart", "cart": result_data["cart"]}
                    elif tc.name == "place_order":
                        session.clear_preview()
                        yield {"type": "order", "order": result_data}
                        # Refresh cart UI (now empty)
                        _c_err, cart_after = await call_mcp_tool_as_user(user, "view_cart", {})
                        if not _c_err and isinstance(cart_after, dict):
                            yield {"type": "cart", "cart": cart_after}
                    elif tc.name in ("track_order", "cancel_order"):
                        yield {"type": "order", "order": result_data}

                serialized = (
                    json.dumps(result_data, ensure_ascii=False)
                    if isinstance(result_data, dict)
                    else str(result_data)
                )
                session.messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "name": tc.name,
                        "content": serialized,
                    }
                )
        else:
            fallback = "I hit the step limit for this turn. Could you clarify what you'd like next?"
            full_reply = fallback
            yield {"type": "token", "text": fallback}
            session.messages.append({"role": "assistant", "content": fallback})

    except AssistantUnavailableError as exc:
        yield {"type": "error", "message": exc.public_message}
        return
    except Exception:
        # Keep internal stack traces and config details strictly in server logs.
        logger.exception("Unexpected error during Genie chat turn")
        yield {"type": "error", "message": USER_SAFE_UNAVAILABLE_MSG}
        return

    latency_ms = int((time.perf_counter() - start_ts) * 1000)
    yield {
        "type": "done",
        "reply": full_reply,
        "metrics": {
            "tool_calls": total_tool_calls,
            "tools": tool_events,
            "latency_ms": latency_ms,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "estimated_cost_usd": estimate_cost_usd(prompt_tokens, completion_tokens),
        },
    }
