"""Unit tests for Phase 7: structured address, deliverable range, partner GPS & Hinglish voice."""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@localhost:5432/unused")
os.environ.setdefault("JWT_SECRET", "test-only-secret-key-that-is-longer-than-32-chars")

from app.agent.confirmation import is_explicit_confirmation  # noqa: E402
from app.services.location import (  # noqa: E402
    MAX_DELIVERY_RADIUS_KM,
    format_full_address,
    get_delivery_partner,
    get_restaurant_contact,
    is_within_delivery_range,
    match_supported_city,
)


def test_format_full_address_and_fallback() -> None:
    full = format_full_address(
        house_flat="Flat 402",
        street="100 Feet Road",
        area="Indiranagar",
        landmark="Metro",
        city="Bengaluru",
        pincode="560038",
    )
    assert full == "Flat 402, 100 Feet Road, Indiranagar, Near Metro, Bengaluru - 560038"
    assert format_full_address(city="Pune", fallback="Old Addr") == "Pune"
    assert format_full_address(fallback="Bengaluru City Center") == "Bengaluru City Center"


def test_match_supported_city_and_delivery_radius() -> None:
    city, nearest, _dist, ok = match_supported_city(12.9716, 77.5946, "Bangalore")
    assert city == "Bengaluru" and nearest == "Bengaluru" and ok is True

    # Jaipur is ~235 km from Delhi — unsupported!
    city2, nearest2, dist2, ok2 = match_supported_city(26.9124, 75.7873, "Jaipur")
    assert city2 is None and nearest2 == "Delhi" and dist2 > 200 and ok2 is False

    assert is_within_delivery_range(12.2) is True
    assert is_within_delivery_range(MAX_DELIVERY_RADIUS_KM) is True
    assert is_within_delivery_range(MAX_DELIVERY_RADIUS_KM + 0.1) is False


def test_restaurant_contact_deterministic_and_safe() -> None:
    c1 = get_restaurant_contact("R001", "Bengaluru")
    c2 = get_restaurant_contact("R001", "Bengaluru")
    assert c1 == c2
    assert "Bengaluru" in c1["address"]
    assert "0000" in c1["phone"]
    assert c1["is_demo_contact"] is True


def test_delivery_partner_gps_interpolation() -> None:
    now = datetime.now(timezone.utc)
    assert get_delivery_partner(
        order_id="o1", status="PLACED", updated_at=now, rest_lat=13.0, rest_lng=77.6, dest_lat=12.9, dest_lng=77.5
    ) is None
    assert get_delivery_partner(
        order_id="o1", status="CANCELLED", updated_at=now, rest_lat=13.0, rest_lng=77.6, dest_lat=12.9, dest_lng=77.5
    ) is None

    acc = get_delivery_partner(
        order_id="o1", status="ACCEPTED", updated_at=now, rest_lat=13.0, rest_lng=77.6, dest_lat=12.9, dest_lng=77.5
    )
    assert acc is not None and acc["progress"] == 0.0 and "90000" in acc["phone"]

    mid = get_delivery_partner(
        order_id="o1",
        status="OUT_FOR_DELIVERY",
        updated_at=now - timedelta(seconds=15),
        rest_lat=13.0,
        rest_lng=77.6,
        dest_lat=12.9,
        dest_lng=77.5,
    )
    assert mid is not None and 0.15 < mid["progress"] < 0.95
    assert 12.9 < mid["lat"] < 13.0 and 77.5 < mid["lng"] < 77.6

    done = get_delivery_partner(
        order_id="o1", status="DELIVERED", updated_at=now, rest_lat=13.0, rest_lng=77.6, dest_lat=12.9, dest_lng=77.5
    )
    assert done is not None and done["progress"] == 1.0 and done["remaining_km"] == 0.0


def test_hinglish_voice_confirm_and_cancel() -> None:
    assert is_explicit_confirmation("haan kar do") is True
    assert is_explicit_confirmation("theek hai bhej do") is True
    assert is_explicit_confirmation("order kar do") is True
    assert is_explicit_confirmation("nahi ruko") is False
    assert is_explicit_confirmation("mat karo cancel") is False
