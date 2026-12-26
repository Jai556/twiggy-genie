"""Unit tests for Phase 1 helpers (no live DB required)."""

from __future__ import annotations

import os
import pytest

# Set a dummy test-only secret before importing app modules.
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@localhost:5432/unused")
os.environ.setdefault("JWT_SECRET", "test-only-secret-key-that-is-longer-than-32-chars")

from app.auth.normalizers import (  # noqa: E402
    normalize_allergens,
    normalize_city,
    normalize_diet,
    paise_to_rupees,
    rupees_to_paise,
)
from app.auth.passwords import hash_password, verify_password  # noqa: E402
from app.auth.tokens import create_access_token, decode_access_token  # noqa: E402


def test_password_roundtrip_and_eval_null() -> None:
    pw_hash = hash_password("MyStrongPass123!")
    assert pw_hash.startswith("scrypt$")
    assert verify_password("MyStrongPass123!", pw_hash) is True
    assert verify_password("WrongPass", pw_hash) is False
    # Eval accounts have NULL password_hash and must never authenticate via password.
    assert verify_password("anything", None) is False


def test_jwt_is_thin_and_verifies() -> None:
    uid = "11111111-2222-3333-4444-555555555555"
    token = create_access_token(user_id=uid, is_eval=True)
    payload = decode_access_token(token)
    assert payload["sub"] == uid
    assert payload["is_eval"] is True
    # Ensure sensitive profile fields are NOT stored inside the JWT payload.
    assert "diet" not in payload
    assert "allergens" not in payload
    assert "budget" not in payload


def test_diet_and_allergen_normalization() -> None:
    assert normalize_diet("veg") == "veg"
    assert normalize_diet("JAIN") == "jain"
    assert normalize_diet("eggetarian") == "eggetarian"
    assert normalize_diet("non-veg") == "nonveg"
    with pytest.raises(ValueError):
        normalize_diet("keto")

    assert normalize_allergens(["Peanuts", "tree nuts", "peanuts", "soya", "Eggs"]) == [
        "peanut",
        "tree_nut",
        "soy",
        "egg",
    ]


def test_city_and_money_helpers() -> None:
    assert normalize_city("bengaluru") == "Bengaluru"
    with pytest.raises(ValueError):
        normalize_city("Atlantis")

    assert rupees_to_paise(343) == 34300
    assert rupees_to_paise(199.99) == 19999
    assert paise_to_rupees(34300) == 343.0
    assert paise_to_rupees(None) is None
