"""Phase 12 unit tests: Dish servings, representative local images, phone & DP validation, Menu Browser UI."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from fastapi import HTTPException

os.environ.setdefault("DATABASE_URL", "postgresql://user:pass@localhost:5432/postgres")
os.environ.setdefault("JWT_SECRET", "test-secret-key-with-at-least-32-characters-long")

from app.routes.auth import _clean_avatar_url, _clean_phone
from app.services.dish_meta import estimate_serves, get_dish_image_url

ROOT = Path(__file__).resolve().parent.parent


def test_estimate_serves_portions() -> None:
    assert estimate_serves("Masala Dosa (Regular)", 22000) == "Serves 1"
    assert estimate_serves("Paneer Biryani (Combo)", 32000) == "Serves 1–2"
    assert estimate_serves("Veg Family Platter", 60000) == "Serves 3–4"
    assert estimate_serves("Mango Lassi", 12000) == "Serves 1 (drink)"
    assert estimate_serves("Gulab Jamun", 15000) == "Serves 1 (dessert)"
    assert estimate_serves("Grand Thali", 35000) == "Serves 1–2"
    assert estimate_serves("Chef Roast", 52000) == "Serves 2"


def test_all_dish_image_assets_exist_locally() -> None:
    import json

    img_map = json.loads((ROOT / "app" / "services" / "dish_image_map.json").read_text(encoding="utf-8"))
    assert len(img_map) >= 47, f"Expected all 47 unique dishes mapped, got {len(img_map)}"
    for slug, filename in img_map.items():
        disk_path = ROOT / "app" / "static" / "images" / "dishes" / filename
        assert disk_path.exists() and disk_path.stat().st_size > 4_000, f"Missing image for {slug}: {disk_path}"

    # Distinct dishes in the same cuisine MUST return distinct image URLs!
    assert get_dish_image_url("Masala Dosa (Regular)", "South Indian") != get_dish_image_url("Idli Sambar (Regular)", "South Indian")
    assert get_dish_image_url("Idli Sambar (Regular)", "South Indian") != get_dish_image_url("Medu Vada (Regular)", "South Indian")
    assert get_dish_image_url("Medu Vada (Regular)", "South Indian") != get_dish_image_url("Rava Upma (Regular)", "South Indian")
    assert get_dish_image_url("Rava Upma (Regular)", "South Indian") != get_dish_image_url("Lemon Rice (Regular)", "South Indian")
    assert get_dish_image_url("Lemon Rice (Regular)", "South Indian") != get_dish_image_url("Chettinad Chicken (Regular)", "South Indian")
    assert get_dish_image_url("Pani Puri (Regular)", "Street Food") != get_dish_image_url("Pav Bhaji (Regular)", "Street Food")
    assert get_dish_image_url("Pav Bhaji (Regular)", "Street Food") != get_dish_image_url("Vada Pav (Regular)", "Street Food")
    assert get_dish_image_url("Gulab Jamun (Regular)", "Desserts") != get_dish_image_url("Chocolate Brownie (Regular)", "Desserts")
    assert get_dish_image_url("Veg Thali (Coastal) (Regular)", "Seafood") != get_dish_image_url("Veg Thali (Regular)", "North Indian")


def test_phone_and_avatar_validation() -> None:
    assert _clean_phone("") == ""
    assert _clean_phone("+91 9876543210") == "+91 9876543210"
    with pytest.raises(HTTPException):
        _clean_phone("12345")

    assert _clean_avatar_url("") == ""
    valid_png = "data:image/png;base64,iVBORw0KGgo="
    assert _clean_avatar_url(valid_png) == valid_png
    with pytest.raises(HTTPException):
        _clean_avatar_url("data:image/svg+xml;base64,PHN2Zz4=")
    with pytest.raises(HTTPException):
        _clean_avatar_url("javascript:alert(1)")
    with pytest.raises(HTTPException):
        _clean_avatar_url("data:image/jpeg;base64," + ("A" * 400_000))


def test_phase12_ui_markers_present() -> None:
    html = (ROOT / "app" / "static" / "index.html").read_text(encoding="utf-8")
    js = (ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")
    grp = (ROOT / "app" / "static" / "group.html").read_text(encoding="utf-8")

    for marker in ("btn-open-menu", "menu-modal", "welcome-rest-strip", "reg-phone", "prof-phone", "dp-file-input", "dp-preview"):
        assert marker in html, f"Missing {marker} in index.html"
    for marker in ("openMenuBrowser", "loadWelcomeRestaurants", "compressAvatarToDataUrl", "serves_label", "customer_phone"):
        assert marker in js, f"Missing {marker} in app.js"
    assert "dish-thumb" in grp and "serves_label" in grp
