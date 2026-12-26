"""Pure distance, delivery ETA, and delivery fee calculations (M2).

Formula (matches the brief):
    delivery_eta = prep_minutes + travel_minutes(distance_km)

Where:
    - distance_km uses the Haversine great-circle formula on restaurant & user lat/lng.
    - travel_minutes = 5 min dispatch + ceil(distance_km * 4 min/km) (~15 km/h city traffic).
    - delivery_fee_paise = ₹29 base up to 3 km, then +₹5 per extra km (rounded up).
"""

from __future__ import annotations

import math

EARTH_RADIUS_KM = 6371.0
BASE_DISPATCH_MINUTES = 5
MINUTES_PER_KM = 4.0
BASE_DELIVERY_FEE_PAISE = 2900
EXTRA_KM_FEE_PAISE = 500
FREE_BASE_DISTANCE_KM = 3.0


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Great-circle distance in kilometers between two GPS coordinates."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lng2 - lng1)

    a = (
        math.sin(d_phi / 2) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    )
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))
    return round(EARTH_RADIUS_KM * c, 2)


def travel_minutes(distance_km: float) -> int:
    """Estimated rider travel time including dispatch buffer."""
    return BASE_DISPATCH_MINUTES + math.ceil(max(0.0, distance_km) * MINUTES_PER_KM)


def delivery_eta_minutes(prep_minutes: int, distance_km: float) -> int:
    """Total ETA = kitchen prep time + distance-based travel time."""
    return max(0, int(prep_minutes)) + travel_minutes(distance_km)


def delivery_fee_paise(distance_km: float) -> int:
    """Deterministic integer-paise delivery fee based on distance."""
    extra_km = max(0.0, distance_km - FREE_BASE_DISTANCE_KM)
    return BASE_DELIVERY_FEE_PAISE + math.ceil(extra_km) * EXTRA_KM_FEE_PAISE
