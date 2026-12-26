"""Location, structured address, deliverable-range, restaurant contact & rider helpers.

Note: The base restaurant catalog ships restaurant `name`, `city`, `lat`, `lng`.
Street addresses, phone numbers (safe `0000` placeholder prefix), and delivery partner
profiles/GPS coordinates are deterministically simulated from IDs for demo/tracking UX
and flagged `is_demo_contact=True` so they are transparent and never flicker.
"""

from __future__ import annotations

import hashlib
import math
from datetime import datetime, timezone
from typing import Any

from app.services.eta import haversine_km

MAX_DELIVERY_RADIUS_KM = 15.0

CITY_CENTERS: dict[str, tuple[float, float]] = {
    "Bengaluru": (12.9680, 77.5871),
    "Chennai": (13.0689, 80.2747),
    "Delhi": (28.6225, 77.2146),
    "Hyderabad": (17.3892, 78.4804),
    "Mumbai": (19.0590, 72.8782),
    "Pune": (18.5116, 73.8745),
}

_CITY_ALIASES = {
    "bengaluru": "Bengaluru",
    "bangalore": "Bengaluru",
    "chennai": "Chennai",
    "madras": "Chennai",
    "delhi": "Delhi",
    "new delhi": "Delhi",
    "ncr": "Delhi",
    "hyderabad": "Hyderabad",
    "mumbai": "Mumbai",
    "bombay": "Mumbai",
    "navi mumbai": "Mumbai",
    "thane": "Mumbai",
    "pune": "Pune",
    "pimpri-chinchwad": "Pune",
}

_AREA_BY_CITY: dict[str, tuple[str, ...]] = {
    "Bengaluru": ("Indiranagar", "Koramangala", "HSR Layout", "Jayanagar", "Whitefield"),
    "Chennai": ("T. Nagar", "Adyar", "Velachery", "Anna Nagar", "Mylapore"),
    "Delhi": ("Connaught Place", "Saket", "Hauz Khas", "Rajouri Garden", "Lajpat Nagar"),
    "Hyderabad": ("Banjara Hills", "Jubilee Hills", "Madhapur", "Gachibowli", "Begumpet"),
    "Mumbai": ("Bandra West", "Andheri West", "Lower Parel", "Powai", "Dadar"),
    "Pune": ("Koregaon Park", "Kothrud", "Viman Nagar", "Baner", "FC Road"),
}

_STD_CODE: dict[str, str] = {
    "Bengaluru": "80",
    "Chennai": "44",
    "Delhi": "11",
    "Hyderabad": "40",
    "Mumbai": "22",
    "Pune": "20",
}

_ROADS = (
    "MG Road",
    "100 Feet Road",
    "Station Road",
    "Main Market Street",
    "Residency Road",
    "Park Avenue",
)

_PARTNERS = (
    ("Arjun Nair", "EV Scooter · KA-01-EV-1042", 4.9),
    ("Priya Kulkarni", "Honda Activa · MH-12-DP-2218", 4.8),
    ("Rohan Verma", "TVS iQube · DL-03-EV-5581", 4.7),
    ("Karthik Reddy", "Ather 450X · TS-09-EV-3340", 4.9),
    ("Sneha Iyer", "Suzuki Access · TN-01-DP-7712", 4.8),
    ("Aman Deshmukh", "Bajaj Chetak · MH-01-EV-8894", 4.7),
)


def is_within_delivery_range(distance_km: float) -> bool:
    return distance_km <= MAX_DELIVERY_RADIUS_KM


def format_full_address(
    *,
    house_flat: str = "",
    street: str = "",
    area: str = "",
    landmark: str = "",
    city: str = "",
    pincode: str = "",
    fallback: str = "",
) -> str:
    """Combine structured address fields into one clean single-line delivery address."""
    parts: list[str] = []
    if house_flat.strip():
        parts.append(house_flat.strip())
    if street.strip():
        parts.append(street.strip())
    if area.strip():
        parts.append(area.strip())
    if landmark.strip():
        parts.append(f"Near {landmark.strip()}")
    if city.strip():
        city_part = city.strip()
        if pincode.strip():
            city_part = f"{city_part} - {pincode.strip()}"
        parts.append(city_part)
    if parts:
        return ", ".join(parts)
    if fallback.strip():
        return fallback.strip()
    return f"{city.strip()} City Center" if city.strip() else "Delivery Address"


def match_supported_city(
    lat: float, lng: float, city_hint: str | None = None
) -> tuple[str | None, str, float, bool]:
    """Match GPS/geocode to one of Twiggy's 6 cities.

    Returns (matched_city_or_None, nearest_city, distance_to_nearest_km, is_supported).
    """
    if city_hint:
        key = city_hint.strip().lower()
        for alias, canonical in _CITY_ALIASES.items():
            if alias == key or alias in key:
                center = CITY_CENTERS[canonical]
                dist = haversine_km(lat, lng, center[0], center[1])
                return canonical, canonical, dist, dist <= 40.0

    best_city = min(
        CITY_CENTERS,
        key=lambda c: haversine_km(lat, lng, CITY_CENTERS[c][0], CITY_CENTERS[c][1]),
    )
    center = CITY_CENTERS[best_city]
    dist = haversine_km(lat, lng, center[0], center[1])
    if dist <= 40.0:
        return best_city, best_city, dist, True
    return None, best_city, dist, False


def _stable_index(key: str, mod: int) -> int:
    digest = hashlib.sha256(key.encode("utf-8")).digest()
    return int.from_bytes(digest[:4], "big") % mod


def get_restaurant_contact(restaurant_id: str, city: str) -> dict[str, Any]:
    """Deterministic demo address & safe placeholder phone for a restaurant."""
    idx = _stable_index(restaurant_id, 10_000)
    areas = _AREA_BY_CITY.get(city, ("Central Market",))
    area = areas[idx % len(areas)]
    road = _ROADS[(idx // 7) % len(_ROADS)]
    plot = (idx % 120) + 1
    std = _STD_CODE.get(city, "80")
    suffix = f"{(idx % 9000) + 1000}"
    return {
        "address": f"Plot {plot}, {road}, {area}, {city}",
        # Safe synthetic placeholder number (0000 exchange) — never a real person's phone.
        "phone": f"+91 {std} 0000 {suffix}",
        "is_demo_contact": True,
    }


def get_delivery_partner(
    *,
    order_id: str,
    status: str,
    updated_at: datetime,
    rest_lat: float,
    rest_lng: float,
    dest_lat: float | None,
    dest_lng: float | None,
) -> dict[str, Any] | None:
    """Return assigned demo delivery partner + live interpolated GPS for an order."""
    if status in ("PLACED", "CANCELLED"):
        return None

    idx = _stable_index(order_id, len(_PARTNERS))
    name, vehicle, rating = _PARTNERS[idx]
    phone_num = f"+91 90000 {10000 + (_stable_index(order_id + ':ph', 89999))}"

    end_lat = dest_lat if dest_lat is not None else rest_lat
    end_lng = dest_lng if dest_lng is not None else rest_lng

    if status == "ACCEPTED":
        progress = 0.0
        note = "Partner assigned and heading to the restaurant."
    elif status == "PREPARING":
        progress = 0.0
        note = "Partner has reached the restaurant and is waiting for your order."
    elif status == "OUT_FOR_DELIVERY":
        now_utc = datetime.now(timezone.utc)
        upd_utc = updated_at if updated_at.tzinfo else updated_at.replace(tzinfo=timezone.utc)
        elapsed = max(0.0, (now_utc - upd_utc).total_seconds())
        # Smooth live animation from 15% to 92% across ~30 seconds (matches simulator interval).
        progress = round(min(0.92, 0.15 + (elapsed / 30.0) * 0.77), 3)
        note = "Picked up! On the way to your delivery address."
    else:  # DELIVERED
        progress = 1.0
        note = "Delivered at your address."

    cur_lat = round(rest_lat + (end_lat - rest_lat) * progress, 5)
    cur_lng = round(rest_lng + (end_lng - rest_lng) * progress, 5)
    remaining_km = haversine_km(cur_lat, cur_lng, end_lat, end_lng)

    return {
        "name": name,
        "phone": phone_num,
        "vehicle": vehicle,
        "rating": rating,
        "lat": cur_lat,
        "lng": cur_lng,
        "progress": progress,
        "remaining_km": remaining_km,
        "status_note": note,
        "is_demo_contact": True,
    }


def bearing_degrees(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Optional compass bearing helper (reserved for rider heading icons)."""
    y = math.sin(math.radians(lng2 - lng1)) * math.cos(math.radians(lat2))
    x = math.cos(math.radians(lat1)) * math.sin(math.radians(lat2)) - (
        math.sin(math.radians(lat1))
        * math.cos(math.radians(lat2))
        * math.cos(math.radians(lng2 - lng1))
    )
    return (math.degrees(math.atan2(y, x)) + 360.0) % 360.0
