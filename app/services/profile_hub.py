"""Profile Hub service: stats, full order history, restaurant likes/dislikes & saved reusable groups."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from psycopg import Connection

from app.auth.normalizers import normalize_allergens, normalize_diet, paise_to_rupees, rupees_to_paise
from app.services.errors import NotFoundError, ValidationError


def _is_uuid(val: str | None) -> bool:
    if not val:
        return False
    try:
        UUID(str(val).strip())
        return True
    except (ValueError, TypeError):
        return False


# ---------------------------------------------------------------------------
# 1. Profile Overview & Order Analytics
# ---------------------------------------------------------------------------
def get_profile_overview(conn: Connection[dict[str, Any]], user_id: str) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT
                COUNT(*)::int AS total_orders,
                COUNT(*) FILTER (WHERE status = 'DELIVERED')::int AS delivered_orders,
                COUNT(*) FILTER (WHERE status = 'CANCELLED')::int AS cancelled_orders,
                COALESCE(SUM(total_paise) FILTER (WHERE status <> 'CANCELLED'), 0)::bigint AS total_spent_paise,
                COALESCE(AVG(total_paise) FILTER (WHERE status <> 'CANCELLED'), 0)::float AS avg_order_paise
            FROM orders
            WHERE user_id = %s
            """,
            (user_id,),
        )
        ord_stats = cur.fetchone()

        cur.execute(
            """
            SELECT COALESCE(AVG(item_qty), 0)::float AS avg_items
            FROM (
                SELECT o.id, COALESCE(SUM(oi.quantity), 0)::int AS item_qty
                FROM orders o
                LEFT JOIN order_items oi ON oi.order_id = o.id
                WHERE o.user_id = %s AND o.status <> 'CANCELLED'
                GROUP BY o.id
            ) s
            """,
            (user_id,),
        )
        avg_items = float(cur.fetchone()["avg_items"] or 0.0)

        cur.execute(
            """
            SELECT r.name, r.cuisine, COUNT(*)::int AS cnt
            FROM orders o
            JOIN restaurants r ON r.id = o.restaurant_id
            WHERE o.user_id = %s AND o.status <> 'CANCELLED'
            GROUP BY r.name, r.cuisine
            ORDER BY cnt DESC, r.name ASC
            LIMIT 1
            """,
            (user_id,),
        )
        top_rest = cur.fetchone()

        cur.execute(
            """
            SELECT r.cuisine, COUNT(*)::int AS cnt
            FROM orders o
            JOIN restaurants r ON r.id = o.restaurant_id
            WHERE o.user_id = %s AND o.status <> 'CANCELLED'
            GROUP BY r.cuisine
            ORDER BY cnt DESC, r.cuisine ASC
            LIMIT 1
            """,
            (user_id,),
        )
        top_cuisine = cur.fetchone()

        cur.execute(
            """
            SELECT COUNT(*)::int AS cnt, COALESCE(AVG(rating), 0)::float AS avg_rating
            FROM order_reviews
            WHERE user_id = %s
            """,
            (user_id,),
        )
        rev_stats = cur.fetchone()

        cur.execute(
            """
            SELECT
                COUNT(*)::int AS hosted,
                COUNT(*) FILTER (WHERE status = 'PLACED')::int AS placed
            FROM group_orders
            WHERE host_user_id = %s
            """,
            (user_id,),
        )
        grp_stats = cur.fetchone()

        cur.execute(
            """
            SELECT
                COUNT(*) FILTER (WHERE sentiment = 'like')::int AS liked_rests,
                COUNT(*) FILTER (WHERE sentiment = 'dislike')::int AS disliked_rests
            FROM restaurant_preferences
            WHERE user_id = %s
            """,
            (user_id,),
        )
        rp_stats = cur.fetchone()

        cur.execute("SELECT COUNT(*)::int AS cnt FROM user_favorites WHERE user_id = %s", (user_id,))
        liked_dishes = int(cur.fetchone()["cnt"])

        cur.execute("SELECT COUNT(*)::int AS cnt FROM user_memories WHERE user_id = %s AND category = 'dislike'", (user_id,))
        dislike_notes = int(cur.fetchone()["cnt"])

        cur.execute("SELECT COUNT(*)::int AS cnt FROM saved_groups WHERE user_id = %s", (user_id,))
        saved_groups_count = int(cur.fetchone()["cnt"])

    return {
        "total_orders": int(ord_stats["total_orders"]),
        "delivered_orders": int(ord_stats["delivered_orders"]),
        "cancelled_orders": int(ord_stats["cancelled_orders"]),
        "total_spent": paise_to_rupees(int(ord_stats["total_spent_paise"])),
        "avg_order_value": round(float(ord_stats["avg_order_paise"] or 0.0) / 100.0, 2),
        "avg_items_per_order": round(avg_items, 2),
        "avg_rating_given": round(float(rev_stats["avg_rating"]), 2) if rev_stats["cnt"] else None,
        "reviews_count": int(rev_stats["cnt"]),
        "top_restaurant": top_rest["name"] if top_rest else None,
        "top_cuisine": top_cuisine["cuisine"] if top_cuisine else None,
        "group_orders_hosted": int(grp_stats["hosted"]),
        "group_orders_placed": int(grp_stats["placed"]),
        "liked_restaurants_count": int(rp_stats["liked_rests"]),
        "disliked_restaurants_count": int(rp_stats["disliked_rests"]),
        "liked_dishes_count": liked_dishes,
        "dislike_notes_count": dislike_notes,
        "saved_groups_count": saved_groups_count,
    }


# ---------------------------------------------------------------------------
# 2. Full Order History (Solo + Group Orders, Server-Side Paginated)
# ---------------------------------------------------------------------------
def get_order_history_paginated(
    conn: Connection[dict[str, Any]],
    user_id: str,
    *,
    page: int = 1,
    page_size: int = 10,
    q: str | None = None,
    status_filter: str | None = None,
) -> dict[str, Any]:
    import math

    p = max(1, int(page or 1))
    ps = int(page_size or 10)
    if ps not in (5, 10, 20, 50):
        ps = 10

    conditions = ["o.user_id = %s"]
    params: list[Any] = [user_id]
    if status_filter and status_filter.strip():
        conditions.append("o.status = %s")
        params.append(status_filter.strip().upper())
    if q and q.strip():
        esc = q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        like = f"%{esc}%"
        conditions.append(
            r"(LOWER(r.name) LIKE LOWER(%s) ESCAPE '\' OR LOWER(r.cuisine) LIKE LOWER(%s) ESCAPE '\' OR o.id::text LIKE %s ESCAPE '\')"
        )
        params.extend([like, like, like])
    where_sql = " AND ".join(conditions)

    with conn.cursor() as cur:
        cur.execute(
            f"""
            SELECT COUNT(*)::int AS cnt
            FROM orders o
            JOIN restaurants r ON r.id = o.restaurant_id
            WHERE {where_sql}
            """,
            tuple(params),
        )
        total_count = int(cur.fetchone()["cnt"])
        total_pages = max(1, math.ceil(total_count / ps)) if total_count > 0 else 1
        p = min(p, total_pages)
        offset = (p - 1) * ps

        cur.execute(
            f"""
            SELECT
                o.id::text AS order_id,
                o.restaurant_id,
                r.name AS restaurant_name,
                r.cuisine AS restaurant_cuisine,
                r.city AS restaurant_city,
                o.status,
                o.total_paise,
                o.subtotal_paise,
                o.delivery_fee_paise,
                o.tax_paise,
                o.cod_fee_paise,
                o.payment_method,
                o.payment_status,
                o.transaction_id::text AS transaction_id,
                o.eta_minutes,
                o.delivery_address,
                o.created_at,
                g.share_code AS group_share_code,
                g.title AS group_title,
                rv.rating AS review_rating,
                rv.improvements AS review_improvements,
                rp.sentiment AS restaurant_sentiment
            FROM orders o
            JOIN restaurants r ON r.id = o.restaurant_id
            LEFT JOIN group_orders g ON g.placed_order_id = o.id
            LEFT JOIN order_reviews rv ON rv.order_id = o.id
            LEFT JOIN restaurant_preferences rp ON rp.user_id = o.user_id AND rp.restaurant_id = o.restaurant_id
            WHERE {where_sql}
            ORDER BY o.created_at DESC
            LIMIT %s OFFSET %s
            """,
            tuple(params + [ps, offset]),
        )
        rows = cur.fetchall()
        order_ids = [r["order_id"] for r in rows]
        items_by_order: dict[str, list[dict[str, Any]]] = {}
        if order_ids:
            cur.execute(
                """
                SELECT order_id::text AS order_id, dish_id, dish_name, unit_price_paise, quantity
                FROM order_items
                WHERE order_id = ANY(%s::uuid[])
                ORDER BY id ASC
                """,
                (order_ids,),
            )
            for it in cur.fetchall():
                items_by_order.setdefault(it["order_id"], []).append(
                    {
                        "dish_id": it["dish_id"],
                        "name": it["dish_name"],
                        "unit_price": paise_to_rupees(int(it["unit_price_paise"])),
                        "quantity": int(it["quantity"]),
                    }
                )

    out: list[dict[str, Any]] = []
    for r in rows:
        its = items_by_order.get(r["order_id"], [])
        out.append(
            {
                "order_id": r["order_id"],
                "restaurant_id": r["restaurant_id"],
                "restaurant_name": r["restaurant_name"],
                "cuisine": r["restaurant_cuisine"],
                "city": r["restaurant_city"],
                "status": r["status"],
                "total": paise_to_rupees(int(r["total_paise"])),
                "subtotal": paise_to_rupees(int(r["subtotal_paise"])),
                "delivery_fee": paise_to_rupees(int(r["delivery_fee_paise"])),
                "tax": paise_to_rupees(int(r.get("tax_paise") or 0)),
                "cod_fee": paise_to_rupees(int(r.get("cod_fee_paise") or 0)),
                "payment_method": r.get("payment_method") or "COD",
                "payment_status": r.get("payment_status") or "PENDING",
                "transaction_id": r.get("transaction_id"),
                "eta_minutes": int(r["eta_minutes"]),
                "item_count": sum(i["quantity"] for i in its),
                "items": its,
                "is_group_order": r["group_share_code"] is not None,
                "group_share_code": r["group_share_code"],
                "group_title": r["group_title"],
                "review_rating": int(r["review_rating"]) if r["review_rating"] is not None else None,
                "review_improvements": r["review_improvements"],
                "restaurant_sentiment": r["restaurant_sentiment"],
                "created_at": r["created_at"].isoformat(),
            }
        )
    return {
        "count": len(out),
        "orders": out,
        "page": p,
        "page_size": ps,
        "total_count": total_count,
        "total_pages": total_pages,
    }


def get_order_history(conn: Connection[dict[str, Any]], user_id: str, limit: int = 40) -> list[dict[str, Any]]:
    ps = 50 if limit > 20 else 20 if limit > 10 else 10
    return get_order_history_paginated(conn, user_id, page=1, page_size=ps)["orders"]


# ---------------------------------------------------------------------------
# 3. Liked & Disliked Restaurants
# ---------------------------------------------------------------------------
def set_restaurant_preference(
    conn: Connection[dict[str, Any]],
    user_id: str,
    restaurant_id: str,
    sentiment: str,
    note: str = "",
) -> dict[str, Any]:
    rid = restaurant_id.strip().upper()
    sent = sentiment.strip().lower()
    if sent not in ("like", "dislike"):
        raise ValidationError("sentiment must be 'like' or 'dislike'.")

    with conn.cursor() as cur:
        cur.execute("SELECT id, name, cuisine, city FROM restaurants WHERE id = %s", (rid,))
        rest = cur.fetchone()
        if not rest:
            raise NotFoundError(f"Restaurant '{rid}' not found.")
        cur.execute(
            """
            INSERT INTO restaurant_preferences (user_id, restaurant_id, sentiment, note)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (user_id, restaurant_id)
            DO UPDATE SET sentiment = EXCLUDED.sentiment, note = EXCLUDED.note, created_at = now()
            RETURNING sentiment, note, created_at
            """,
            (user_id, rid, sent, note.strip()[:160]),
        )
        row = cur.fetchone()
    conn.commit()
    return {
        "restaurant_id": rest["id"],
        "restaurant_name": rest["name"],
        "cuisine": rest["cuisine"],
        "city": rest["city"],
        "sentiment": row["sentiment"],
        "note": row["note"],
        "created_at": row["created_at"].isoformat(),
    }


def remove_restaurant_preference(conn: Connection[dict[str, Any]], user_id: str, restaurant_id: str) -> None:
    rid = restaurant_id.strip().upper()
    with conn.cursor() as cur:
        cur.execute(
            "DELETE FROM restaurant_preferences WHERE user_id = %s AND restaurant_id = %s",
            (user_id, rid),
        )
    conn.commit()


def list_restaurant_preferences(conn: Connection[dict[str, Any]], user_id: str) -> dict[str, list[dict[str, Any]]]:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT
                rp.restaurant_id,
                rp.sentiment,
                rp.note,
                rp.created_at,
                r.name AS restaurant_name,
                r.cuisine,
                r.city,
                r.rating
            FROM restaurant_preferences rp
            JOIN restaurants r ON r.id = rp.restaurant_id
            WHERE rp.user_id = %s
            ORDER BY rp.created_at DESC
            """,
            (user_id,),
        )
        rows = cur.fetchall()
    liked: list[dict[str, Any]] = []
    disliked: list[dict[str, Any]] = []
    for r in rows:
        item = {
            "restaurant_id": r["restaurant_id"],
            "restaurant_name": r["restaurant_name"],
            "cuisine": r["cuisine"],
            "city": r["city"],
            "rating": float(r["rating"]),
            "sentiment": r["sentiment"],
            "note": r["note"],
            "created_at": r["created_at"].isoformat(),
        }
        (liked if r["sentiment"] == "like" else disliked).append(item)
    return {"liked": liked, "disliked": disliked}


# ---------------------------------------------------------------------------
# 4. Saved Reusable Friend Groups ("Friends Group", "College Group", etc.)
# ---------------------------------------------------------------------------
def list_saved_groups(conn: Connection[dict[str, Any]], user_id: str) -> list[dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT
                id::text AS id,
                name,
                default_payment_mode,
                default_member_budget_paise,
                default_party_budget_paise,
                default_max_items,
                created_at
            FROM saved_groups
            WHERE user_id = %s
            ORDER BY created_at DESC
            """,
            (user_id,),
        )
        groups = cur.fetchall()
        gids = [g["id"] for g in groups]
        members_by_group: dict[str, list[dict[str, Any]]] = {}
        if gids:
            cur.execute(
                """
                SELECT id::text AS id, group_id::text AS group_id, member_name, diet, allergens
                FROM saved_group_members
                WHERE group_id = ANY(%s::uuid[])
                ORDER BY created_at ASC
                """,
                (gids,),
            )
            for m in cur.fetchall():
                members_by_group.setdefault(m["group_id"], []).append(
                    {
                        "id": m["id"],
                        "member_name": m["member_name"],
                        "diet": m["diet"],
                        "allergens": list(m["allergens"] or []),
                    }
                )

    return [
        {
            "id": g["id"],
            "name": g["name"],
            "default_payment_mode": g["default_payment_mode"],
            "default_member_budget": paise_to_rupees(g["default_member_budget_paise"]),
            "default_party_budget": paise_to_rupees(g["default_party_budget_paise"]),
            "default_max_items": g["default_max_items"],
            "members": members_by_group.get(g["id"], []),
            "created_at": g["created_at"].isoformat(),
        }
        for g in groups
    ]


def get_saved_group_for_user(conn: Connection[dict[str, Any]], user_id: str, group_id: str) -> dict[str, Any]:
    if not _is_uuid(group_id):
        raise ValidationError("Invalid saved_group_id format.")
    for grp in list_saved_groups(conn, user_id):
        if grp["id"] == group_id:
            return grp
    raise NotFoundError("Saved group not found.")


def create_saved_group(
    conn: Connection[dict[str, Any]],
    user_id: str,
    *,
    name: str,
    default_payment_mode: str = "INDIVIDUAL_PAYS",
    default_member_budget: float | None = None,
    default_party_budget: float | None = None,
    default_max_items: int | None = None,
) -> dict[str, Any]:
    clean_name = name.strip()[:60]
    if not clean_name:
        raise ValidationError("Group name is required (e.g. Friends Group, College Group, Office Group).")
    mode = default_payment_mode.strip().upper()
    if mode not in ("HOST_PAYS", "INDIVIDUAL_PAYS"):
        raise ValidationError("default_payment_mode must be HOST_PAYS or INDIVIDUAL_PAYS.")
    if default_member_budget is not None and default_member_budget <= 0:
        raise ValidationError("default_member_budget must be greater than 0.")
    if default_party_budget is not None and default_party_budget <= 0:
        raise ValidationError("default_party_budget must be greater than 0.")
    if default_max_items is not None and default_max_items < 1:
        raise ValidationError("default_max_items must be at least 1.")

    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO saved_groups (
                user_id, name, default_payment_mode,
                default_member_budget_paise, default_party_budget_paise, default_max_items
            )
            VALUES (%s, %s, %s, %s, %s, %s)
            RETURNING id::text AS id
            """,
            (
                user_id,
                clean_name,
                mode,
                rupees_to_paise(default_member_budget) if default_member_budget is not None else None,
                rupees_to_paise(default_party_budget) if default_party_budget is not None else None,
                default_max_items,
            ),
        )
        gid = cur.fetchone()["id"]
    conn.commit()
    return get_saved_group_for_user(conn, user_id, gid)


def delete_saved_group(conn: Connection[dict[str, Any]], user_id: str, group_id: str) -> None:
    if not _is_uuid(group_id):
        raise ValidationError("Invalid group_id format.")
    with conn.cursor() as cur:
        cur.execute("DELETE FROM saved_groups WHERE id = %s AND user_id = %s", (group_id, user_id))
        if cur.rowcount == 0:
            raise NotFoundError("Saved group not found.")
    conn.commit()


def add_saved_group_member(
    conn: Connection[dict[str, Any]],
    user_id: str,
    group_id: str,
    *,
    member_name: str,
    diet: str = "nonveg",
    allergens: list[str] | None = None,
) -> dict[str, Any]:
    if not _is_uuid(group_id):
        raise ValidationError("Invalid group_id format.")
    clean_name = member_name.strip()[:60]
    if not clean_name:
        raise ValidationError("Member name is required.")
    try:
        norm_diet = normalize_diet(diet)
        norm_allergens = normalize_allergens(allergens or [])
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc

    with conn.cursor() as cur:
        cur.execute("SELECT id FROM saved_groups WHERE id = %s AND user_id = %s", (group_id, user_id))
        if not cur.fetchone():
            raise NotFoundError("Saved group not found.")
        cur.execute(
            """
            INSERT INTO saved_group_members (group_id, member_name, diet, allergens)
            VALUES (%s, %s, %s, %s)
            RETURNING id::text AS id
            """,
            (group_id, clean_name, norm_diet, norm_allergens),
        )
    conn.commit()
    return get_saved_group_for_user(conn, user_id, group_id)


def remove_saved_group_member(
    conn: Connection[dict[str, Any]],
    user_id: str,
    group_id: str,
    member_id: str,
) -> dict[str, Any]:
    if not _is_uuid(group_id) or not _is_uuid(member_id):
        raise ValidationError("Invalid ID format.")
    with conn.cursor() as cur:
        cur.execute(
            """
            DELETE FROM saved_group_members m
            USING saved_groups g
            WHERE m.id = %s AND m.group_id = %s AND g.id = m.group_id AND g.user_id = %s
            """,
            (member_id, group_id, user_id),
        )
    conn.commit()
    return get_saved_group_for_user(conn, user_id, group_id)
