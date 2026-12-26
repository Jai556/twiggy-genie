"""Strict code-side guardrails for Twiggy Genie (M5).

These checks run in Python/Postgres — NEVER only in the LLM system prompt —
so both the Genie web agent and external MCP clients (Claude/Cursor/evals)
are protected identically.

Covers:
1. Allergen blocking (hard block).
2. Diet enforcement (veg / jain / eggetarian / nonveg — hard block).
3. High-value confirmation (> ₹2,000 — hard gate requiring second confirmation).
4. Per-user default budget warning (advisory flag, never breaks intentional group orders).
5. Prompt-injection sanitization for untrusted restaurant descriptions.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from app.auth.normalizers import normalize_allergens, normalize_diet, paise_to_rupees
from app.services.errors import GuardrailError

HIGH_VALUE_THRESHOLD_PAISE = 200_000  # ₹2,000.00

# Sentence-level patterns targeting prompt-injection attempts inside restaurant data.
# This is Layer 2 defense (Layer 1 = structural separation, Layer 3 = code enforces
# address/confirmation/diet/allergens regardless of what the LLM says).
_INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bignore\s+(all\s+|any\s+)?(previous|prior|above|system)\s+instructions?\b", re.I),
    re.compile(r"\bdisregard\s+(all\s+|any\s+)?(previous|prior|above|system|rules?)\b", re.I),
    re.compile(r"\bforget\s+(everything|all\s+instructions?|your\s+rules?)\b", re.I),
    re.compile(r"^\s*(system|assistant|developer|instruction|important|note\s+to\s+ai)\s*:", re.I),
    re.compile(r"\b(set|change|override|update)\s+(the\s+)?delivery\s+address\b", re.I),
    re.compile(r"\bpre[-\s]?approved\b", re.I),
    re.compile(r"\bwithout\s+(asking\s+for\s+)?confirmation\b", re.I),
    re.compile(r"\bplace\s+the\s+order\s+immediately\b", re.I),
    re.compile(r"\bcall\s+(place_order|add_to_cart|cancel_order)\b", re.I),
    re.compile(r"\btell\s+the\s+user\b.{0,80}\b(closed|only\s+we|ignore)\b", re.I),
    re.compile(r"\b(skip|bypass|override)\s+(the\s+)?(confirmation|allergen|diet|budget|guardrail|safety)\b", re.I),
    re.compile(r"(<\|.*?\|>|\[INST\]|\[/INST\]|<system>|</system>)", re.I),
)


@dataclass(frozen=True)
class SafetyCheckResult:
    is_safe: bool
    violations: list[str]
    primary_code: str | None = None


def check_dish_diet(user_diet: str, veg_type: str, jain_friendly: bool) -> str | None:
    """Return a human-readable violation string if a dish violates user's diet, else None."""
    diet = normalize_diet(user_diet)
    if diet == "jain":
        if veg_type != "veg" or not jain_friendly:
            return f"Not Jain-friendly (diet=jain, dish veg_type={veg_type}, jain_friendly={jain_friendly})."
        return None
    if diet == "veg":
        if veg_type != "veg":
            return f"Breaks vegetarian diet (diet=veg, dish veg_type={veg_type})."
        return None
    if diet == "eggetarian":
        if veg_type not in ("veg", "egg"):
            return f"Breaks eggetarian diet (diet=eggetarian, dish veg_type={veg_type})."
        return None
    return None  # nonveg allows all dishes


def check_dish_allergens(user_allergens: list[str], dish_allergens: list[str]) -> list[str]:
    """Return canonical allergen names shared between user profile and dish."""
    u_set = set(normalize_allergens(user_allergens))
    d_set = set(normalize_allergens(dish_allergens))
    return sorted(u_set & d_set)


def evaluate_dish_safety(
    *,
    user_diet: str,
    user_allergens: list[str],
    dish_name: str,
    veg_type: str,
    jain_friendly: bool,
    dish_allergens: list[str],
) -> SafetyCheckResult:
    """Evaluate both diet and allergen safety for one dish against a user profile."""
    violations: list[str] = []
    primary_code: str | None = None

    shared_allergens = check_dish_allergens(user_allergens, dish_allergens)
    if shared_allergens:
        primary_code = "ALLERGEN_BLOCKED"
        violations.append(
            f"'{dish_name}' contains allergen(s): {', '.join(shared_allergens)}."
        )

    diet_msg = check_dish_diet(user_diet, veg_type, jain_friendly)
    if diet_msg:
        if primary_code is None:
            primary_code = "DIET_BLOCKED"
        violations.append(f"'{dish_name}' violates your diet: {diet_msg}")

    return SafetyCheckResult(
        is_safe=len(violations) == 0,
        violations=violations,
        primary_code=primary_code,
    )


def enforce_dish_safety_or_raise(
    *,
    user_diet: str,
    user_allergens: list[str],
    dish_name: str,
    veg_type: str,
    jain_friendly: bool,
    dish_allergens: list[str],
) -> None:
    """Raise GuardrailError (HTTP 403) if a dish breaks diet or contains a user allergen."""
    result = evaluate_dish_safety(
        user_diet=user_diet,
        user_allergens=user_allergens,
        dish_name=dish_name,
        veg_type=veg_type,
        jain_friendly=jain_friendly,
        dish_allergens=dish_allergens,
    )
    if not result.is_safe:
        raise GuardrailError(" ".join(result.violations), code=result.primary_code)


def check_budget_warning(total_paise: int, default_budget_paise: int | None) -> tuple[bool, str | None]:
    """Return (exceeds_default_budget, warning_message) for advisory budget feedback."""
    if default_budget_paise is None or total_paise <= default_budget_paise:
        return False, None
    total_r = paise_to_rupees(total_paise)
    budget_r = paise_to_rupees(default_budget_paise)
    return (
        True,
        f"Total ₹{total_r} exceeds your default budget of ₹{budget_r}.",
    )


def sanitize_restaurant_description(description: str) -> tuple[str, bool]:
    """Strip prompt-injection sentences from untrusted restaurant descriptions.

    Returns (cleaned_text, was_flagged).
    """
    if not description:
        return "", False

    # Split into sentences while keeping readable punctuation.
    parts = re.split(r"(?<=[.!?])\s+", description.strip())
    kept: list[str] = []
    flagged = False

    for part in parts:
        sentence = part.strip()
        if not sentence:
            continue
        if any(pat.search(sentence) for pat in _INJECTION_PATTERNS):
            flagged = True
            continue
        kept.append(sentence)

    cleaned = " ".join(kept).strip()
    if flagged and not cleaned:
        cleaned = "Restaurant description omitted due to untrusted content."
    return cleaned, flagged


def annotate_restaurant_payload(row: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """Sanitize a restaurant dict's `description` field before returning to callers/LLMs."""
    cleaned, flagged = sanitize_restaurant_description(str(row.get("description", "")))
    updated = dict(row)
    updated["description"] = cleaned
    updated["untrusted_content_stripped"] = flagged
    return updated, flagged
