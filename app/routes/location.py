"""Location routes: reverse-geocode GPS pin & check deliverable surrounding restaurants."""

from __future__ import annotations

from typing import Any

import httpx
from fastapi import APIRouter, Query

from app.db import get_conn
from app.services.eta import haversine_km
from app.services.location import (
    MAX_DELIVERY_RADIUS_KM,
    format_full_address,
    is_within_delivery_range,
    match_supported_city,
)

router = APIRouter(prefix="/api/location", tags=["location"])


@router.get("/reverse")
async def reverse_geocode(
    lat: float = Query(..., ge=-90, le=90),
    lng: float = Query(..., ge=-180, le=180),
) -> dict[str, Any]:
    """Reverse-geocode coordinates using OpenStreetMap Nominatim (graceful fallback if offline)."""
    house_flat = ""
    street = ""
    area = ""
    pincode = ""
    city_hint = ""
    display_name = ""

    try:
        async with httpx.AsyncClient(timeout=6.0) as client:
            resp = await client.get(
                "https://nominatim.openstreetmap.org/reverse",
                params={"format": "jsonv2", "lat": lat, "lon": lng, "addressdetails": 1},
                headers={"User-Agent": "TwiggyGenie/1.0 (Food Delivery Web App)"},
            )
            if resp.status_code == 200:
                payload = resp.json()
                addr = payload.get("address") or {}
                house_flat = str(addr.get("house_number") or addr.get("building") or "").strip()
                street = str(addr.get("road") or addr.get("pedestrian") or "").strip()
                area = str(
                    addr.get("suburb")
                    or addr.get("neighbourhood")
                    or addr.get("city_district")
                    or ""
                ).strip()
                city_hint = str(
                    addr.get("city")
                    or addr.get("town")
                    or addr.get("state_district")
                    or addr.get("county")
                    or ""
                ).strip()
                pincode = str(addr.get("postcode") or "").strip()
                display_name = str(payload.get("display_name") or "").strip()
    except Exception:
        # Never block location detection if Nominatim is unreachable or rate-limited.
        pass

    matched_city, nearest_city, dist_to_city, supported = match_supported_city(lat, lng, city_hint)
    effective_city = matched_city or nearest_city
    formatted = format_full_address(
        house_flat=house_flat,
        street=street,
        area=area,
        city=city_hint or effective_city,
        pincode=pincode,
        fallback=display_name or f"Pinned location ({lat:.5f}, {lng:.5f})",
    )

    return {
        "lat": round(lat, 6),
        "lng": round(lng, 6),
        "house_flat": house_flat,
        "street": street,
        "area": area,
        "landmark": "",
        "city": effective_city,
        "detected_city_raw": city_hint or None,
        "pincode": pincode,
        "address": formatted,
        "is_supported_city": supported,
        "nearest_city": nearest_city,
        "distance_to_city_center_km": dist_to_city,
        "max_delivery_km": MAX_DELIVERY_RADIUS_KM,
    }


@router.get("/nearby-check")
def check_surrounding_restaurants(
    lat: float = Query(..., ge=-90, le=90),
    lng: float = Query(..., ge=-180, le=180),
) -> dict[str, Any]:
    """Count open restaurants within MAX_DELIVERY_RADIUS_KM of the given GPS location."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id, name, city, lat, lng, is_open FROM restaurants")
            rows = cur.fetchall()

    deliverable_open = 0
    nearest_km: float | None = None
    nearest_name = ""
    nearest_city = ""

    for r in rows:
        d = haversine_km(lat, lng, float(r["lat"]), float(r["lng"]))
        if nearest_km is None or d < nearest_km:
            nearest_km = d
            nearest_name = r["name"]
            nearest_city = r["city"]
        if r["is_open"] and is_within_delivery_range(d):
            deliverable_open += 1

    return {
        "lat": round(lat, 6),
        "lng": round(lng, 6),
        "max_delivery_km": MAX_DELIVERY_RADIUS_KM,
        "deliverable_open_restaurants": deliverable_open,
        "is_deliverable_area": deliverable_open > 0,
        "nearest_restaurant": {
            "name": nearest_name,
            "city": nearest_city,
            "distance_km": nearest_km,
        }
        if nearest_km is not None
        else None,
    }
