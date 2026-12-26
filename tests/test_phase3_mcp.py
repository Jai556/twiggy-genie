"""Unit tests verifying the MCP server contract: exact 8 tools, typed schemas, and 401 gate."""

from __future__ import annotations

import asyncio
import os

from fastapi.testclient import TestClient

os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@localhost:5432/unused")
os.environ.setdefault("JWT_SECRET", "test-only-secret-key-that-is-longer-than-32-chars")

import app.main as main_mod  # noqa: E402
from app.mcp_server.server import mcp  # noqa: E402

EXPECTED_TOOLS = {
    "search_restaurants",
    "get_menu",
    "add_to_cart",
    "view_cart",
    "preview_order",
    "place_order",
    "track_order",
    "cancel_order",
}


def test_mcp_exposes_exact_eight_tools_with_schemas() -> None:
    tools = asyncio.run(mcp.list_tools())
    names = {t.name for t in tools}
    assert names == EXPECTED_TOOLS
    for tool in tools:
        assert tool.description, f"Missing description for {tool.name}"
        assert tool.inputSchema and tool.inputSchema.get("type") == "object"
        assert tool.outputSchema is not None, f"Missing outputSchema for {tool.name}"


def test_mcp_rejects_missing_and_invalid_bearer_token() -> None:
    main_mod.init_pool = lambda: None
    main_mod.close_pool = lambda: None
    os.environ["ORDER_SIM_INTERVAL_SECONDS"] = "0"

    with TestClient(main_mod.app) as client:
        r_missing = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        assert r_missing.status_code == 401
        assert "bearer" in r_missing.headers.get("www-authenticate", "").lower()

        r_bad = client.post(
            "/mcp",
            headers={"Authorization": "Bearer totally-invalid-token"},
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        )
        assert r_bad.status_code == 401
