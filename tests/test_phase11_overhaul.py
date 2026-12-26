"""Phase 11 unit tests: Overhaul auth/account routes, group cancel, theme/toast/dropdown UI, zero native alerts."""

from __future__ import annotations

import os
import re
from pathlib import Path

os.environ.setdefault("DATABASE_URL", "postgresql://user:pass@localhost:5432/postgres")
os.environ.setdefault("JWT_SECRET", "test-secret-key-with-at-least-32-characters-long")

from fastapi.testclient import TestClient

from app.main import app

ROOT = Path(__file__).resolve().parent.parent


def test_new_account_and_group_cancel_routes_require_auth() -> None:
    client = TestClient(app)
    assert (
        client.post(
            "/api/auth/change-password",
            json={"current_password": "oldpassword", "new_password": "newpassword123"},
        ).status_code
        == 401
    )
    assert (
        client.request(
            "DELETE",
            "/api/auth/account",
            json={"password": "oldpassword", "confirm_text": "DELETE"},
        ).status_code
        == 401
    )
    assert client.delete("/api/group-orders/GRP-TEST01").status_code == 401


def test_overhaul_ui_has_no_native_alerts_or_confirms() -> None:
    js = (ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")
    assert not re.search(r"\b(?:alert|confirm|prompt)\(", js), "Found native browser alert/confirm/prompt in app.js!"


def test_overhaul_ui_features_wired() -> None:
    html = (ROOT / "app" / "static" / "index.html").read_text(encoding="utf-8")
    css = (ROOT / "app" / "static" / "styles.css").read_text(encoding="utf-8")
    js = (ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")
    grp_html = (ROOT / "app" / "static" / "group.html").read_text(encoding="utf-8")

    # Unified account dropdown, 6-tab Profile Hub, masked token, toast stack, confirm modal
    for marker in (
        "btn-account-menu",
        "account-dropdown",
        "ptab-account",
        "subtab-chats",
        "btn-toggle-token",
        "gc-rest-search",
        "confirm-modal",
        "toast-stack",
        "change-password-form",
        "delete-account-form",
    ):
        assert marker in html, f"Missing {marker} in index.html"

    # Dark theme, skeletons, toast & mobile rules
    for marker in ('[data-theme="dark"]', ".toast-stack", ".skeleton-card", ".account-dropdown", ".group-code-pill"):
        assert marker in css, f"Missing {marker} in styles.css"

    # JS helpers wired
    for marker in ("toast(", "askConfirm(", "copyTextSafe(", "applyTheme(", "playOrderChime(", "/api/auth/change-password", "/api/auth/account"):
        assert marker in js, f"Missing {marker} in app.js"

    # Group page switch member & personalized pre-fetch
    assert "btn-switch-member" in grp_html
    assert "data-pick-mem" in grp_html
    assert 'data-theme' in grp_html
