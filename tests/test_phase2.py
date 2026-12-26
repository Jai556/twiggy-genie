"""Unit tests for Phase 2 ETA math, lifecycle rules, and commerce helpers."""

from __future__ import annotations

import os

os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@localhost:5432/unused")
os.environ.setdefault("JWT_SECRET", "test-only-secret-key-that-is-longer-than-32-chars")

from app.services.commerce import (  # noqa: E402
    _dish_diet_sql_clause,
    _snapshot_signature,
    next_order_status,
)
from app.services.eta import (  # noqa: E402
    delivery_eta_minutes,
    delivery_fee_paise,
    haversine_km,
    travel_minutes,
)


def test_haversine_and_eta_math() -> None:
    assert haversine_km(12.9716, 77.5946, 12.9716, 77.5946) == 0.0
    # Roughly 111 km per degree of latitude
    dist = haversine_km(12.0, 77.0, 13.0, 77.0)
    assert 110 <= dist <= 112

    # 2.5 km => 5 + ceil(2.5 * 4) = 15 min travel; + 10 min prep = 25 min ETA
    assert travel_minutes(2.5) == 15
    assert delivery_eta_minutes(10, 2.5) == 25

    # Fee: ₹29 base up to 3 km, +₹5 per extra km (rounded up)
    assert delivery_fee_paise(0.0) == 2900
    assert delivery_fee_paise(3.0) == 2900
    assert delivery_fee_paise(3.1) == 3400
    assert delivery_fee_paise(5.0) == 3900


def test_order_lifecycle_transitions() -> None:
    assert next_order_status("PLACED") == "ACCEPTED"
    assert next_order_status("ACCEPTED") == "PREPARING"
    assert next_order_status("PREPARING") == "OUT_FOR_DELIVERY"
    assert next_order_status("OUT_FOR_DELIVERY") == "DELIVERED"
    assert next_order_status("DELIVERED") is None
    assert next_order_status("CANCELLED") is None


def test_diet_sql_clauses_and_snapshot_signature() -> None:
    assert _dish_diet_sql_clause("jain") == "(d.veg_type = 'veg' AND d.jain_friendly = true)"
    assert _dish_diet_sql_clause("veg") == "(d.veg_type = 'veg')"
    assert _dish_diet_sql_clause("eggetarian") == "(d.veg_type IN ('veg', 'egg'))"
    assert _dish_diet_sql_clause("nonveg") == "TRUE"
    assert _dish_diet_sql_clause(None) == "TRUE"

    sig_a = _snapshot_signature(
        [
            {"dish_id": "D0002", "quantity": 1, "unit_price_paise": 28600},
            {"dish_id": "D0001", "quantity": 2, "unit_price_paise": 34300},
        ]
    )
    sig_b = _snapshot_signature(
        [
            {"dish_id": "D0001", "quantity": 2, "unit_price_paise": 34300},
            {"dish_id": "D0002", "quantity": 1, "unit_price_paise": 28600},
        ]
    )
    assert sig_a == sig_b
