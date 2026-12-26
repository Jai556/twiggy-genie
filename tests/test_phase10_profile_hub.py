"""Phase 10 unit tests: Profile Hub routes, auth gates, scroll fix & Saved Groups UI."""

from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("DATABASE_URL", "postgresql://user:pass@localhost:5432/postgres")
os.environ.setdefault("JWT_SECRET", "test-secret-key-with-at-least-32-characters-long")

from fastapi.testclient import TestClient

from app.main import app

ROOT = Path(__file__).resolve().parent.parent


def test_profile_hub_routes_require_auth() -> None:
    client = TestClient(app)
    assert client.get("/api/profile/overview").status_code == 401
    assert client.get("/api/profile/order-history").status_code == 401
    assert client.get("/api/preferences/restaurants").status_code == 401
    assert (
        client.post(
            "/api/preferences/restaurants",
            json={"restaurant_id": "R001", "sentiment": "like"},
        ).status_code
        == 401
    )
    assert client.get("/api/saved-groups").status_code == 401
    assert client.post("/api/saved-groups", json={"name": "Friends Group"}).status_code == 401


def test_order_tracker_scroll_fix_and_profile_hub_ui() -> None:
    css = (ROOT / "app" / "static" / "styles.css").read_text(encoding="utf-8")
    html = (ROOT / "app" / "static" / "index.html").read_text(encoding="utf-8")
    js = (ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")
    grp_html = (ROOT / "app" / "static" / "group.html").read_text(encoding="utf-8")

    # Scroll fix: panels inside .side-column must not shrink/clip tall Order Tracker content
    assert ".side-column > .panel { flex-shrink: 0; overflow: visible; }" in css

    # All 5 Profile Hub tabs + saved-group launcher
    for marker in ("ptab-overview", "ptab-orders", "ptab-prefs", "ptab-groups", "ptab-address", "gc-saved-group"):
        assert marker in html, f"Missing {marker} in index.html"
    for marker in ("openProfileTab", "/api/profile/overview", "/api/profile/order-history", "/api/preferences/restaurants", "/api/saved-groups"):
        assert marker in js, f"Missing {marker} in app.js"
    # Pre-loaded saved-group members can pick their own name on the share link
    assert "grp-preloaded-pick" in grp_html
