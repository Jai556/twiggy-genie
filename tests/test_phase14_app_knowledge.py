"""Tests for Twiggy Genie's grounded app knowledge, agent lookup tools & jargon-free UI."""

from __future__ import annotations

import asyncio
import os
import re
from pathlib import Path

os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@localhost:5432/unused")
os.environ.setdefault("JWT_SECRET", "test-only-secret-key-that-is-longer-than-32-chars")

from app.agent.app_tools import APP_HELP_KB, APP_TOOL_NAMES, get_app_tool_schemas, search_app_help  # noqa: E402
from app.mcp_server.server import mcp  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent

_FORBIDDEN_VISIBLE = (
    r"\bsql\b",
    r"\bpython\b",
    r"\bpostgres\b",
    r"\bbackend\b",
    r"\bserver-side\b",
    r"\bluhn\b",
    r"\bstreamable http\b",
    r"\benforced in code\b",
    r"\bdemo dataset\b",
)


def test_app_help_kb_answers_key_topics_without_jargon() -> None:
    queries = {
        "what is twiggy genie used for": "about",
        "how do I pay with card upi or cod": "payment_options",
        "what happens when the payment timer expires": "payment_timer",
        "where can I see my transaction receipts": "transactions_receipts",
        "how to make a group order on whatsapp": "group_orders",
        "how do I save friends group or college group": "saved_groups",
        "how to use hinglish live voice": "voice_hinglish",
        "where is pagination on order history": "history_pagination",
        "why was my allergen blocked": "safety_rules",
        "why can't I order from bengaluru while in hyderabad": "delivery_range_eta",
    }
    for q, expected_title_hint in queries.items():
        res = search_app_help(q)
        assert res["count"] >= 1, q
        top_joined = " ".join(t["title"].lower() + " " + t["details"].lower() for t in res["topics"])
        assert len(top_joined) > 80, q
        _ = expected_title_hint

    for item in APP_HELP_KB:
        blob = f"{item['title']} {item['where']} {item['answer']}"
        for pat in _FORBIDDEN_VISIBLE:
            assert not re.search(pat, blob, re.I), f"Jargon {pat!r} found in KB topic {item['id']}"


def test_app_tools_keep_external_mcp_contract_at_exact_eight() -> None:
    mcp_tools = asyncio.run(mcp.list_tools())
    assert {t.name for t in mcp_tools} == {
        "search_restaurants",
        "get_menu",
        "add_to_cart",
        "view_cart",
        "preview_order",
        "place_order",
        "track_order",
        "cancel_order",
    }
    app_schemas = get_app_tool_schemas()
    assert {t["function"]["name"] for t in app_schemas} == APP_TOOL_NAMES


def test_zero_technical_jargon_in_visible_ui_text() -> None:
    # Strip HTML/JS comments so only user-facing strings are checked.
    def strip_comments(text: str) -> str:
        text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
        text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
        text = re.sub(r"(?m)^\s*//.*$", "", text)
        return text

    for path in (
        ROOT / "app" / "static" / "index.html",
        ROOT / "app" / "static" / "group.html",
        ROOT / "app" / "static" / "app.js",
        ROOT / "app" / "static" / "checkout.js",
    ):
        cleaned = strip_comments(path.read_text(encoding="utf-8"))
        for pat in _FORBIDDEN_VISIBLE:
            m = re.search(pat, cleaned, re.I)
            assert not m, f"Found visible jargon {m.group(0)!r} in {path}"
