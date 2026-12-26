"""Shared Twiggy Commerce service layer (M2 + M5 code-side guardrails).

Both FastAPI REST routes (Phase 2) and MCP tools (Phase 3) call these exact
functions so business rules and guardrails live in ONE place — zero duplication.
"""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

from psycopg import Connection

from app.auth.dependencies import AuthenticatedUser
from app.auth.normalizers import normalize_diet, paise_to_rupees, rupees_to_paise
from app.services.audit import record_audit_event
from app.services.errors import ConflictError, GuardrailError, NotFoundError, ValidationError
from app.services.eta import (
    delivery_eta_minutes,
    delivery_fee_paise,
    haversine_km,
    travel_minutes,
)
from app.services.guardrails import (
    HIGH_VALUE_THRESHOLD_PAISE,
    check_budget_warning,
    enforce_dish_safety_or_raise,
    evaluate_dish_safety,
    sanitize_restaurant_description,
)
from app.services.location import (
    MAX_DELIVERY_RADIUS_KM,
    get_delivery_partner,
    get_restaurant_contact,
    is_within_delivery_range,
)
from app.services.dish_meta import estimate_serves, get_dish_image_url

ORDER_LIFECYCLE: tuple[str, ...] = (
    "PLACED",
    "ACCEPTED",
    "PREPARING",
    "OUT_FOR_DELIVERY",
    "DELIVERED",
)
CANCELLABLE_STATUSES: tuple[str, ...] = ("PLACED", "ACCEPTED", "PREPARING")
PREVIEW_TTL_MINUTES = 10
MAX_ITEM_QUANTITY = 50


def next_order_status(current_status: str) -> str | None:
    """Return the next status in the lifecycle, or None if terminal."""
    if current_status not in ORDER_LIFECYCLE:
        return None
    idx = ORDER_LIFECYCLE.index(current_status)
    if idx + 1 >= len(ORDER_LIFECYCLE):
        return None
    return ORDER_LIFECYCLE[idx + 1]


def _dish_diet_sql_clause(diet: str | None) -> str:
    """Return a constant, injection-safe SQL predicate for a dish row aliased `d`."""
    if not diet:
        return "TRUE"
    canonical = normalize_diet(diet)
    if canonical == "jain":
        return "(d.veg_type = 'veg' AND d.jain_friendly = true)"
    if canonical == "veg":
        return "(d.veg_type = 'veg')"
    if canonical == "eggetarian":
        return "(d.veg_type IN ('veg', 'egg'))"
    return "TRUE"  # nonveg allows all dishes


def _format_dish(row: dict[str, Any], distance_km: float, user: AuthenticatedUser, cuisine: str = "") -> dict[str, Any]:
    prep = int(row["prep_minutes"])
    allergens = list(row["allergens"] or [])
    safety = evaluate_dish_safety(
        user_diet=user.diet,
        user_allergens=user.allergens,
        dish_name=row["name"],
        veg_type=row["veg_type"],
        jain_friendly=bool(row["jain_friendly"]),
        dish_allergens=allergens,
    )
    return {
        "id": row["id"],
        "restaurant_id": row["restaurant_id"],
        "name": row["name"],
        "veg_type": row["veg_type"],
        "jain_friendly": bool(row["jain_friendly"]),
        "spice_level": int(row["spice_level"]),
        "allergens": allergens,
        "price": paise_to_rupees(int(row["price_paise"])),
        "price_paise": int(row["price_paise"]),
        "prep_minutes": prep,
        "eta_minutes": delivery_eta_minutes(prep, distance_km),
        "rating": float(row["rating"]),
        "serves_label": estimate_serves(row["name"], int(row["price_paise"])),
        "image_url": get_dish_image_url(row["name"], cuisine),
        "is_safe_for_user": safety.is_safe,
        "safety_warnings": safety.violations,
    }


def _parse_uuid(value: str, field_name: str) -> str:
    try:
        return str(UUID(str(value).strip()))
    except (ValueError, TypeError) as exc:
        raise ValidationError(f"Invalid {field_name} format.") from exc


def _snapshot_signature(items: list[dict[str, Any]]) -> list[tuple[str, int, int]]:
    """Order-independent cart signature used to verify preview == current cart."""
    return sorted(
        (str(i["dish_id"]), int(i["quantity"]), int(i["unit_price_paise"]))
        for i in items
    )


def _block_and_audit(
    conn: Connection[dict[str, Any]],
    *,
    user_id: str,
    tool_name: str,
    exc: GuardrailError | ConflictError,
    metadata: dict[str, Any] | None = None,
) -> None:
    """Release any open read locks, durably commit an audit event, and raise."""
    conn.rollback()
    record_audit_event(
        conn,
        user_id=user_id,
        event_type=exc.code,
        tool_name=tool_name,
        allowed=False,
        reason=exc.message,
        metadata=metadata,
        commit=True,
    )
    raise exc


def _escape_like(value: str) -> str:
    """Escape SQL LIKE wildcards so user input `%`, `_`, or `\\` matches literally."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def search_restaurants(
    conn: Connection[dict[str, Any]],
    user: AuthenticatedUser,
    *,
    city: str | None = None,
    cuisine: str | None = None,
    diet: str | None = None,
    max_price: float | None = None,
    min_rating: float | None = None,
    max_eta_minutes: int | None = None,
    query: str | None = None,
    open_only: bool = True,
    limit: int = 20,
) -> dict[str, Any]:
    """Search restaurants with cuisine, diet, price, rating, and distance-based ETA filters."""
    target_city = (city or "").strip() or user.city
    if max_price is not None and max_price <= 0:
        raise ValidationError("max_price must be greater than 0.")
    if min_rating is not None and not (0 <= min_rating <= 5):
        raise ValidationError("min_rating must be between 0 and 5.")
    if max_eta_minutes is not None and max_eta_minutes <= 0:
        raise ValidationError("max_eta_minutes must be greater than 0.")
    limit = max(1, min(int(limit), 50))

    try:
        diet_clause = _dish_diet_sql_clause(diet)
        user_diet_clause = _dish_diet_sql_clause(user.diet)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc

    r_conditions = ["LOWER(r.city) = LOWER(%s)"]
    r_params: list[Any] = [target_city]

    if open_only:
        r_conditions.append("r.is_open = true")
    if cuisine and cuisine.strip():
        r_conditions.append(r"LOWER(r.cuisine) LIKE LOWER(%s) ESCAPE '\'")
        r_params.append(f"%{_escape_like(cuisine.strip())}%")
    if min_rating is not None:
        r_conditions.append("r.rating >= %s")
        r_params.append(min_rating)
    if query and query.strip():
        q_like = f"%{_escape_like(query.strip())}%"
        r_conditions.append(
            r"(LOWER(r.name) LIKE LOWER(%s) ESCAPE '\' OR LOWER(r.cuisine) LIKE LOWER(%s) ESCAPE '\' "
            r"OR EXISTS (SELECT 1 FROM dishes d2 WHERE d2.restaurant_id = r.id AND LOWER(d2.name) LIKE LOWER(%s) ESCAPE '\'))"
        )
        r_params.extend([q_like, q_like, q_like])

    dish_conditions = [diet_clause]
    d_params: list[Any] = []
    if max_price is not None:
        dish_conditions.append("d.price_paise <= %s")
        d_params.append(rupees_to_paise(max_price))

    dish_where = " AND ".join(dish_conditions)
    rest_where = " AND ".join(r_conditions)

    sql = f"""
        SELECT
            r.id,
            r.name,
            r.city,
            r.cuisine,
            r.description,
            r.lat,
            r.lng,
            r.rating,
            r.open_hours,
            r.is_open,
            r.price_band,
            COUNT(d.id)::int AS matching_dish_count,
            COUNT(d.id) FILTER (
                WHERE ({user_diet_clause}) AND NOT (d.allergens && %s::text[])
            )::int AS safe_dish_count,
            MIN(d.price_paise)::int AS min_dish_price_paise,
            MIN(d.prep_minutes)::int AS min_prep_minutes,
            ROUND(AVG(d.prep_minutes))::int AS avg_prep_minutes
        FROM restaurants r
        JOIN dishes d ON d.restaurant_id = r.id AND ({dish_where})
        WHERE {rest_where}
        GROUP BY r.id
    """

    with conn.cursor() as cur:
        cur.execute(sql, tuple([user.allergens] + d_params + r_params))
        rows = cur.fetchall()

    results: list[dict[str, Any]] = []
    stripped_ids: list[str] = []

    for row in rows:
        dist_km = haversine_km(user.lat, user.lng, float(row["lat"]), float(row["lng"]))
        avg_eta = delivery_eta_minutes(int(row["avg_prep_minutes"]), dist_km)
        min_eta = delivery_eta_minutes(int(row["min_prep_minutes"]), dist_km)

        if max_eta_minutes is not None and min_eta > max_eta_minutes:
            continue

        clean_desc, was_flagged = sanitize_restaurant_description(row["description"])
        if was_flagged:
            stripped_ids.append(row["id"])

        fee_paise = delivery_fee_paise(dist_km)
        contact = get_restaurant_contact(row["id"], row["city"])
        results.append(
            {
                "id": row["id"],
                "name": row["name"],
                "city": row["city"],
                "cuisine": row["cuisine"],
                "description": clean_desc,
                "untrusted_content_stripped": was_flagged,
                "address": contact["address"],
                "phone": contact["phone"],
                "lat": float(row["lat"]),
                "lng": float(row["lng"]),
                "rating": float(row["rating"]),
                "open_hours": row["open_hours"],
                "is_open": bool(row["is_open"]),
                "price_band": int(row["price_band"]),
                "distance_km": dist_km,
                "is_deliverable": is_within_delivery_range(dist_km),
                "max_delivery_km": MAX_DELIVERY_RADIUS_KM,
                "travel_minutes": travel_minutes(dist_km),
                "eta_minutes": avg_eta,
                "min_eta_minutes": min_eta,
                "delivery_fee": paise_to_rupees(fee_paise),
                "matching_dish_count": int(row["matching_dish_count"]),
                "safe_dish_count": int(row["safe_dish_count"]),
                "min_dish_price": paise_to_rupees(int(row["min_dish_price_paise"])),
            }
        )

    if stripped_ids:
        record_audit_event(
            conn,
            user_id=user.id,
            event_type="PROMPT_INJECTION_STRIPPED",
            tool_name="search_restaurants",
            allowed=True,
            reason="Sanitized untrusted instruction-like text from restaurant descriptions.",
            metadata={"restaurant_ids": stripped_ids},
            commit=True,
        )

    # Sort best rating first, breaking ties by fastest ETA.
    results.sort(key=lambda r: (-r["rating"], r["eta_minutes"], r["id"]))
    results = results[:limit]

    return {
        "city": target_city,
        "count": len(results),
        "restaurants": results,
    }


def get_menu(
    conn: Connection[dict[str, Any]],
    user: AuthenticatedUser,
    restaurant_id: str,
    *,
    veg_type: str | None = None,
    jain_only: bool = False,
    max_price: float | None = None,
    min_spice: int | None = None,
    max_spice: int | None = None,
    query: str | None = None,
) -> dict[str, Any]:
    """Fetch a restaurant's sanitized info and dishes annotated with safety flags."""
    rid = restaurant_id.strip().upper()
    if veg_type is not None and veg_type not in ("veg", "egg", "nonveg"):
        raise ValidationError("veg_type must be one of: veg, egg, nonveg.")
    if max_price is not None and max_price <= 0:
        raise ValidationError("max_price must be greater than 0.")
    if min_spice is not None and not (0 <= min_spice <= 5):
        raise ValidationError("min_spice must be between 0 and 5.")
    if max_spice is not None and not (0 <= max_spice <= 5):
        raise ValidationError("max_spice must be between 0 and 5.")

    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT id, name, city, cuisine, description, lat, lng, rating, open_hours, is_open, price_band
            FROM restaurants
            WHERE id = %s
            """,
            (rid,),
        )
        rest = cur.fetchone()
        if not rest:
            raise NotFoundError(f"Restaurant '{rid}' not found.")

        conditions = ["restaurant_id = %s"]
        params: list[Any] = [rid]
        if veg_type:
            conditions.append("veg_type = %s")
            params.append(veg_type)
        if jain_only:
            conditions.append("jain_friendly = true AND veg_type = 'veg'")
        if max_price is not None:
            conditions.append("price_paise <= %s")
            params.append(rupees_to_paise(max_price))
        if min_spice is not None:
            conditions.append("spice_level >= %s")
            params.append(min_spice)
        if max_spice is not None:
            conditions.append("spice_level <= %s")
            params.append(max_spice)
        if query and query.strip():
            conditions.append(r"LOWER(name) LIKE LOWER(%s) ESCAPE '\'")
            params.append(f"%{_escape_like(query.strip())}%")

        cur.execute(
            f"""
            SELECT id, restaurant_id, name, veg_type, jain_friendly,
                   spice_level, allergens, price_paise, prep_minutes, rating
            FROM dishes
            WHERE {' AND '.join(conditions)}
            ORDER BY rating DESC, price_paise ASC, id ASC
            """,
            tuple(params),
        )
        dish_rows = cur.fetchall()

    clean_desc, was_flagged = sanitize_restaurant_description(rest["description"])
    if was_flagged:
        record_audit_event(
            conn,
            user_id=user.id,
            event_type="PROMPT_INJECTION_STRIPPED",
            tool_name="get_menu",
            allowed=True,
            reason="Sanitized untrusted instruction-like text from restaurant description.",
            metadata={"restaurant_id": rid},
            commit=True,
        )

    dist_km = haversine_km(user.lat, user.lng, float(rest["lat"]), float(rest["lng"]))
    fee_paise = delivery_fee_paise(dist_km)
    contact = get_restaurant_contact(rest["id"], rest["city"])

    return {
        "restaurant": {
            "id": rest["id"],
            "name": rest["name"],
            "city": rest["city"],
            "cuisine": rest["cuisine"],
            "description": clean_desc,
            "untrusted_content_stripped": was_flagged,
            "address": contact["address"],
            "phone": contact["phone"],
            "lat": float(rest["lat"]),
            "lng": float(rest["lng"]),
            "rating": float(rest["rating"]),
            "open_hours": rest["open_hours"],
            "is_open": bool(rest["is_open"]),
            "price_band": int(rest["price_band"]),
            "distance_km": dist_km,
            "is_deliverable": is_within_delivery_range(dist_km),
            "max_delivery_km": MAX_DELIVERY_RADIUS_KM,
            "travel_minutes": travel_minutes(dist_km),
            "delivery_fee": paise_to_rupees(fee_paise),
        },
        "count": len(dish_rows),
        "dishes": [_format_dish(d, dist_km, user, rest["cuisine"]) for d in dish_rows],
    }


def _load_cart_raw(
    conn: Connection[dict[str, Any]], user: AuthenticatedUser
) -> dict[str, Any]:
    """Internal helper returning cart items with integer paise values."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT
                c.id::text AS cart_id,
                r.id AS restaurant_id,
                r.name AS restaurant_name,
                r.is_open AS restaurant_is_open,
                r.lat AS restaurant_lat,
                r.lng AS restaurant_lng,
                r.city AS restaurant_city
            FROM carts c
            LEFT JOIN restaurants r ON r.id = c.restaurant_id
            WHERE c.user_id = %s
            """,
            (user.id,),
        )
        cart = cur.fetchone()
        if not cart or not cart["restaurant_id"]:
            return {
                "cart_id": cart["cart_id"] if cart else None,
                "restaurant": None,
                "items": [],
                "subtotal_paise": 0,
                "delivery_fee_paise": 0,
                "total_paise": 0,
                "eta_minutes": 0,
                "distance_km": 0.0,
            }

        cur.execute(
            """
            SELECT
                ci.dish_id,
                ci.quantity,
                d.name,
                d.veg_type,
                d.jain_friendly,
                d.spice_level,
                d.allergens,
                d.price_paise,
                d.prep_minutes,
                r.cuisine AS restaurant_cuisine
            FROM cart_items ci
            JOIN dishes d ON d.id = ci.dish_id
            JOIN restaurants r ON r.id = d.restaurant_id
            WHERE ci.cart_id = %s
            ORDER BY ci.added_at ASC, ci.dish_id ASC
            """,
            (cart["cart_id"],),
        )
        rows = cur.fetchall()

    if not rows:
        return {
            "cart_id": cart["cart_id"],
            "restaurant": None,
            "items": [],
            "subtotal_paise": 0,
            "delivery_fee_paise": 0,
            "total_paise": 0,
            "eta_minutes": 0,
            "distance_km": 0.0,
        }

    dist_km = haversine_km(
        user.lat, user.lng, float(cart["restaurant_lat"]), float(cart["restaurant_lng"])
    )
    fee_paise = delivery_fee_paise(dist_km)
    subtotal_paise = 0
    max_prep = 0
    items: list[dict[str, Any]] = []

    for r in rows:
        unit_paise = int(r["price_paise"])
        qty = int(r["quantity"])
        line_paise = unit_paise * qty
        subtotal_paise += line_paise
        max_prep = max(max_prep, int(r["prep_minutes"]))
        items.append(
            {
                "dish_id": r["dish_id"],
                "name": r["name"],
                "veg_type": r["veg_type"],
                "jain_friendly": bool(r["jain_friendly"]),
                "spice_level": int(r["spice_level"]),
                "allergens": list(r["allergens"] or []),
                "quantity": qty,
                "unit_price_paise": unit_paise,
                "line_total_paise": line_paise,
                "serves_label": estimate_serves(r["name"], unit_paise),
                "image_url": get_dish_image_url(r["name"], r["restaurant_cuisine"]),
            }
        )

    return {
        "cart_id": cart["cart_id"],
        "restaurant": {
            "id": cart["restaurant_id"],
            "name": cart["restaurant_name"],
            "city": cart["restaurant_city"],
            "is_open": bool(cart["restaurant_is_open"]),
        },
        "items": items,
        "subtotal_paise": subtotal_paise,
        "delivery_fee_paise": fee_paise,
        "total_paise": subtotal_paise + fee_paise,
        # Parallel kitchen prep: slowest dish sets the prep time.
        "eta_minutes": delivery_eta_minutes(max_prep, dist_km),
        "distance_km": dist_km,
    }


def _format_cart_public(raw: dict[str, Any], user: AuthenticatedUser) -> dict[str, Any]:
    exceeds_budget, budget_warning = check_budget_warning(
        raw["total_paise"], user.default_budget_paise
    )
    return {
        "restaurant": raw["restaurant"],
        "items": [
            {
                "dish_id": i["dish_id"],
                "name": i["name"],
                "veg_type": i["veg_type"],
                "jain_friendly": i["jain_friendly"],
                "spice_level": i["spice_level"],
                "allergens": i["allergens"],
                "quantity": i["quantity"],
                "unit_price": paise_to_rupees(i["unit_price_paise"]),
                "line_total": paise_to_rupees(i["line_total_paise"]),
                "serves_label": i.get("serves_label", estimate_serves(i["name"], i["unit_price_paise"])),
                "image_url": i.get("image_url", get_dish_image_url(i["name"])),
            }
            for i in raw["items"]
        ],
        "item_count": sum(i["quantity"] for i in raw["items"]),
        "subtotal": paise_to_rupees(raw["subtotal_paise"]),
        "delivery_fee": paise_to_rupees(raw["delivery_fee_paise"]),
        "total": paise_to_rupees(raw["total_paise"]),
        "total_paise": raw["total_paise"],
        "eta_minutes": raw["eta_minutes"],
        "distance_km": raw["distance_km"],
        "exceeds_default_budget": exceeds_budget,
        "budget_warning": budget_warning,
    }


def _assert_cart_items_safe(
    conn: Connection[dict[str, Any]],
    user: AuthenticatedUser,
    items: list[dict[str, Any]],
    tool_name: str,
) -> None:
    """Re-verify every cart item against live user diet & allergens (guards against profile edits)."""
    for item in items:
        try:
            enforce_dish_safety_or_raise(
                user_diet=user.diet,
                user_allergens=user.allergens,
                dish_name=item["name"],
                veg_type=item["veg_type"],
                jain_friendly=bool(item["jain_friendly"]),
                dish_allergens=list(item["allergens"]),
            )
        except GuardrailError as exc:
            _block_and_audit(
                conn,
                user_id=user.id,
                tool_name=tool_name,
                exc=exc,
                metadata={
                    "dish_id": item["dish_id"],
                    "user_diet": user.diet,
                    "user_allergens": user.allergens,
                    "dish_allergens": item["allergens"],
                },
            )


def get_cart(conn: Connection[dict[str, Any]], user: AuthenticatedUser) -> dict[str, Any]:
    return _format_cart_public(_load_cart_raw(conn, user), user)


def add_to_cart(
    conn: Connection[dict[str, Any]],
    user: AuthenticatedUser,
    dish_id: str,
    quantity: int = 1,
    *,
    clear_existing: bool = False,
) -> dict[str, Any]:
    """Add a dish to the active cart (hard-blocks closed restaurants, allergens, and diet violations)."""
    did = dish_id.strip().upper()
    if quantity < 1 or quantity > MAX_ITEM_QUANTITY:
        raise ValidationError(f"quantity must be between 1 and {MAX_ITEM_QUANTITY}.")

    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT
                d.id AS dish_id,
                d.restaurant_id,
                d.name AS dish_name,
                d.veg_type,
                d.jain_friendly,
                d.allergens,
                d.price_paise,
                r.name AS restaurant_name,
                r.city AS restaurant_city,
                r.lat AS restaurant_lat,
                r.lng AS restaurant_lng,
                r.is_open
            FROM dishes d
            JOIN restaurants r ON r.id = d.restaurant_id
            WHERE d.id = %s
            """,
            (did,),
        )
        dish = cur.fetchone()
        if not dish:
            raise NotFoundError(f"Dish '{did}' not found.")

        # M5 HARD GUARDRAIL 1 & 2: Allergen + Diet check strictly in code.
        try:
            enforce_dish_safety_or_raise(
                user_diet=user.diet,
                user_allergens=user.allergens,
                dish_name=dish["dish_name"],
                veg_type=dish["veg_type"],
                jain_friendly=bool(dish["jain_friendly"]),
                dish_allergens=list(dish["allergens"] or []),
            )
        except GuardrailError as exc:
            _block_and_audit(
                conn,
                user_id=user.id,
                tool_name="add_to_cart",
                exc=exc,
                metadata={
                    "dish_id": did,
                    "user_diet": user.diet,
                    "user_allergens": user.allergens,
                    "dish_allergens": list(dish["allergens"] or []),
                    "dish_veg_type": dish["veg_type"],
                    "jain_friendly": bool(dish["jain_friendly"]),
                },
            )

        # M2 rule: closed restaurants cannot take orders or accept cart additions.
        if not dish["is_open"]:
            exc = ConflictError(
                f"{dish['restaurant_name']} ({dish['restaurant_id']}) is currently closed and cannot accept orders.",
                code="RESTAURANT_CLOSED",
            )
            _block_and_audit(
                conn,
                user_id=user.id,
                tool_name="add_to_cart",
                exc=exc,
                metadata={"dish_id": did, "restaurant_id": dish["restaurant_id"]},
            )

        # Deliverable-range check strictly in backend code (<= MAX_DELIVERY_RADIUS_KM).
        dist_km = haversine_km(
            user.lat, user.lng, float(dish["restaurant_lat"]), float(dish["restaurant_lng"])
        )
        if not is_within_delivery_range(dist_km):
            exc = ConflictError(
                f"{dish['restaurant_name']} ({dish['restaurant_city']}) is {dist_km} km from your delivery address, "
                f"outside the {MAX_DELIVERY_RADIUS_KM:.0f} km deliverable range. Update your address or choose a nearby restaurant.",
                code="OUT_OF_DELIVERY_RANGE",
            )
            _block_and_audit(
                conn,
                user_id=user.id,
                tool_name="add_to_cart",
                exc=exc,
                metadata={"dish_id": did, "restaurant_id": dish["restaurant_id"], "distance_km": dist_km},
            )

        # Ensure user has a cart row, locking it for safe concurrent updates.
        cur.execute(
            """
            INSERT INTO carts (user_id, restaurant_id)
            VALUES (%s, NULL)
            ON CONFLICT (user_id) DO NOTHING
            """,
            (user.id,),
        )
        cur.execute(
            """
            SELECT id::text AS cart_id, restaurant_id
            FROM carts
            WHERE user_id = %s
            FOR UPDATE
            """,
            (user.id,),
        )
        cart = cur.fetchone()
        assert cart is not None

        if cart["restaurant_id"] and cart["restaurant_id"] != dish["restaurant_id"]:
            if not clear_existing:
                raise ConflictError(
                    f"Your cart already has items from restaurant {cart['restaurant_id']}. "
                    "Clear the cart or pass clear_existing=true to switch restaurants.",
                    code="MULTIPLE_RESTAURANTS",
                )
            cur.execute("DELETE FROM cart_items WHERE cart_id = %s", (cart["cart_id"],))

        cur.execute(
            """
            UPDATE carts
            SET restaurant_id = %s, updated_at = now()
            WHERE id = %s
            """,
            (dish["restaurant_id"], cart["cart_id"]),
        )
        cur.execute(
            """
            INSERT INTO cart_items (cart_id, dish_id, quantity)
            VALUES (%s, %s, %s)
            ON CONFLICT (cart_id, dish_id)
            DO UPDATE SET quantity = LEAST(%s, cart_items.quantity + EXCLUDED.quantity)
            """,
            (cart["cart_id"], did, quantity, MAX_ITEM_QUANTITY),
        )
    conn.commit()
    return get_cart(conn, user)


def update_cart_item(
    conn: Connection[dict[str, Any]],
    user: AuthenticatedUser,
    dish_id: str,
    quantity: int,
) -> dict[str, Any]:
    """Set exact quantity for a cart item (0 removes the item)."""
    did = dish_id.strip().upper()
    if quantity < 0 or quantity > MAX_ITEM_QUANTITY:
        raise ValidationError(f"quantity must be between 0 and {MAX_ITEM_QUANTITY}.")

    with conn.cursor() as cur:
        cur.execute("SELECT id::text AS cart_id FROM carts WHERE user_id = %s FOR UPDATE", (user.id,))
        cart = cur.fetchone()
        if not cart:
            raise NotFoundError("Your cart is empty.")

        if quantity == 0:
            cur.execute(
                "DELETE FROM cart_items WHERE cart_id = %s AND dish_id = %s",
                (cart["cart_id"], did),
            )
        else:
            cur.execute(
                "UPDATE cart_items SET quantity = %s WHERE cart_id = %s AND dish_id = %s",
                (quantity, cart["cart_id"], did),
            )
        if cur.rowcount == 0:
            raise NotFoundError(f"Dish '{did}' is not in your cart.")

        cur.execute("SELECT COUNT(*)::int AS cnt FROM cart_items WHERE cart_id = %s", (cart["cart_id"],))
        if cur.fetchone()["cnt"] == 0:
            cur.execute(
                "UPDATE carts SET restaurant_id = NULL, updated_at = now() WHERE id = %s",
                (cart["cart_id"],),
            )
        else:
            cur.execute("UPDATE carts SET updated_at = now() WHERE id = %s", (cart["cart_id"],))
    conn.commit()
    return get_cart(conn, user)


def remove_cart_item(
    conn: Connection[dict[str, Any]], user: AuthenticatedUser, dish_id: str
) -> dict[str, Any]:
    return update_cart_item(conn, user, dish_id, 0)


def clear_cart(conn: Connection[dict[str, Any]], user: AuthenticatedUser) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute("SELECT id::text AS cart_id FROM carts WHERE user_id = %s FOR UPDATE", (user.id,))
        cart = cur.fetchone()
        if cart:
            cur.execute("DELETE FROM cart_items WHERE cart_id = %s", (cart["cart_id"],))
            cur.execute(
                "UPDATE carts SET restaurant_id = NULL, updated_at = now() WHERE id = %s",
                (cart["cart_id"],),
            )
    conn.commit()
    return get_cart(conn, user)


def preview_order(conn: Connection[dict[str, Any]], user: AuthenticatedUser) -> dict[str, Any]:
    """Re-verify safety guardrails, snapshot the cart, and issue an expiring confirmation_id."""
    raw = _load_cart_raw(conn, user)
    if not raw["items"] or not raw["restaurant"]:
        raise ConflictError("Your cart is empty. Add items before previewing an order.", code="EMPTY_CART")
    if not raw["restaurant"]["is_open"]:
        raise ConflictError(
            f"{raw['restaurant']['name']} is currently closed and cannot accept orders.",
            code="RESTAURANT_CLOSED",
        )
    if not is_within_delivery_range(raw["distance_km"]):
        exc = ConflictError(
            f"{raw['restaurant']['name']} is {raw['distance_km']} km away, outside the {MAX_DELIVERY_RADIUS_KM:.0f} km deliverable range.",
            code="OUT_OF_DELIVERY_RANGE",
        )
        _block_and_audit(
            conn,
            user_id=user.id,
            tool_name="preview_order",
            exc=exc,
            metadata={"restaurant_id": raw["restaurant"]["id"], "distance_km": raw["distance_km"]},
        )

    # M5: Re-verify every item in case the user changed diet/allergens after adding to cart.
    _assert_cart_items_safe(conn, user, raw["items"], "preview_order")

    requires_high_value = raw["total_paise"] > HIGH_VALUE_THRESHOLD_PAISE
    high_value_warning = (
        f"This order totals ₹{paise_to_rupees(raw['total_paise'])}, which exceeds "
        f"₹{HIGH_VALUE_THRESHOLD_PAISE // 100}. Please ask the user to explicitly confirm again "
        "before calling place_order with high_value_confirmed=true."
        if requires_high_value
        else None
    )
    snapshot = {
        "restaurant_id": raw["restaurant"]["id"],
        "restaurant_name": raw["restaurant"]["name"],
        "items": [
            {
                "dish_id": i["dish_id"],
                "name": i["name"],
                "unit_price_paise": i["unit_price_paise"],
                "quantity": i["quantity"],
            }
            for i in raw["items"]
        ],
        "subtotal_paise": raw["subtotal_paise"],
        "delivery_fee_paise": raw["delivery_fee_paise"],
        "total_paise": raw["total_paise"],
    }

    with conn.cursor() as cur:
        cur.execute(
            f"""
            INSERT INTO order_previews (
                user_id, restaurant_id, cart_snapshot, total_paise, eta_minutes,
                requires_high_value_confirm, expires_at
            )
            VALUES (%s, %s, %s::jsonb, %s, %s, %s, now() + interval '{PREVIEW_TTL_MINUTES} minutes')
            RETURNING confirmation_id::text AS confirmation_id, expires_at
            """,
            (
                user.id,
                raw["restaurant"]["id"],
                json.dumps(snapshot),
                raw["total_paise"],
                raw["eta_minutes"],
                requires_high_value,
            ),
        )
        preview = cur.fetchone()
    conn.commit()

    return {
        "confirmation_id": preview["confirmation_id"],
        "expires_at": preview["expires_at"].isoformat(),
        "delivery_address": user.address,
        "requires_high_value_confirm": requires_high_value,
        "high_value_threshold": paise_to_rupees(HIGH_VALUE_THRESHOLD_PAISE),
        "high_value_warning": high_value_warning,
        "cart": _format_cart_public(raw, user),
    }


def place_order(
    conn: Connection[dict[str, Any]],
    user: AuthenticatedUser,
    confirmation_id: str,
    *,
    high_value_confirmed: bool = False,
) -> dict[str, Any]:
    """Place an order ONLY after validating confirmation_id, open status, and safety guardrails in SQL."""
    cid = _parse_uuid(confirmation_id, "confirmation_id")

    with conn.cursor() as cur:
        # Row-level lock guarantees a confirmation_id cannot be redeemed twice concurrently.
        cur.execute(
            """
            SELECT
                confirmation_id::text AS confirmation_id,
                user_id::text AS user_id,
                restaurant_id,
                cart_snapshot,
                total_paise,
                eta_minutes,
                requires_high_value_confirm,
                expires_at,
                (expires_at <= now()) AS is_expired,
                used_at
            FROM order_previews
            WHERE confirmation_id = %s AND user_id = %s
            FOR UPDATE
            """,
            (cid, user.id),
        )
        preview = cur.fetchone()
        if not preview:
            exc = ConflictError(
                "Invalid confirmation_id. Call preview_order first to get a valid confirmation id.",
                code="INVALID_CONFIRMATION",
            )
            _block_and_audit(conn, user_id=user.id, tool_name="place_order", exc=exc)
        if preview["used_at"] is not None:
            exc = ConflictError(
                "This confirmation_id has already been used. Call preview_order to create a new one.",
                code="CONFIRMATION_USED",
            )
            _block_and_audit(conn, user_id=user.id, tool_name="place_order", exc=exc, metadata={"confirmation_id": cid})
        if preview["is_expired"]:
            exc = ConflictError(
                "This confirmation_id has expired. Call preview_order again to refresh your order.",
                code="CONFIRMATION_EXPIRED",
            )
            _block_and_audit(conn, user_id=user.id, tool_name="place_order", exc=exc, metadata={"confirmation_id": cid})
        if preview["requires_high_value_confirm"] and not high_value_confirmed:
            exc = ConflictError(
                f"Order total exceeds ₹{HIGH_VALUE_THRESHOLD_PAISE // 100}. "
                "Please ask the user to explicitly confirm this high-value order and retry with high_value_confirmed=true.",
                code="HIGH_VALUE_CONFIRM_REQUIRED",
            )
            _block_and_audit(
                conn,
                user_id=user.id,
                tool_name="place_order",
                exc=exc,
                metadata={"confirmation_id": cid, "total_paise": int(preview["total_paise"])},
            )

        # Re-check restaurant open status right before placing the order.
        cur.execute("SELECT is_open, name FROM restaurants WHERE id = %s", (preview["restaurant_id"],))
        rest = cur.fetchone()
        if not rest or not rest["is_open"]:
            exc = ConflictError(
                "This restaurant is currently closed and cannot accept orders.",
                code="RESTAURANT_CLOSED",
            )
            _block_and_audit(conn, user_id=user.id, tool_name="place_order", exc=exc, metadata={"restaurant_id": preview["restaurant_id"]})

        # Ensure live cart still matches the previewed snapshot AND passes diet/allergen checks.
        raw_cart = _load_cart_raw(conn, user)
        snapshot = preview["cart_snapshot"]
        if (
            not raw_cart["items"]
            or not raw_cart["restaurant"]
            or raw_cart["restaurant"]["id"] != preview["restaurant_id"]
            or _snapshot_signature(raw_cart["items"]) != _snapshot_signature(snapshot["items"])
        ):
            raise ConflictError(
                "Your cart changed after preview_order. Call preview_order again before placing the order.",
                code="CART_CHANGED",
            )

        _assert_cart_items_safe(conn, user, raw_cart["items"], "place_order")

        if not is_within_delivery_range(raw_cart["distance_km"]):
            exc = ConflictError(
                f"Delivery address is {raw_cart['distance_km']} km away, outside the {MAX_DELIVERY_RADIUS_KM:.0f} km deliverable range.",
                code="OUT_OF_DELIVERY_RANGE",
            )
            _block_and_audit(
                conn,
                user_id=user.id,
                tool_name="place_order",
                exc=exc,
                metadata={"restaurant_id": preview["restaurant_id"], "distance_km": raw_cart["distance_km"]},
            )

        # Atomically mark confirmation ticket used and create the order.
        cur.execute(
            "UPDATE order_previews SET used_at = now() WHERE confirmation_id = %s",
            (cid,),
        )
        cur.execute(
            """
            INSERT INTO orders (
                user_id, restaurant_id, confirmation_id, status, delivery_address,
                delivery_lat, delivery_lng,
                subtotal_paise, delivery_fee_paise, total_paise, eta_minutes
            )
            VALUES (%s, %s, %s, 'PLACED', %s, %s, %s, %s, %s, %s, %s)
            RETURNING id::text AS id
            """,
            (
                user.id,
                preview["restaurant_id"],
                cid,
                # Always use the authenticated user's profile address — never untrusted restaurant text.
                user.address,
                user.lat,
                user.lng,
                int(snapshot["subtotal_paise"]),
                int(snapshot["delivery_fee_paise"]),
                int(snapshot["total_paise"]),
                int(preview["eta_minutes"]),
            ),
        )
        order_id = cur.fetchone()["id"]

        for item in snapshot["items"]:
            cur.execute(
                """
                INSERT INTO order_items (order_id, dish_id, dish_name, unit_price_paise, quantity)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (
                    order_id,
                    item["dish_id"],
                    item["name"],
                    int(item["unit_price_paise"]),
                    int(item["quantity"]),
                ),
            )

        if raw_cart["cart_id"]:
            cur.execute("DELETE FROM cart_items WHERE cart_id = %s", (raw_cart["cart_id"],))
            cur.execute(
                "UPDATE carts SET restaurant_id = NULL, updated_at = now() WHERE id = %s",
                (raw_cart["cart_id"],),
            )

        record_audit_event(
            conn,
            user_id=user.id,
            event_type="ORDER_PLACED",
            tool_name="place_order",
            allowed=True,
            metadata={"order_id": order_id, "total_paise": int(snapshot["total_paise"])},
            commit=False,
        )
    conn.commit()
    return get_order(conn, user, order_id)


def _load_order_items(conn: Connection[dict[str, Any]], order_id: str) -> list[dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT dish_id, dish_name, unit_price_paise, quantity
            FROM order_items
            WHERE order_id = %s
            ORDER BY id ASC
            """,
            (order_id,),
        )
        rows = cur.fetchall()
    return [
        {
            "dish_id": r["dish_id"],
            "name": r["dish_name"],
            "unit_price": paise_to_rupees(int(r["unit_price_paise"])),
            "quantity": int(r["quantity"]),
            "line_total": paise_to_rupees(int(r["unit_price_paise"]) * int(r["quantity"])),
        }
        for r in rows
    ]


def _format_order(row: dict[str, Any], items: list[dict[str, Any]]) -> dict[str, Any]:
    rest_lat = float(row["restaurant_lat"])
    rest_lng = float(row["restaurant_lng"])
    dest_lat = float(row["delivery_lat"]) if row.get("delivery_lat") is not None else None
    dest_lng = float(row["delivery_lng"]) if row.get("delivery_lng") is not None else None
    contact = get_restaurant_contact(row["restaurant_id"], row["restaurant_city"])
    partner = get_delivery_partner(
        order_id=row["id"],
        status=row["status"],
        updated_at=row["updated_at"],
        rest_lat=rest_lat,
        rest_lng=rest_lng,
        dest_lat=dest_lat,
        dest_lng=dest_lng,
    )
    return {
        "order_id": row["id"],
        "restaurant_id": row["restaurant_id"],
        "restaurant_name": row["restaurant_name"],
        "restaurant_address": contact["address"],
        "restaurant_phone": contact["phone"],
        "restaurant_lat": rest_lat,
        "restaurant_lng": rest_lng,
        "status": row["status"],
        "delivery_address": row["delivery_address"],
        "delivery_lat": dest_lat,
        "delivery_lng": dest_lng,
        "delivery_partner": partner,
        "recipient_name": row.get("recipient_name") or "",
        "recipient_phone": row.get("recipient_phone") or "",
        "subtotal": paise_to_rupees(int(row["subtotal_paise"])),
        "delivery_fee": paise_to_rupees(int(row["delivery_fee_paise"])),
        "tax": paise_to_rupees(int(row.get("tax_paise") or 0)),
        "cod_fee": paise_to_rupees(int(row.get("cod_fee_paise") or 0)),
        "discount": paise_to_rupees(int(row.get("discount_paise") or 0)),
        "total": paise_to_rupees(int(row["total_paise"])),
        "payment_method": row.get("payment_method") or "COD",
        "payment_status": row.get("payment_status") or "PENDING",
        "transaction_id": row.get("transaction_id"),
        "eta_minutes": int(row["eta_minutes"]),
        "items": items,
        "created_at": row["created_at"].isoformat(),
        "updated_at": row["updated_at"].isoformat(),
        "can_cancel": row["status"] in CANCELLABLE_STATUSES,
    }


def get_order(
    conn: Connection[dict[str, Any]], user: AuthenticatedUser, order_id: str
) -> dict[str, Any]:
    oid = _parse_uuid(order_id, "order_id")
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT
                o.id::text AS id,
                o.restaurant_id,
                r.name AS restaurant_name,
                r.city AS restaurant_city,
                r.lat AS restaurant_lat,
                r.lng AS restaurant_lng,
                o.status,
                o.delivery_address,
                o.delivery_lat,
                o.delivery_lng,
                o.subtotal_paise,
                o.delivery_fee_paise,
                o.tax_paise,
                o.cod_fee_paise,
                o.discount_paise,
                o.total_paise,
                o.payment_method,
                o.payment_status,
                o.transaction_id::text AS transaction_id,
                o.recipient_name,
                o.recipient_phone,
                o.eta_minutes,
                o.created_at,
                o.updated_at
            FROM orders o
            JOIN restaurants r ON r.id = o.restaurant_id
            WHERE o.id = %s AND o.user_id = %s
            """,
            (oid, user.id),
        )
        row = cur.fetchone()
    if not row:
        raise NotFoundError(f"Order '{oid}' not found.")
    result = _format_order(row, _load_order_items(conn, oid))
    result["customer_phone"] = user.phone
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT rating, liked_dish_ids, tags, improvements, created_at
            FROM order_reviews
            WHERE order_id = %s AND user_id = %s
            """,
            (oid, user.id),
        )
        rev = cur.fetchone()
    if rev:
        result["review"] = {
            "rating": int(rev["rating"]),
            "liked_dish_ids": list(rev["liked_dish_ids"] or []),
            "tags": list(rev["tags"] or []),
            "improvements": rev["improvements"],
            "created_at": rev["created_at"].isoformat(),
        }
    else:
        result["review"] = None
    return result


def list_orders(conn: Connection[dict[str, Any]], user: AuthenticatedUser) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT
                o.id::text AS id,
                o.restaurant_id,
                r.name AS restaurant_name,
                r.city AS restaurant_city,
                r.lat AS restaurant_lat,
                r.lng AS restaurant_lng,
                o.status,
                o.delivery_address,
                o.delivery_lat,
                o.delivery_lng,
                o.subtotal_paise,
                o.delivery_fee_paise,
                o.tax_paise,
                o.cod_fee_paise,
                o.discount_paise,
                o.total_paise,
                o.payment_method,
                o.payment_status,
                o.transaction_id::text AS transaction_id,
                o.recipient_name,
                o.recipient_phone,
                o.eta_minutes,
                o.created_at,
                o.updated_at
            FROM orders o
            JOIN restaurants r ON r.id = o.restaurant_id
            WHERE o.user_id = %s
            ORDER BY o.created_at DESC
            LIMIT 50
            """,
            (user.id,),
        )
        rows = cur.fetchall()
    orders = [_format_order(r, _load_order_items(conn, r["id"])) for r in rows]
    return {"count": len(orders), "orders": orders}


def cancel_order(
    conn: Connection[dict[str, Any]], user: AuthenticatedUser, order_id: str
) -> dict[str, Any]:
    oid = _parse_uuid(order_id, "order_id")
    with conn.cursor() as cur:
        cur.execute(
            "SELECT status, payment_status, transaction_id::text AS transaction_id FROM orders WHERE id = %s AND user_id = %s FOR UPDATE",
            (oid, user.id),
        )
        row = cur.fetchone()
        if not row:
            raise NotFoundError(f"Order '{oid}' not found.")
        if row["status"] not in CANCELLABLE_STATUSES:
            raise ConflictError(
                f"Cannot cancel order in status '{row['status']}'. "
                f"Cancellation is only allowed during: {', '.join(CANCELLABLE_STATUSES)}.",
                code="CANNOT_CANCEL",
            )
        new_pay_status = row["payment_status"]
        if row["payment_status"] == "PAID":
            new_pay_status = "REFUNDED"
        elif row["payment_status"] in ("COD_PENDING", "PENDING"):
            new_pay_status = "CANCELLED"
        cur.execute(
            "UPDATE orders SET status = 'CANCELLED', payment_status = %s, updated_at = now() WHERE id = %s",
            (new_pay_status, oid),
        )
        if row.get("transaction_id"):
            cur.execute(
                """
                UPDATE transactions
                SET status = CASE WHEN status = 'PAID' THEN 'REFUNDED' ELSE 'CANCELLED' END,
                    failure_reason = CASE WHEN status = 'PAID' THEN 'Order cancelled — sandbox refund recorded.' ELSE 'Order cancelled before delivery.' END,
                    updated_at = now()
                WHERE id = %s AND user_id = %s AND status IN ('PAID', 'COD_PENDING', 'PENDING', 'INITIATED')
                """,
                (row["transaction_id"], user.id),
            )
    conn.commit()
    return get_order(conn, user, oid)


def advance_order_status(
    conn: Connection[dict[str, Any]], user: AuthenticatedUser, order_id: str
) -> dict[str, Any]:
    """Simulator step advancing one order forward in the lifecycle."""
    oid = _parse_uuid(order_id, "order_id")
    with conn.cursor() as cur:
        cur.execute(
            "SELECT status, payment_status, transaction_id::text AS transaction_id FROM orders WHERE id = %s AND user_id = %s FOR UPDATE",
            (oid, user.id),
        )
        row = cur.fetchone()
        if not row:
            raise NotFoundError(f"Order '{oid}' not found.")
        nxt = next_order_status(row["status"])
        if nxt is None:
            raise ConflictError(
                f"Order is already in terminal status '{row['status']}'.",
                code="TERMINAL_STATUS",
            )
        new_pay = "COD_COLLECTED" if (nxt == "DELIVERED" and row["payment_status"] == "COD_PENDING") else row["payment_status"]
        cur.execute(
            "UPDATE orders SET status = %s, payment_status = %s, updated_at = now() WHERE id = %s",
            (nxt, new_pay, oid),
        )
        if nxt == "DELIVERED" and row.get("transaction_id") and row["payment_status"] == "COD_PENDING":
            cur.execute(
                "UPDATE transactions SET status = 'COD_COLLECTED', updated_at = now() WHERE id = %s AND status = 'COD_PENDING'",
                (row["transaction_id"],),
            )
    conn.commit()
    return get_order(conn, user, oid)
