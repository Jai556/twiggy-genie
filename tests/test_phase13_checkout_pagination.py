"""Tests for checkout validation, branding cleanup, auth gating & pagination helpers."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@localhost:5432/unused")
os.environ.setdefault("JWT_SECRET", "test-only-secret-key-that-is-longer-than-32-chars")

import app.main as main_mod  # noqa: E402
from app.services.checkout import (  # noqa: E402
    _clean_page_params,
    _pagination_meta,
    luhn_check,
    validate_bank_code,
    validate_card_details,
    validate_upi_id,
)
from app.services.errors import ValidationError  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


def test_zero_contest_branding_in_user_facing_files() -> None:
    forbidden = ("india ai open", "round 2", "hackathon", "competition", "contest", "demo entry")
    files = [
        ROOT / "app" / "static" / "index.html",
        ROOT / "app" / "static" / "group.html",
        ROOT / "app" / "static" / "app.js",
        ROOT / "app" / "static" / "checkout.js",
        ROOT / "app" / "static" / "styles.css",
        ROOT / "app" / "main.py",
        ROOT / "app" / "routes" / "location.py",
    ]
    for path in files:
        text = path.read_text(encoding="utf-8").lower()
        for word in forbidden:
            assert word not in text, f"Found forbidden contest text {word!r} in {path}"


def test_card_luhn_expiry_cvv_and_masking() -> None:
    assert luhn_check("4242 4242 4242 4242")
    assert not luhn_check("4242 4242 4242 4243")
    assert not luhn_check("0000 0000 0000 0000")

    label, decline = validate_card_details(
        card_number="4242 4242 4242 4242",
        card_holder="Rahul Sharma",
        expiry="12/29",
        cvv="123",
    )
    assert label == "Visa •••• 4242"
    assert decline is False
    # Raw card number & CVV never appear in the masked label
    assert "424242" not in label and "123" not in label

    # Valid Luhn test card ending in 0002 -> deterministic sandbox decline
    label2, decline2 = validate_card_details(
        card_number="4000 0000 0000 0002",
        card_holder="Rahul Sharma",
        expiry="12/29",
        cvv="123",
    )
    assert label2 == "Visa •••• 0002" and decline2 is True

    with pytest.raises(ValidationError):
        validate_card_details(card_number="4242 4242 4242 4242", card_holder="A", expiry="12/29", cvv="123")
    with pytest.raises(ValidationError):
        validate_card_details(card_number="4242 4242 4242 4242", card_holder="Rahul", expiry="01/20", cvv="123")
    with pytest.raises(ValidationError):
        validate_card_details(card_number="4242 4242 4242 4242", card_holder="Rahul", expiry="12/29", cvv="12")


def test_upi_and_net_banking_validation() -> None:
    assert validate_upi_id("Rahul.S@okaxis") == ("rahul.s@okaxis", False)
    assert validate_upi_id("fail@upi")[1] is True
    with pytest.raises(ValidationError):
        validate_upi_id("not-a-upi-id")

    assert validate_bank_code("hdfc") == ("HDFC Bank (Sandbox)", False)
    with pytest.raises(ValidationError):
        validate_bank_code("UNKNOWN")


def test_pagination_helpers() -> None:
    assert _clean_page_params(0, 17) == (1, 10, 0)
    assert _clean_page_params(3, 5) == (3, 5, 10)
    assert _pagination_meta(2, 10, 23) == {"page": 2, "page_size": 10, "total_count": 23, "total_pages": 3}
    assert _pagination_meta(9, 10, 5) == {"page": 1, "page_size": 10, "total_count": 5, "total_pages": 1}
    assert _pagination_meta(1, 10, 0) == {"page": 1, "page_size": 10, "total_count": 0, "total_pages": 1}


def test_new_checkout_and_history_routes_require_auth() -> None:
    main_mod.init_pool = lambda: None
    main_mod.close_pool = lambda: None
    os.environ["ORDER_SIM_INTERVAL_SECONDS"] = "0"
    with TestClient(main_mod.app) as client:
        assert client.get("/api/addresses").status_code == 401
        assert client.post("/api/addresses", json={}).status_code == 401
        assert client.get("/api/checkout/active").status_code == 401
        assert client.post("/api/checkout/session", json={}).status_code == 401
        assert client.get("/api/transactions").status_code == 401
        assert client.get("/api/audit-logs").status_code == 401
        assert client.get("/api/reviews").status_code == 401
