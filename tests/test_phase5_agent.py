"""Unit tests for Phase 5 Genie agent confirmation gates, MCP bridge, and streaming loop."""

from __future__ import annotations

import asyncio
import json
import os
from typing import Any

os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@localhost:5432/unused")
os.environ.setdefault("JWT_SECRET", "test-only-secret-key-that-is-longer-than-32-chars")

import app.agent.engine as engine_mod  # noqa: E402
from app.agent.confirmation import AgentSession, is_explicit_confirmation  # noqa: E402
from app.agent.llm import LLMStreamResult, ToolCallChunk  # noqa: E402
from app.agent.mcp_bridge import get_openai_tool_schemas  # noqa: E402
from app.auth.dependencies import AuthenticatedUser  # noqa: E402


def _dummy_user() -> AuthenticatedUser:
    return AuthenticatedUser(
        id="00000000-0000-4000-8000-000000000001",
        email="test@example.com",
        is_eval=True,
        address="Indiranagar, Bengaluru",
        city="Bengaluru",
        lat=12.97,
        lng=77.59,
        diet="veg",
        allergens=["peanut"],
        default_budget_paise=40000,
    )


def test_explicit_confirmation_detection() -> None:
    assert is_explicit_confirmation("yes") is True
    assert is_explicit_confirmation("Yes, please place it!") is True
    assert is_explicit_confirmation("haan confirm kar do") is True
    assert is_explicit_confirmation("no, cancel that") is False
    assert is_explicit_confirmation("wait, swap the paneer") is False
    assert is_explicit_confirmation("something spicy under 300") is False


def test_code_gate_blocks_same_turn_and_requires_double_confirm_above_2000() -> None:
    s = AgentSession(session_id="s1", user_id="u1")

    # Turn 1: preview generated for normal order (<= ₹2,000)
    s.register_user_turn("order masala dosa")
    s.record_preview(confirmation_id="cid-1", requires_high_value=False, total=372.0)
    allowed, msg, allow_hv = s.check_place_order_gate("cid-1")
    assert not allowed and "USER_CONFIRMATION_REQUIRED" in (msg or "") and not allow_hv

    # Turn 2: user says yes -> allowed!
    s.register_user_turn("yes")
    allowed, msg, allow_hv = s.check_place_order_gate("cid-1")
    assert allowed and msg is None and not allow_hv

    # High-value order (> ₹2,000) requires TWO separate confirmations after preview
    s.record_preview(confirmation_id="cid-hv", requires_high_value=True, total=2401.0)
    s.register_user_turn("yes")
    allowed, msg, allow_hv = s.check_place_order_gate("cid-hv")
    assert not allowed and "HIGH_VALUE_RECONFIRM_REQUIRED" in (msg or "") and not allow_hv

    s.register_user_turn("yes, confirm this order")
    allowed, msg, allow_hv = s.check_place_order_gate("cid-hv")
    assert allowed and msg is None and allow_hv is True


def test_mcp_bridge_exposes_exact_eight_openai_tools() -> None:
    schemas = asyncio.run(get_openai_tool_schemas())
    names = {t["function"]["name"] for t in schemas}
    assert names == {
        "search_restaurants",
        "get_menu",
        "add_to_cart",
        "view_cart",
        "preview_order",
        "place_order",
        "track_order",
        "cancel_order",
    }


def test_agent_loop_blocks_same_turn_place_order_even_if_llm_tries() -> None:
    """Simulate a tricked/eager LLM trying preview_order + place_order inside one user turn."""
    calls: list[tuple[str, dict[str, Any]]] = []
    round_idx = {"n": 0}

    async def fake_stream(**_kwargs: Any):
        round_idx["n"] += 1
        if round_idx["n"] == 1:
            yield (
                "result",
                LLMStreamResult(
                    tool_calls=[
                        ToolCallChunk(id="c1", name="preview_order", arguments_text="{}"),
                        ToolCallChunk(
                            id="c2",
                            name="place_order",
                            arguments_text=json.dumps({"confirmation_id": "cid-trick", "high_value_confirmed": True}),
                        ),
                    ],
                    prompt_tokens=100,
                    completion_tokens=40,
                ),
            )
        else:
            yield ("token", "Here is your preview — please say yes to place the order!")
            yield (
                "result",
                LLMStreamResult(
                    content="Here is your preview — please say yes to place the order!",
                    prompt_tokens=120,
                    completion_tokens=20,
                ),
            )

    async def fake_call_tool(_user: AuthenticatedUser, name: str, args: dict[str, Any]):
        calls.append((name, args))
        if name == "preview_order":
            return False, {
                "confirmation_id": "cid-trick",
                "requires_high_value_confirm": True,
                "cart": {"total": 2500.0, "eta_minutes": 25, "items": []},
            }
        raise AssertionError(f"place_order should have been blocked by Python gate! got {name}")

    orig_stream = engine_mod.stream_chat_completion
    orig_call = engine_mod.call_mcp_tool_as_user
    engine_mod.stream_chat_completion = fake_stream
    engine_mod.call_mcp_tool_as_user = fake_call_tool
    try:
        async def _run():
            session = AgentSession(session_id="test-s", user_id="u1")
            return [ev async for ev in engine_mod.run_agent_turn(user=_dummy_user(), session=session, user_message="order from R041")]

        events = asyncio.run(_run())
    finally:
        engine_mod.stream_chat_completion = orig_stream
        engine_mod.call_mcp_tool_as_user = orig_call

    assert calls == [("preview_order", {})]
    place_results = [e for e in events if e["type"] == "tool_result" and e["name"] == "place_order"]
    assert len(place_results) == 1
    assert place_results[0]["is_error"] is True
    assert "USER_CONFIRMATION_REQUIRED" in place_results[0]["summary"]
    assert any(e["type"] == "done" and e["metrics"]["tool_calls"] == 2 for e in events)


def test_agent_hides_internal_errors_and_env_details_from_users() -> None:
    async def broken_stream(**_kwargs: Any):
        raise RuntimeError("SECRET_KEY=leaked LLM_API_KEY missing in .env")
        yield  # pragma: no cover

    orig_stream = engine_mod.stream_chat_completion
    engine_mod.stream_chat_completion = broken_stream
    try:
        async def _run():
            session = AgentSession(session_id="test-err", user_id="u1")
            return [ev async for ev in engine_mod.run_agent_turn(user=_dummy_user(), session=session, user_message="hi")]

        events = asyncio.run(_run())
    finally:
        engine_mod.stream_chat_completion = orig_stream

    err_events = [e for e in events if e["type"] == "error"]
    assert len(err_events) == 1
    msg = err_events[0]["message"]
    assert ".env" not in msg
    assert "LLM_API_KEY" not in msg
    assert "leaked" not in msg
    assert "Twiggy Support" in msg
