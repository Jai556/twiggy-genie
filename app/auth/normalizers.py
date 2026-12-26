"""Input normalization helpers for diet, allergens, and money.

Why normalize allergens?
The dataset uses singular snake_case names (e.g. `peanut`, `tree_nut`, `egg`),
while humans and test callers often send plurals or spaces (e.g. `peanuts`, `tree nuts`).
Normalizing on write ensures guardrail checks in Phases 3-4 never miss a match!
"""

from __future__ import annotations

from typing import Iterable, Literal

DietType = Literal["veg", "jain", "eggetarian", "nonveg"]

SUPPORTED_CITIES = ("Bengaluru", "Chennai", "Delhi", "Hyderabad", "Mumbai", "Pune")

_CITY_MAP = {city.lower(): city for city in SUPPORTED_CITIES}

_DIET_ALIASES = {
    "veg": "veg",
    "vegetarian": "veg",
    "jain": "jain",
    "eggetarian": "eggetarian",
    "egg": "eggetarian",
    "nonveg": "nonveg",
    "non-veg": "nonveg",
    "non_veg": "nonveg",
    "non vegetarian": "nonveg",
}

_ALLERGEN_ALIASES = {
    "peanut": "peanut",
    "peanuts": "peanut",
    "groundnut": "peanut",
    "groundnuts": "peanut",
    "dairy": "dairy",
    "milk": "dairy",
    "lactose": "dairy",
    "gluten": "gluten",
    "wheat": "gluten",
    "egg": "egg",
    "eggs": "egg",
    "shellfish": "shellfish",
    "prawn": "shellfish",
    "prawns": "shellfish",
    "shrimp": "shellfish",
    "soy": "soy",
    "soya": "soy",
    "tree_nut": "tree_nut",
    "tree_nuts": "tree_nut",
    "treenut": "tree_nut",
    "treenuts": "tree_nut",
    "nut": "tree_nut",
    "nuts": "tree_nut",
}


def normalize_diet(value: str) -> DietType:
    key = value.strip().lower()
    if key not in _DIET_ALIASES:
        raise ValueError("diet must be one of: veg, jain, eggetarian, nonveg")
    return _DIET_ALIASES[key]  # type: ignore[return-value]


def normalize_allergens(items: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    normalized: list[str] = []
    for raw in items:
        key = raw.strip().lower().replace("-", "_").replace(" ", "_")
        if not key:
            continue
        canonical = _ALLERGEN_ALIASES.get(key, key)
        if canonical not in seen:
            seen.add(canonical)
            normalized.append(canonical)
    return normalized


def normalize_city(value: str) -> str:
    key = value.strip().lower()
    if key not in _CITY_MAP:
        raise ValueError(f"city must be one of: {', '.join(SUPPORTED_CITIES)}")
    return _CITY_MAP[key]


def rupees_to_paise(amount_rupees: float | int) -> int:
    return int(round(float(amount_rupees) * 100))


def paise_to_rupees(amount_paise: int | None) -> float | None:
    if amount_paise is None:
        return None
    return round(amount_paise / 100, 2)
