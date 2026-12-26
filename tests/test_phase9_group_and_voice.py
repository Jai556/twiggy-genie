"""Phase 9 unit tests: Group Orders, shareable page, Live Voice UI, G3 chat push, and contract preservation."""

from __future__ import annotations

import os
import re
from pathlib import Path

os.environ.setdefault("DATABASE_URL", "postgresql://user:pass@localhost:5432/postgres")
os.environ.setdefault("JWT_SECRET", "test-secret-key-with-at-least-32-characters-long")

from fastapi.testclient import TestClient

from app.main import app
from app.mcp_server.server import mcp
from app.services.group_orders import _generate_share_code

ROOT = Path(__file__).resolve().parent.parent
EXPECTED_MCP_TOOLS = {
    "search_restaurants",
    "get_menu",
    "add_to_cart",
    "view_cart",
    "preview_order",
    "place_order",
    "track_order",
    "cancel_order",
}


def test_generate_share_code_format() -> None:
    codes = {_generate_share_code() for _ in range(25)}
    assert len(codes) == 25
    for code in codes:
        assert re.fullmatch(r"GRP-[0-9A-F]{6}", code), f"Unexpected code: {code}"


def test_group_share_page_served() -> None:
    client = TestClient(app)
    resp = client.get("/group/GRP-TEST01")
    assert resp.status_code == 200
    assert "Twiggy Genie — Group Order" in resp.text
    assert "/api/group-orders/" in resp.text


def test_group_and_reorder_protected_routes_require_auth() -> None:
    client = TestClient(app)
    assert client.get("/api/group-orders").status_code == 401
    assert (
        client.post(
            "/api/group-orders",
            json={"restaurant_id": "R001", "title": "Team Lunch"},
        ).status_code
        == 401
    )
    assert client.post("/api/group-orders/GRP-TEST01/place").status_code == 401
    assert client.get("/api/suggestions/reorder").status_code == 401


def test_phase9_ui_features_present() -> None:
    html = (ROOT / "app" / "static" / "index.html").read_text(encoding="utf-8")
    js = (ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")

    # Modals, Live Voice, mic, reorder banner, Group Order controls
    for marker in ("btn-live-voice", "btn-tts-toggle", "btn-mic", "reorder-banner", "group-modal", "modal-scroll-shell"):
        assert marker in html, f"Missing {marker} in index.html"

    # Non-scroll-trapping maps, G3 chat push, continuous voice loop, natural TTS cleaner, reorder & group wiring
    for marker in (
        "scrollWheelZoom: false",
        "pushOrderStatusToChat",
        "loadReorderBanner",
        "loadGroupModal",
        "wa.me/?text=",
        "cleanTextForSpeech",
        "scoreVoice",
    ):
        assert marker in js, f"Missing {marker} in app.js"


def test_required_mcp_contract_preserved() -> None:
    tool_names = set(mcp._tool_manager._tools.keys())  # noqa: SLF001
    assert tool_names == EXPECTED_MCP_TOOLS
    paths = {getattr(r, "path", "") for r in app.router.routes}
    assert "/api/eval/token" in paths
    assert "/mcp" in paths
    assert "/mcp/" in paths
