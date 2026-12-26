"""Group Order service layer (Bonus): shareable link, per-member & party caps, split/host pay."""

from __future__ import annotations

import json
import secrets
from typing import Any
from uuid import UUID

from psycopg import Connection

from app.auth.dependencies import AuthenticatedUser
from app.auth.normalizers import (
    normalize_allergens,
    normalize_diet,
    paise_to_rupees,
    rupees_to_paise,
)
from app.services import commerce
from app.services.errors import ConflictError, NotFoundError, ValidationError
from app.services.eta import delivery_eta_minutes, delivery_fee_paise, haversine_km
from app.services.guardrails import (
    enforce_dish_safety_or_raise,
    evaluate_dish_safety,
    sanitize_restaurant_description,
)
from app.services.location import (
    MAX_DELIVERY_RADIUS_KM,
    get_restaurant_contact,
    is_within_delivery_range,
)
from app.services.dish_meta import estimate_serves, get_dish_image_url


def _is_uuid(val: str) -> bool:
    try:
        UUID(str(val).strip())
        return True
    except (ValueError, TypeError):
        return False


def _generate_share_code() -> str:
    return f"GRP-{secrets.token_hex(3).upper()}"


def create_group_order(
    conn: Connection[dict[str, Any]],
    host: AuthenticatedUser,
    *,
    restaurant_id: str,
    title: str | None = None,
    payment_mode: str | None = None,
    party_budget: float | None = None,
    member_budget: float | None = None,
    max_items_per_member: int | None = None,
    saved_group_id: str | None = None,
) -> dict[str, Any]:
    from app.services.profile_hub import get_saved_group_for_user

    saved_group = get_saved_group_for_user(conn, host.id, saved_group_id) if saved_group_id else None
    effective_title = ((title or "").strip() or (saved_group["name"] if saved_group else "Group Order"))[:80]
    effective_mode = ((payment_mode or "").strip() or (saved_group["default_payment_mode"] if saved_group else "INDIVIDUAL_PAYS")).upper()
    effective_party = party_budget if party_budget is not None else (saved_group["default_party_budget"] if saved_group else None)
    effective_member = member_budget if member_budget is not None else (saved_group["default_member_budget"] if saved_group else None)
    effective_max = max_items_per_member if max_items_per_member is not None else (saved_group["default_max_items"] if saved_group else None)

    rid = restaurant_id.strip().upper()
    mode = effective_mode
    if mode not in ("HOST_PAYS", "INDIVIDUAL_PAYS"):
        raise ValidationError("payment_mode must be HOST_PAYS or INDIVIDUAL_PAYS.")
    if effective_party is not None and effective_party <= 0:
        raise ValidationError("party_budget must be greater than 0.")
    if effective_member is not None and effective_member <= 0:
        raise ValidationError("member_budget must be greater than 0.")
    if effective_max is not None and effective_max < 1:
        raise ValidationError("max_items_per_member must be at least 1.")

    with conn.cursor() as cur:
        cur.execute(
            "SELECT id, name, city, lat, lng, is_open FROM restaurants WHERE id = %s",
            (rid,),
        )
        rest = cur.fetchone()
        if not rest:
            raise NotFoundError(f"Restaurant '{rid}' not found.")
        if not rest["is_open"]:
            raise ConflictError(f"{rest['name']} is currently closed.", code="RESTAURANT_CLOSED")

        dist_km = haversine_km(host.lat, host.lng, float(rest["lat"]), float(rest["lng"]))
        if not is_within_delivery_range(dist_km):
            raise ConflictError(
                f"{rest['name']} is {dist_km} km away, outside the {MAX_DELIVERY_RADIUS_KM:.0f} km deliverable range.",
                code="OUT_OF_DELIVERY_RANGE",
            )

        share_code = _generate_share_code()
        cur.execute(
            """
            INSERT INTO group_orders (
                share_code, host_user_id, restaurant_id, title, payment_mode,
                party_budget_paise, member_budget_paise, max_items_per_member
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING id::text AS id, share_code
            """,
            (
                share_code,
                host.id,
                rid,
                effective_title,
                mode,
                rupees_to_paise(effective_party) if effective_party is not None else None,
                rupees_to_paise(effective_member) if effective_member is not None else None,
                effective_max,
            ),
        )
        created = cur.fetchone()
        created_id = created["id"]
        created_code = created["share_code"]

        # Pre-populate members when launched from a reusable saved group!
        if saved_group:
            for mem in saved_group["members"]:
                cur.execute(
                    """
                    INSERT INTO group_order_members (group_order_id, member_name, diet, allergens)
                    VALUES (%s, %s, %s, %s)
                    """,
                    (created_id, mem["member_name"], mem["diet"], mem["allergens"]),
                )
    conn.commit()
    return get_group_order_view(conn, created_code)


def get_group_order_view(
    conn: Connection[dict[str, Any]],
    share_code: str,
    *,
    viewer_member_id: str | None = None,
) -> dict[str, Any]:
    """Public share-link view (never leaks host email or credentials)."""
    code = share_code.strip().upper()
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT
                g.id::text AS id,
                g.share_code,
                g.host_user_id::text AS host_user_id,
                g.restaurant_id,
                g.title,
                g.payment_mode,
                g.party_budget_paise,
                g.member_budget_paise,
                g.max_items_per_member,
                g.status,
                g.placed_order_id::text AS placed_order_id,
                g.created_at,
                r.name AS restaurant_name,
                r.city AS restaurant_city,
                r.cuisine AS restaurant_cuisine,
                r.description AS restaurant_description,
                r.lat AS restaurant_lat,
                r.lng AS restaurant_lng,
                r.is_open AS restaurant_is_open,
                r.rating AS restaurant_rating,
                p.lat AS host_lat,
                p.lng AS host_lng,
                p.address AS host_address
            FROM group_orders g
            JOIN restaurants r ON r.id = g.restaurant_id
            JOIN user_profiles p ON p.user_id = g.host_user_id
            WHERE g.share_code = %s
            """,
            (code,),
        )
        grp = cur.fetchone()
        if not grp:
            raise NotFoundError(f"Group order '{code}' not found.")

        cur.execute(
            """
            SELECT id::text AS id, member_name, diet, allergens, is_paid, joined_at
            FROM group_order_members
            WHERE group_order_id = %s
            ORDER BY joined_at ASC
            """,
            (grp["id"],),
        )
        members_rows = cur.fetchall()

        cur.execute(
            """
            SELECT member_id::text AS member_id, dish_id, dish_name, unit_price_paise, quantity
            FROM group_order_items
            WHERE group_order_id = %s
            ORDER BY added_at ASC
            """,
            (grp["id"],),
        )
        item_rows = cur.fetchall()

        cur.execute(
            """
            SELECT id, name, veg_type, jain_friendly, spice_level, allergens, price_paise, prep_minutes, rating
            FROM dishes
            WHERE restaurant_id = %s
            ORDER BY rating DESC, price_paise ASC, id ASC
            """,
            (grp["restaurant_id"],),
        )
        dish_rows = cur.fetchall()

    items_by_member: dict[str, list[dict[str, Any]]] = {}
    subtotal_paise = 0
    for it in item_rows:
        line_paise = int(it["unit_price_paise"]) * int(it["quantity"])
        subtotal_paise += line_paise
        items_by_member.setdefault(it["member_id"], []).append(
            {
                "dish_id": it["dish_id"],
                "name": it["dish_name"],
                "unit_price": paise_to_rupees(int(it["unit_price_paise"])),
                "quantity": int(it["quantity"]),
                "line_total": paise_to_rupees(line_paise),
                "line_total_paise": line_paise,
            }
        )

    dist_km = haversine_km(
        float(grp["host_lat"]),
        float(grp["host_lng"]),
        float(grp["restaurant_lat"]),
        float(grp["restaurant_lng"]),
    )
    fee_paise = delivery_fee_paise(dist_km) if subtotal_paise > 0 else 0

    active_member_ids = [m["id"] for m in members_rows if items_by_member.get(m["id"])]
    split_fee_each = (
        fee_paise // len(active_member_ids) if active_member_ids and grp["payment_mode"] == "INDIVIDUAL_PAYS" else 0
    )
    fee_remainder = (
        fee_paise - split_fee_each * len(active_member_ids)
        if active_member_ids and grp["payment_mode"] == "INDIVIDUAL_PAYS"
        else 0
    )

    members_out: list[dict[str, Any]] = []
    viewer_profile: dict[str, Any] | None = None
    rem_assigned = False

    for m in members_rows:
        m_items = items_by_member.get(m["id"], [])
        m_sub_paise = sum(i["line_total_paise"] for i in m_items)
        m_qty = sum(i["quantity"] for i in m_items)
        m_fee_paise = 0
        if m_items and grp["payment_mode"] == "INDIVIDUAL_PAYS":
            m_fee_paise = split_fee_each + (fee_remainder if not rem_assigned else 0)
            rem_assigned = True
        m_share_paise = m_sub_paise + m_fee_paise if grp["payment_mode"] == "INDIVIDUAL_PAYS" else 0
        mem_budget = grp["member_budget_paise"]
        member_obj = {
            "member_id": m["id"],
            "name": m["member_name"],
            "diet": m["diet"],
            "allergens": list(m["allergens"] or []),
            "is_paid": bool(m["is_paid"]),
            "item_count": m_qty,
            "subtotal": paise_to_rupees(m_sub_paise),
            "delivery_fee_share": paise_to_rupees(m_fee_paise),
            "amount_due": paise_to_rupees(m_share_paise),
            "budget_remaining": paise_to_rupees(max(0, mem_budget - m_sub_paise))
            if mem_budget is not None
            else None,
            "items": m_items,
        }
        members_out.append(member_obj)
        if viewer_member_id and m["id"] == viewer_member_id:
            viewer_profile = member_obj

    clean_desc, _ = sanitize_restaurant_description(grp["restaurant_description"])
    contact = get_restaurant_contact(grp["restaurant_id"], grp["restaurant_city"])
    party_budget = grp["party_budget_paise"]

    menu_out: list[dict[str, Any]] = []
    for d in dish_rows:
        allergens = list(d["allergens"] or [])
        if viewer_profile:
            safety = evaluate_dish_safety(
                user_diet=viewer_profile["diet"],
                user_allergens=viewer_profile["allergens"],
                dish_name=d["name"],
                veg_type=d["veg_type"],
                jain_friendly=bool(d["jain_friendly"]),
                dish_allergens=allergens,
            )
            is_safe = safety.is_safe
            warnings = safety.violations
        else:
            is_safe = True
            warnings = []
        menu_out.append(
            {
                "id": d["id"],
                "name": d["name"],
                "veg_type": d["veg_type"],
                "jain_friendly": bool(d["jain_friendly"]),
                "spice_level": int(d["spice_level"]),
                "allergens": allergens,
                "price": paise_to_rupees(int(d["price_paise"])),
                "rating": float(d["rating"]),
                "serves_label": estimate_serves(d["name"], int(d["price_paise"])),
                "image_url": get_dish_image_url(d["name"], grp["restaurant_cuisine"]),
                "is_safe_for_member": is_safe,
                "safety_warnings": warnings,
            }
        )

    return {
        "share_code": grp["share_code"],
        "share_path": f"/group/{grp['share_code']}",
        "title": grp["title"],
        "status": grp["status"],
        "payment_mode": grp["payment_mode"],
        "placed_order_id": grp["placed_order_id"],
        "rules": {
            "party_budget": paise_to_rupees(party_budget),
            "party_budget_remaining": paise_to_rupees(max(0, party_budget - subtotal_paise))
            if party_budget is not None
            else None,
            "member_budget": paise_to_rupees(grp["member_budget_paise"]),
            "max_items_per_member": grp["max_items_per_member"],
        },
        "restaurant": {
            "id": grp["restaurant_id"],
            "name": grp["restaurant_name"],
            "city": grp["restaurant_city"],
            "cuisine": grp["restaurant_cuisine"],
            "description": clean_desc,
            "address": contact["address"],
            "phone": contact["phone"],
            "rating": float(grp["restaurant_rating"]),
            "is_open": bool(grp["restaurant_is_open"]),
            "distance_km": dist_km,
        },
        "totals": {
            "subtotal": paise_to_rupees(subtotal_paise),
            "delivery_fee": paise_to_rupees(fee_paise),
            "grand_total": paise_to_rupees(subtotal_paise + fee_paise),
            "item_count": sum(int(i["quantity"]) for i in item_rows),
        },
        "members": members_out,
        "menu": menu_out,
        "created_at": grp["created_at"].isoformat(),
    }


def join_group_order(
    conn: Connection[dict[str, Any]],
    share_code: str,
    *,
    member_name: str,
    diet: str = "nonveg",
    allergens: list[str] | None = None,
) -> dict[str, Any]:
    code = share_code.strip().upper()
    name = member_name.strip()[:60]
    if not name:
        raise ValidationError("Please enter your name.")
    try:
        norm_diet = normalize_diet(diet)
        norm_allergens = normalize_allergens(allergens or [])
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc

    with conn.cursor() as cur:
        cur.execute("SELECT id::text AS id, status FROM group_orders WHERE share_code = %s", (code,))
        grp = cur.fetchone()
        if not grp:
            raise NotFoundError(f"Group order '{code}' not found.")
        if grp["status"] != "OPEN":
            raise ConflictError("This group order is no longer accepting members.", code="GROUP_CLOSED")

        cur.execute(
            """
            INSERT INTO group_order_members (group_order_id, member_name, diet, allergens)
            VALUES (%s, %s, %s, %s)
            RETURNING id::text AS member_id
            """,
            (grp["id"], name, norm_diet, norm_allergens),
        )
        member_id = cur.fetchone()["member_id"]
    conn.commit()
    view = get_group_order_view(conn, code, viewer_member_id=member_id)
    return {"member_id": member_id, "group": view}


def set_group_item(
    conn: Connection[dict[str, Any]],
    share_code: str,
    *,
    member_id: str,
    dish_id: str,
    quantity: int,
) -> dict[str, Any]:
    """Add, update, or remove (quantity=0) a friend's item, strictly enforcing ALL group caps in code."""
    code = share_code.strip().upper()
    did = dish_id.strip().upper()
    if not _is_uuid(member_id):
        raise ValidationError("Invalid member_id format.")
    if quantity < 0 or quantity > 20:
        raise ValidationError("quantity must be between 0 and 20.")

    with conn.cursor() as cur:
        # Lock group row so concurrent friends cannot jointly cross party_budget_paise!
        cur.execute(
            """
            SELECT
                g.id::text AS id,
                g.restaurant_id,
                g.status,
                g.party_budget_paise,
                g.member_budget_paise,
                g.max_items_per_member,
                r.is_open,
                r.name AS restaurant_name
            FROM group_orders g
            JOIN restaurants r ON r.id = g.restaurant_id
            WHERE g.share_code = %s
            FOR UPDATE OF g
            """,
            (code,),
        )
        grp = cur.fetchone()
        if not grp:
            raise NotFoundError(f"Group order '{code}' not found.")
        if grp["status"] != "OPEN":
            raise ConflictError("This group order is locked or already placed.", code="GROUP_CLOSED")
        if not grp["is_open"]:
            raise ConflictError(f"{grp['restaurant_name']} is currently closed.", code="RESTAURANT_CLOSED")

        cur.execute(
            """
            SELECT id::text AS id, member_name, diet, allergens
            FROM group_order_members
            WHERE id = %s AND group_order_id = %s
            """,
            (member_id, grp["id"]),
        )
        member = cur.fetchone()
        if not member:
            raise NotFoundError("Member not found in this group order.")

        if quantity == 0:
            cur.execute(
                "DELETE FROM group_order_items WHERE member_id = %s AND dish_id = %s",
                (member_id, did),
            )
            conn.commit()
            return get_group_order_view(conn, code, viewer_member_id=member_id)

        cur.execute(
            """
            SELECT id, restaurant_id, name, veg_type, jain_friendly, allergens, price_paise
            FROM dishes
            WHERE id = %s AND restaurant_id = %s
            """,
            (did, grp["restaurant_id"]),
        )
        dish = cur.fetchone()
        if not dish:
            raise NotFoundError(f"Dish '{did}' is not on {grp['restaurant_name']}'s menu.")

        # Enforce friend's personal diet & allergen safety strictly in code!
        enforce_dish_safety_or_raise(
            user_diet=member["diet"],
            user_allergens=list(member["allergens"] or []),
            dish_name=dish["name"],
            veg_type=dish["veg_type"],
            jain_friendly=bool(dish["jain_friendly"]),
            dish_allergens=list(dish["allergens"] or []),
        )

        # Compute totals excluding this dish's previous entry for this member.
        cur.execute(
            """
            SELECT
                COALESCE(SUM(quantity) FILTER (WHERE member_id = %s AND dish_id <> %s), 0)::int AS m_other_qty,
                COALESCE(SUM(quantity * unit_price_paise) FILTER (WHERE member_id = %s AND dish_id <> %s), 0)::int AS m_other_paise,
                COALESCE(SUM(quantity * unit_price_paise) FILTER (WHERE NOT (member_id = %s AND dish_id = %s)), 0)::int AS g_other_paise
            FROM group_order_items
            WHERE group_order_id = %s
            """,
            (member_id, did, member_id, did, member_id, did, grp["id"]),
        )
        agg = cur.fetchone()
        new_m_qty = int(agg["m_other_qty"]) + quantity
        new_m_paise = int(agg["m_other_paise"]) + quantity * int(dish["price_paise"])
        new_g_paise = int(agg["g_other_paise"]) + quantity * int(dish["price_paise"])

        max_items = grp["max_items_per_member"]
        if max_items is not None and new_m_qty > int(max_items):
            raise ConflictError(
                f"Limit reached: each member can select at most {max_items} item(s).",
                code="MAX_ITEMS_EXCEEDED",
            )
        m_cap = grp["member_budget_paise"]
        if m_cap is not None and new_m_paise > int(m_cap):
            raise ConflictError(
                f"Exceeds your assigned member budget of ₹{paise_to_rupees(int(m_cap))} "
                f"(would be ₹{paise_to_rupees(new_m_paise)}).",
                code="MEMBER_BUDGET_EXCEEDED",
            )
        p_cap = grp["party_budget_paise"]
        if p_cap is not None and new_g_paise > int(p_cap):
            raise ConflictError(
                f"Exceeds the total party budget of ₹{paise_to_rupees(int(p_cap))} "
                f"(would be ₹{paise_to_rupees(new_g_paise)}).",
                code="PARTY_BUDGET_EXCEEDED",
            )

        cur.execute(
            """
            INSERT INTO group_order_items (
                group_order_id, member_id, dish_id, dish_name, unit_price_paise, quantity
            )
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (member_id, dish_id)
            DO UPDATE SET quantity = EXCLUDED.quantity, unit_price_paise = EXCLUDED.unit_price_paise
            """,
            (grp["id"], member_id, did, dish["name"], int(dish["price_paise"]), quantity),
        )
    conn.commit()
    return get_group_order_view(conn, code, viewer_member_id=member_id)


def mark_member_paid(
    conn: Connection[dict[str, Any]], share_code: str, member_id: str, is_paid: bool = True
) -> dict[str, Any]:
    code = share_code.strip().upper()
    if not _is_uuid(member_id):
        raise ValidationError("Invalid member_id format.")
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE group_order_members m
            SET is_paid = %s
            FROM group_orders g
            WHERE m.id = %s AND m.group_order_id = g.id AND g.share_code = %s
            RETURNING m.id
            """,
            (is_paid, member_id, code),
        )
        if not cur.fetchone():
            raise NotFoundError("Member or group order not found.")
    conn.commit()
    return get_group_order_view(conn, code, viewer_member_id=member_id)


def list_host_group_orders_paginated(
    conn: Connection[dict[str, Any]],
    host: AuthenticatedUser,
    *,
    page: int = 1,
    page_size: int = 10,
    status_filter: str | None = None,
) -> dict[str, Any]:
    import math

    p = max(1, int(page or 1))
    ps = int(page_size or 10)
    if ps not in (5, 10, 20, 50):
        ps = 10
    conditions = ["host_user_id = %s"]
    params: list[Any] = [host.id]
    if status_filter and status_filter.strip():
        conditions.append("status = %s")
        params.append(status_filter.strip().upper())
    where_sql = " AND ".join(conditions)

    with conn.cursor() as cur:
        cur.execute(f"SELECT COUNT(*)::int AS cnt FROM group_orders WHERE {where_sql}", tuple(params))
        total_count = int(cur.fetchone()["cnt"])
        total_pages = max(1, math.ceil(total_count / ps)) if total_count > 0 else 1
        p = min(p, total_pages)
        offset = (p - 1) * ps
        cur.execute(
            f"""
            SELECT share_code
            FROM group_orders
            WHERE {where_sql}
            ORDER BY created_at DESC
            LIMIT %s OFFSET %s
            """,
            tuple(params + [ps, offset]),
        )
        codes = [r["share_code"] for r in cur.fetchall()]
    groups = [get_group_order_view(conn, c) for c in codes]
    return {"count": len(groups), "groups": groups, "page": p, "page_size": ps, "total_count": total_count, "total_pages": total_pages}


def list_host_group_orders(
    conn: Connection[dict[str, Any]], host: AuthenticatedUser
) -> list[dict[str, Any]]:
    return list_host_group_orders_paginated(conn, host, page=1, page_size=10)["groups"]


def place_group_order(
    conn: Connection[dict[str, Any]], host: AuthenticatedUser, share_code: str
) -> dict[str, Any]:
    """Host locks the group order and converts all members' items into one live tracked order."""
    code = share_code.strip().upper()
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT
                g.id::text AS id,
                g.host_user_id::text AS host_user_id,
                g.restaurant_id,
                g.status,
                g.placed_order_id::text AS placed_order_id,
                r.lat AS restaurant_lat,
                r.lng AS restaurant_lng,
                r.is_open,
                r.name AS restaurant_name
            FROM group_orders g
            JOIN restaurants r ON r.id = g.restaurant_id
            WHERE g.share_code = %s
            FOR UPDATE OF g
            """,
            (code,),
        )
        grp = cur.fetchone()
        if not grp or grp["host_user_id"] != host.id:
            raise NotFoundError("Group order not found for your account.")
        if grp["status"] == "PLACED" and grp["placed_order_id"]:
            raise ConflictError("This group order has already been placed.", code="GROUP_ALREADY_PLACED")
        if not grp["is_open"]:
            raise ConflictError(f"{grp['restaurant_name']} is currently closed.", code="RESTAURANT_CLOSED")

        dist_km = haversine_km(host.lat, host.lng, float(grp["restaurant_lat"]), float(grp["restaurant_lng"]))
        if not is_within_delivery_range(dist_km):
            raise ConflictError(
                f"{grp['restaurant_name']} is outside the {MAX_DELIVERY_RADIUS_KM:.0f} km deliverable range.",
                code="OUT_OF_DELIVERY_RANGE",
            )

        cur.execute(
            """
            SELECT gi.dish_id, gi.dish_name, gi.unit_price_paise, gi.quantity, d.prep_minutes
            FROM group_order_items gi
            JOIN dishes d ON d.id = gi.dish_id
            WHERE gi.group_order_id = %s
            """,
            (grp["id"],),
        )
        rows = cur.fetchall()
        if not rows:
            raise ConflictError("No items added yet. Wait for members to pick their dishes!", code="EMPTY_GROUP")

        merged: dict[str, dict[str, Any]] = {}
        max_prep = 0
        for r in rows:
            max_prep = max(max_prep, int(r["prep_minutes"]))
            entry = merged.get(r["dish_id"])
            if entry is None:
                merged[r["dish_id"]] = {
                    "dish_id": r["dish_id"],
                    "name": r["dish_name"],
                    "unit_price_paise": int(r["unit_price_paise"]),
                    "quantity": int(r["quantity"]),
                }
            else:
                entry["quantity"] += int(r["quantity"])

        items_list = list(merged.values())
        subtotal_paise = sum(i["unit_price_paise"] * i["quantity"] for i in items_list)
        fee_paise = delivery_fee_paise(dist_km)
        total_paise = subtotal_paise + fee_paise
        eta_mins = delivery_eta_minutes(max_prep, dist_km)

        snapshot = {
            "restaurant_id": grp["restaurant_id"],
            "restaurant_name": grp["restaurant_name"],
            "group_share_code": code,
            "items": items_list,
            "subtotal_paise": subtotal_paise,
            "delivery_fee_paise": fee_paise,
            "total_paise": total_paise,
        }
        cur.execute(
            """
            INSERT INTO order_previews (
                user_id, restaurant_id, cart_snapshot, total_paise, eta_minutes,
                requires_high_value_confirm, expires_at, used_at
            )
            VALUES (%s, %s, %s::jsonb, %s, %s, false, now() + interval '10 minutes', now())
            RETURNING confirmation_id::text AS confirmation_id
            """,
            (host.id, grp["restaurant_id"], json.dumps(snapshot), total_paise, eta_mins),
        )
        cid = cur.fetchone()["confirmation_id"]

        cur.execute(
            """
            INSERT INTO orders (
                user_id, restaurant_id, confirmation_id, status, delivery_address,
                delivery_lat, delivery_lng, subtotal_paise, delivery_fee_paise, total_paise, eta_minutes
            )
            VALUES (%s, %s, %s, 'PLACED', %s, %s, %s, %s, %s, %s, %s)
            RETURNING id::text AS id
            """,
            (host.id, grp["restaurant_id"], cid, host.address, host.lat, host.lng, subtotal_paise, fee_paise, total_paise, eta_mins),
        )
        order_id = cur.fetchone()["id"]

        for item in items_list:
            cur.execute(
                """
                INSERT INTO order_items (order_id, dish_id, dish_name, unit_price_paise, quantity)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (order_id, item["dish_id"], item["name"], item["unit_price_paise"], item["quantity"]),
            )

        cur.execute(
            "UPDATE group_orders SET status = 'PLACED', placed_order_id = %s, updated_at = now() WHERE id = %s",
            (order_id, grp["id"]),
        )
    conn.commit()
    return {
        "group": get_group_order_view(conn, code),
        "order": commerce.get_order(conn, host, order_id),
    }


def cancel_group_order(
    conn: Connection[dict[str, Any]], host: AuthenticatedUser, share_code: str
) -> dict[str, Any]:
    """Allow the host to cancel an OPEN group order before it is placed."""
    code = share_code.strip().upper()
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT id::text AS id, host_user_id::text AS host_user_id, status
            FROM group_orders
            WHERE share_code = %s
            FOR UPDATE
            """,
            (code,),
        )
        grp = cur.fetchone()
        if not grp or grp["host_user_id"] != host.id:
            raise NotFoundError("Group order not found for your account.")
        if grp["status"] != "OPEN":
            raise ConflictError(
                f"Cannot cancel a group order with status '{grp['status']}'.",
                code="GROUP_NOT_OPEN",
            )
        cur.execute(
            "UPDATE group_orders SET status = 'CANCELLED', updated_at = now() WHERE id = %s",
            (grp["id"],),
        )
    conn.commit()
    return get_group_order_view(conn, code)


def get_reorder_suggestion(
    conn: Connection[dict[str, Any]], user: AuthenticatedUser
) -> dict[str, Any] | None:
    """Return last ordered item (or saved favorite) for the 'Hey, reorder?' banner."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT
                o.id::text AS order_id,
                o.created_at,
                r.id AS restaurant_id,
                r.name AS restaurant_name,
                oi.dish_id,
                oi.dish_name,
                oi.unit_price_paise,
                oi.quantity
            FROM orders o
            JOIN order_items oi ON oi.order_id = o.id
            JOIN restaurants r ON r.id = o.restaurant_id
            WHERE o.user_id = %s AND o.status <> 'CANCELLED' AND r.is_open = true
            ORDER BY o.created_at DESC, oi.id ASC
            LIMIT 1
            """,
            (user.id,),
        )
        row = cur.fetchone()
    if row:
        return {
            "source": "last_order",
            "dish_id": row["dish_id"],
            "dish_name": row["dish_name"],
            "restaurant_id": row["restaurant_id"],
            "restaurant_name": row["restaurant_name"],
            "price": paise_to_rupees(int(row["unit_price_paise"])),
            "quantity": int(row["quantity"]),
            "ordered_at": row["created_at"].isoformat(),
        }

    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT
                f.dish_id,
                d.name AS dish_name,
                d.price_paise,
                r.id AS restaurant_id,
                r.name AS restaurant_name
            FROM user_favorites f
            JOIN dishes d ON d.id = f.dish_id
            JOIN restaurants r ON r.id = d.restaurant_id
            WHERE f.user_id = %s AND r.is_open = true
            ORDER BY f.created_at DESC
            LIMIT 1
            """,
            (user.id,),
        )
        fav = cur.fetchone()
    if fav:
        return {
            "source": "favorite",
            "dish_id": fav["dish_id"],
            "dish_name": fav["dish_name"],
            "restaurant_id": fav["restaurant_id"],
            "restaurant_name": fav["restaurant_name"],
            "price": paise_to_rupees(int(fav["price_paise"])),
            "quantity": 1,
            "ordered_at": None,
        }
    return None
