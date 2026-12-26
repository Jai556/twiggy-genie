"""Dish presentation metadata: estimated servings & exact dish-specific photo URLs.

Every one of the 47 unique base dishes in `twiggy.dishes` (3,000 items total) maps
to its own dedicated local photo in `/static/images/dishes/` via `dish_image_map.json`.
Attribution lives in `app/static/images/dishes/SOURCES.md`.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

_PORTION_SERVES_MAP: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b(family|bucket|feast|party|mega)\b", re.I), "Serves 3–4"),
    (re.compile(r"\b(platter|sharing|for\s*2|couple)\b", re.I), "Serves 2"),
    (re.compile(r"\b(combo|thali|meal\s*box|special)\b", re.I), "Serves 1–2"),
    (re.compile(r"\b(half|mini|single|solo|shot|cup)\b", re.I), "Serves 1"),
    (re.compile(r"\b(lassi|chai|tea|coffee|juice|shake|soda|mojito|cooler|water|drink)\b", re.I), "Serves 1 (drink)"),
    (re.compile(r"\b(jamun|rasmalai|halwa|kulfi|ice\s*cream|brownie|cake|pastry|sweet|payasam|kheer|laddu|barfi|custard|chikki)\b", re.I), "Serves 1 (dessert)"),
)

_FALLBACK_CUISINE_MAP: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b(seafood|fish|prawn|crab)\b", re.I), "/static/images/dishes/seafood.jpg"),
    (re.compile(r"\b(healthy|salad|quinoa|millet)\b", re.I), "/static/images/dishes/healthy.jpg"),
    (re.compile(r"\b(biryani|pulao|rice)\b", re.I), "/static/images/dishes/biryani.jpg"),
    (re.compile(r"\b(south\s*indian|dosa|idli|vada|upma)\b", re.I), "/static/images/dishes/south_indian.jpg"),
    (re.compile(r"\b(chinese|noodle|manchurian|schezwan|kung\s*pao)\b", re.I), "/static/images/dishes/chinese.jpg"),
    (re.compile(r"\b(street\s*food|chaat|puri|pav|dabeli)\b", re.I), "/static/images/dishes/chaat.jpg"),
    (re.compile(r"\b(dessert|sweet|jamun|rasmalai|brownie|custard|chikki)\b", re.I), "/static/images/dishes/dessert.jpg"),
    (re.compile(r"\b(north\s*indian|paneer|paratha|butter|dal|rogan|chole)\b", re.I), "/static/images/dishes/north_indian.jpg"),
)

_VARIANT_SUFFIX = re.compile(r"\s*\([^)]*\)\s*$")
_NON_ALNUM = re.compile(r"[^a-z0-9]+")

_MAP_PATH = Path(__file__).resolve().parent / "dish_image_map.json"
_DISH_IMAGE_MAP: dict[str, str] = (
    json.loads(_MAP_PATH.read_text(encoding="utf-8")) if _MAP_PATH.exists() else {}
)


def _dish_slug(dish_name: str) -> str:
    """Normalize a dish name (preserving `(Coastal)` in Veg Thali (Coastal)) to its photo slug."""
    raw = (dish_name or "").strip()
    if "veg thali" in raw.lower() and "coastal" in raw.lower():
        return "veg_thali_coastal"
    base = _VARIANT_SUFFIX.sub("", raw).strip().lower()
    return _NON_ALNUM.sub("_", base).strip("_")


def estimate_serves(dish_name: str, price_paise: int = 0) -> str:
    """Estimate how many people a single dish order typically serves."""
    name = (dish_name or "").strip()
    for pattern, label in _PORTION_SERVES_MAP:
        if pattern.search(name):
            return label
    if price_paise >= 48000:
        return "Serves 2"
    if price_paise >= 32000:
        return "Serves 1–2"
    return "Serves 1"


def get_dish_image_url(dish_name: str, cuisine: str = "") -> str:
    """Return the exact dish-specific photo URL (falling back to cuisine photo if ever unmapped)."""
    slug = _dish_slug(dish_name)
    filename = _DISH_IMAGE_MAP.get(slug)
    if filename:
        return f"/static/images/dishes/{filename}"
    for pattern, url in _FALLBACK_CUISINE_MAP:
        if pattern.search(dish_name or "") or pattern.search(cuisine or ""):
            return url
    return "/static/images/dishes/default_meal.jpg"
