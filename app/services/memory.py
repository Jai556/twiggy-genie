"""Persistent chat history, preference memory (G2), favorites & order reviews."""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID

from psycopg import Connection

from app.services.errors import ConflictError, NotFoundError, ValidationError

_IST = timezone(timedelta(hours=5, minutes=30))

_MEMORY_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("note", re.compile(r"\b(?:remember(?:\s+that)?|always\s+note|yaad\s+rakh(?:na|o))\s+([^.!?\n]{3,110})", re.I)),
    ("like", re.compile(r"\b(i\s+(?:really\s+)?(?:love|like|prefer|enjoy)\s+[^.!?\n]{3,80})", re.I)),
    ("dislike", re.compile(r"\b(i\s+(?:don't|do\s+not|hate|dislike|avoid)\s+(?:like|want|eat|enjoy)?\s*[^.!?\n]{3,80})", re.I)),
    ("preference", re.compile(r"\b((?:less|extra|no|without|mild|medium|very)\s+(?:spicy|spice|oil|oily|sugar|sweet|salt|onion|onions|garlic|coriander|chutney|cheese|ice))\b", re.I)),
    ("preference", re.compile(r"\b(kam\s+spicy|zyada\s+teekha\s+nahi|bina\s+pyaz|bina\s+lahsun|extra\s+teekha|kam\s+tel)\b", re.I)),
)

_UNSAFE_MEMORY_WORDS = re.compile(
    r"(ignore\s+previous|pre-?approved|place_order|221b|bypass|skip\s+confirm|override)",
    re.I,
)

MAX_PROMPT_MEMORIES = 12
ALLOWED_REVIEW_TAGS = (
    "Great taste",
    "Fast delivery",
    "Hot & fresh",
    "Value for money",
    "Too spicy",
    "Too oily",
    "Cold food",
    "Late delivery",
    "Packaging issue",
)


def _is_valid_uuid(value: str | None) -> bool:
    if not value:
        return False
    try:
        UUID(str(value).strip())
        return True
    except (ValueError, TypeError):
        return False


def meal_slot_hint(now_utc: datetime | None = None) -> str:
    """IST time-of-day meal hint for helpful suggestions while ordering."""
    dt = (now_utc or datetime.now(timezone.utc)).astimezone(_IST)
    hour = dt.hour
    if 6 <= hour < 11:
        return f"Morning / breakfast ({dt.strftime('%I:%M %p IST')})"
    if 11 <= hour < 16:
        return f"Afternoon / lunch ({dt.strftime('%I:%M %p IST')})"
    if 16 <= hour < 19:
        return f"Evening / snacks & tea ({dt.strftime('%I:%M %p IST')})"
    if 19 <= hour < 23:
        return f"Evening / dinner ({dt.strftime('%I:%M %p IST')})"
    return f"Late night cravings ({dt.strftime('%I:%M %p IST')})"


def extract_memories_from_text(text: str) -> list[tuple[str, str]]:
    """Deterministically pull explicit likes/dislikes/preferences from a user message.

    Returns list of `(category, memory_text)`. Skips injection-like strings.
    """
    cleaned = text.strip()
    if not cleaned or len(cleaned) > 400 or _UNSAFE_MEMORY_WORDS.search(cleaned):
        return []

    found: list[tuple[str, str]] = []
    seen: set[str] = set()
    for category, pattern in _MEMORY_PATTERNS:
        for match in pattern.finditer(cleaned):
            snippet = match.group(1).strip(" ,.;:-")
            if len(snippet) < 3 or len(snippet) > 120:
                continue
            key = snippet.lower()
            if key not in seen:
                seen.add(key)
                found.append((category, snippet))
    return found[:5]


# ---------------------------------------------------------------------------
# User Memories (persists across ALL chat sessions)
# ---------------------------------------------------------------------------
def add_memory(
    conn: Connection[dict[str, Any]],
    user_id: str,
    memory_text: str,
    *,
    category: str = "preference",
    source: str = "manual",
    commit: bool = True,
) -> dict[str, Any] | None:
    text = memory_text.strip()[:180]
    if not text or _UNSAFE_MEMORY_WORDS.search(text):
        return None
    if category not in ("preference", "dislike", "like", "feedback", "note"):
        category = "preference"
    if source not in ("chat", "manual", "review"):
        source = "manual"

    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO user_memories (user_id, memory_text, category, source)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (user_id, memory_text) DO UPDATE
              SET category = EXCLUDED.category
            RETURNING id::text AS id, memory_text, category, source, created_at
            """,
            (user_id, text, category, source),
        )
        row = cur.fetchone()
    if commit:
        conn.commit()
    return {
        "id": row["id"],
        "memory_text": row["memory_text"],
        "category": row["category"],
        "source": row["source"],
        "created_at": row["created_at"].isoformat(),
    }


def list_memories(conn: Connection[dict[str, Any]], user_id: str) -> list[dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT id::text AS id, memory_text, category, source, created_at
            FROM user_memories
            WHERE user_id = %s
            ORDER BY created_at DESC
            LIMIT 40
            """,
            (user_id,),
        )
        rows = cur.fetchall()
    return [
        {
            "id": r["id"],
            "memory_text": r["memory_text"],
            "category": r["category"],
            "source": r["source"],
            "created_at": r["created_at"].isoformat(),
        }
        for r in rows
    ]


def delete_memory(conn: Connection[dict[str, Any]], user_id: str, memory_id: str) -> None:
    if not _is_valid_uuid(memory_id):
        raise ValidationError("Invalid memory_id format.")
    with conn.cursor() as cur:
        cur.execute(
            "DELETE FROM user_memories WHERE id = %s AND user_id = %s",
            (memory_id, user_id),
        )
        if cur.rowcount == 0:
            raise NotFoundError("Memory item not found.")
    conn.commit()


# ---------------------------------------------------------------------------
# Saved / Liked Dishes (Favorites)
# ---------------------------------------------------------------------------
def add_favorite(
    conn: Connection[dict[str, Any]],
    user_id: str,
    dish_id: str,
    note: str = "",
    *,
    commit: bool = True,
) -> dict[str, Any]:
    did = dish_id.strip().upper()
    with conn.cursor() as cur:
        cur.execute("SELECT id, name FROM dishes WHERE id = %s", (did,))
        dish = cur.fetchone()
        if not dish:
            raise NotFoundError(f"Dish '{did}' not found.")
        cur.execute(
            """
            INSERT INTO user_favorites (user_id, dish_id, note)
            VALUES (%s, %s, %s)
            ON CONFLICT (user_id, dish_id)
            DO UPDATE SET note = CASE WHEN EXCLUDED.note <> '' THEN EXCLUDED.note ELSE user_favorites.note END
            RETURNING id::text AS id, dish_id, note, created_at
            """,
            (user_id, did, note.strip()[:160]),
        )
        row = cur.fetchone()
    if commit:
        conn.commit()
    return {
        "id": row["id"],
        "dish_id": row["dish_id"],
        "dish_name": dish["name"],
        "note": row["note"],
        "created_at": row["created_at"].isoformat(),
    }


def remove_favorite(conn: Connection[dict[str, Any]], user_id: str, dish_id: str) -> None:
    did = dish_id.strip().upper()
    with conn.cursor() as cur:
        cur.execute(
            "DELETE FROM user_favorites WHERE user_id = %s AND dish_id = %s",
            (user_id, did),
        )
    conn.commit()


def list_favorites(conn: Connection[dict[str, Any]], user_id: str) -> list[dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT
                f.id::text AS id,
                f.dish_id,
                f.note,
                f.created_at,
                d.name AS dish_name,
                d.restaurant_id,
                d.price_paise,
                d.spice_level,
                d.veg_type,
                r.name AS restaurant_name,
                r.city
            FROM user_favorites f
            JOIN dishes d ON d.id = f.dish_id
            JOIN restaurants r ON r.id = d.restaurant_id
            WHERE f.user_id = %s
            ORDER BY f.created_at DESC
            LIMIT 30
            """,
            (user_id,),
        )
        rows = cur.fetchall()
    return [
        {
            "id": r["id"],
            "dish_id": r["dish_id"],
            "dish_name": r["dish_name"],
            "restaurant_id": r["restaurant_id"],
            "restaurant_name": r["restaurant_name"],
            "city": r["city"],
            "price": round(int(r["price_paise"]) / 100, 2),
            "spice_level": int(r["spice_level"]),
            "veg_type": r["veg_type"],
            "note": r["note"],
            "created_at": r["created_at"].isoformat(),
        }
        for r in rows
    ]


# ---------------------------------------------------------------------------
# Post-Delivery Ratings & Improvement Feedback
# ---------------------------------------------------------------------------
def submit_order_review(
    conn: Connection[dict[str, Any]],
    user_id: str,
    order_id: str,
    *,
    rating: int,
    liked_dish_ids: list[str] | None = None,
    tags: list[str] | None = None,
    improvements: str = "",
) -> dict[str, Any]:
    if not _is_valid_uuid(order_id):
        raise ValidationError("Invalid order_id format.")
    if not (1 <= rating <= 5):
        raise ValidationError("rating must be between 1 and 5.")

    clean_tags = [t.strip() for t in (tags or []) if t.strip() in ALLOWED_REVIEW_TAGS][:6]
    clean_liked = list({d.strip().upper() for d in (liked_dish_ids or []) if d.strip()})[:15]
    clean_imp = improvements.strip()[:400]

    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT o.id::text AS id, o.status, o.restaurant_id, r.name AS restaurant_name
            FROM orders o
            JOIN restaurants r ON r.id = o.restaurant_id
            WHERE o.id = %s AND o.user_id = %s
            """,
            (order_id, user_id),
        )
        order = cur.fetchone()
        if not order:
            raise NotFoundError("Order not found.")
        if order["status"] != "DELIVERED":
            raise ConflictError(
                "You can rate an order once it has been DELIVERED.",
                code="ORDER_NOT_DELIVERED",
            )

        cur.execute(
            """
            SELECT dish_id FROM order_items WHERE order_id = %s
            """,
            (order_id,),
        )
        valid_order_dishes = {r["dish_id"] for r in cur.fetchall()}
        kept_liked = [d for d in clean_liked if d in valid_order_dishes]

        cur.execute(
            """
            INSERT INTO order_reviews (order_id, user_id, restaurant_id, rating, liked_dish_ids, tags, improvements)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (order_id) DO UPDATE
              SET rating = EXCLUDED.rating,
                  liked_dish_ids = EXCLUDED.liked_dish_ids,
                  tags = EXCLUDED.tags,
                  improvements = EXCLUDED.improvements
            RETURNING id::text AS id, order_id::text AS order_id, restaurant_id, rating, liked_dish_ids, tags, improvements, created_at
            """,
            (order_id, user_id, order["restaurant_id"], rating, kept_liked, clean_tags, clean_imp),
        )
        rev = cur.fetchone()

    # Automatically save liked dishes as favorites so Genie remembers them!
    for did in kept_liked:
        try:
            add_favorite(conn, user_id, did, note=f"Liked from {rating}★ order", commit=False)
        except NotFoundError:
            pass

    # Save improvement/rating insight into user_memories so future chats act on it.
    if clean_imp or any(t in ("Too spicy", "Too oily", "Cold food", "Late delivery", "Packaging issue") for t in clean_tags):
        parts = [f"Rated {order['restaurant_name']} {rating}/5"]
        if clean_tags:
            parts.append(f"tags: {', '.join(clean_tags)}")
        if clean_imp:
            parts.append(f"feedback: {clean_imp}")
        add_memory(conn, user_id, " — ".join(parts), category="feedback", source="review", commit=False)
    elif rating >= 4:
        add_memory(
            conn,
            user_id,
            f"Enjoyed {order['restaurant_name']} ({rating}/5)",
            category="like",
            source="review",
            commit=False,
        )

    conn.commit()
    return {
        "id": rev["id"],
        "order_id": rev["order_id"],
        "restaurant_id": rev["restaurant_id"],
        "restaurant_name": order["restaurant_name"],
        "rating": int(rev["rating"]),
        "liked_dish_ids": list(rev["liked_dish_ids"] or []),
        "tags": list(rev["tags"] or []),
        "improvements": rev["improvements"],
        "created_at": rev["created_at"].isoformat(),
    }


def list_user_reviews_paginated(
    conn: Connection[dict[str, Any]], user_id: str, *, page: int = 1, page_size: int = 10
) -> dict[str, Any]:
    import math

    p = max(1, int(page or 1))
    ps = int(page_size or 10)
    if ps not in (5, 10, 20, 50):
        ps = 10
    with conn.cursor() as cur:
        cur.execute("SELECT COUNT(*)::int AS cnt FROM order_reviews WHERE user_id = %s", (user_id,))
        total_count = int(cur.fetchone()["cnt"])
        total_pages = max(1, math.ceil(total_count / ps)) if total_count > 0 else 1
        p = min(p, total_pages)
        offset = (p - 1) * ps
        cur.execute(
            """
            SELECT
                rv.id::text AS id,
                rv.order_id::text AS order_id,
                rv.restaurant_id,
                r.name AS restaurant_name,
                rv.rating,
                rv.liked_dish_ids,
                rv.tags,
                rv.improvements,
                rv.created_at
            FROM order_reviews rv
            JOIN restaurants r ON r.id = rv.restaurant_id
            WHERE rv.user_id = %s
            ORDER BY rv.created_at DESC
            LIMIT %s OFFSET %s
            """,
            (user_id, ps, offset),
        )
        rows = cur.fetchall()
    items = [
        {
            "id": r["id"],
            "order_id": r["order_id"],
            "restaurant_id": r["restaurant_id"],
            "restaurant_name": r["restaurant_name"],
            "rating": int(r["rating"]),
            "liked_dish_ids": list(r["liked_dish_ids"] or []),
            "tags": list(r["tags"] or []),
            "improvements": r["improvements"],
            "created_at": r["created_at"].isoformat(),
        }
        for r in rows
    ]
    return {"count": len(items), "reviews": items, "page": p, "page_size": ps, "total_count": total_count, "total_pages": total_pages}


def list_user_reviews(conn: Connection[dict[str, Any]], user_id: str) -> list[dict[str, Any]]:
    return list_user_reviews_paginated(conn, user_id, page=1, page_size=20)["reviews"]


# ---------------------------------------------------------------------------
# Usual Orders & System Prompt Memory Context (G2)
# ---------------------------------------------------------------------------
def get_usual_dishes(conn: Connection[dict[str, Any]], user_id: str) -> list[dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT
                oi.dish_id,
                oi.dish_name,
                r.name AS restaurant_name,
                r.id AS restaurant_id,
                COUNT(*)::int AS order_count
            FROM orders o
            JOIN order_items oi ON oi.order_id = o.id
            JOIN restaurants r ON r.id = o.restaurant_id
            WHERE o.user_id = %s AND o.status <> 'CANCELLED'
            GROUP BY oi.dish_id, oi.dish_name, r.name, r.id
            ORDER BY order_count DESC, oi.dish_name ASC
            LIMIT 5
            """,
            (user_id,),
        )
        return list(cur.fetchall())


def build_memory_context(conn: Connection[dict[str, Any]], user_id: str) -> str:
    """Format saved likes, dislikes, usual orders, past reviews & chat notes for Genie's system prompt."""
    lines = [f"- Current time (IST): {meal_slot_hint()}"]
    try:
        from app.services.profile_hub import list_restaurant_preferences

        favorites = list_favorites(conn, user_id)[:6]
        usuals = get_usual_dishes(conn, user_id)[:4]
        memories = list_memories(conn, user_id)[:MAX_PROMPT_MEMORIES]
        reviews = list_user_reviews(conn, user_id)[:5]
        rest_prefs = list_restaurant_preferences(conn, user_id)
    except Exception:
        return "\n".join(lines)

    if rest_prefs["liked"]:
        lines.append(
            "- Liked restaurants: "
            + ", ".join(f"{r['restaurant_name']} ({r['cuisine']})" for r in rest_prefs["liked"][:6])
        )
    if rest_prefs["disliked"]:
        lines.append(
            "- Disliked restaurants (avoid unless user explicitly asks): "
            + ", ".join(f"{r['restaurant_name']} ({r['restaurant_id']})" for r in rest_prefs["disliked"][:8])
        )

    if favorites:
        fav_str = ", ".join(
            f"{f['dish_name']} ({f['dish_id']} from {f['restaurant_name']}, ₹{f['price']})"
            for f in favorites
        )
        lines.append(f"- Saved/liked dishes: {fav_str}")
    if usuals:
        u_str = ", ".join(
            f"{u['dish_name']} from {u['restaurant_name']} ({u['order_count']}x)"
            for u in usuals
        )
        lines.append(f"- Past order usuals: {u_str}")
    if reviews:
        r_str = "; ".join(
            f"{rv['restaurant_name']} {rv['rating']}/5"
            + (f" ({', '.join(rv['tags'])})" if rv["tags"] else "")
            + (f" — \"{rv['improvements']}\"" if rv["improvements"] else "")
            for rv in reviews
        )
        lines.append(f"- Past ratings & feedback: {r_str}")
    if memories:
        m_str = "; ".join(f"[{m['category']}] {m['memory_text']}" for m in memories)
        lines.append(f"- Remembered chat preferences/notes: {m_str}")

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Persistent Chat Sessions & Messages
# ---------------------------------------------------------------------------
def ensure_chat_session(
    conn: Connection[dict[str, Any]],
    user_id: str,
    session_id: str | None,
    first_message: str = "",
) -> str:
    title = (first_message.strip()[:56] or "New chat")
    if _is_valid_uuid(session_id):
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id::text AS id FROM chat_sessions WHERE id = %s AND user_id = %s",
                (session_id, user_id),
            )
            existing = cur.fetchone()
            if existing:
                return existing["id"]
            # Guard against cross-user UUID collision (never fail with 500 or leak existence).
            cur.execute("SELECT 1 FROM chat_sessions WHERE id = %s", (session_id,))
            taken = cur.fetchone() is not None
        if not taken:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO chat_sessions (id, user_id, title) VALUES (%s, %s, %s) RETURNING id::text AS id",
                    (session_id, user_id, title),
                )
                sid = cur.fetchone()["id"]
            conn.commit()
            return sid

    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO chat_sessions (user_id, title) VALUES (%s, %s) RETURNING id::text AS id",
            (user_id, title),
        )
        sid = cur.fetchone()["id"]
    conn.commit()
    return sid


def save_session_confirmation_state(
    conn: Connection[dict[str, Any]],
    *,
    session_id: str,
    user_id: str,
    turn_index: int,
    pending_confirmation_id: str | None,
    pending_preview_turn: int | None,
    pending_requires_high_value: bool,
    pending_total: float | None,
    confirmation_acks: int,
    title: str | None = None,
) -> None:
    if not _is_valid_uuid(session_id):
        return
    cid = pending_confirmation_id if _is_valid_uuid(pending_confirmation_id) else None
    total_paise = int(round(pending_total * 100)) if pending_total is not None else None
    with conn.cursor() as cur:
        if title:
            cur.execute(
                """
                UPDATE chat_sessions
                SET title = CASE WHEN title = 'New chat' THEN %s ELSE title END,
                    turn_index = %s,
                    pending_confirmation_id = %s,
                    pending_preview_turn = %s,
                    pending_requires_high_value = %s,
                    pending_total_paise = %s,
                    confirmation_acks = %s,
                    updated_at = now()
                WHERE id = %s AND user_id = %s
                """,
                (
                    title[:56],
                    turn_index,
                    cid,
                    pending_preview_turn,
                    pending_requires_high_value,
                    total_paise,
                    confirmation_acks,
                    session_id,
                    user_id,
                ),
            )
        else:
            cur.execute(
                """
                UPDATE chat_sessions
                SET turn_index = %s,
                    pending_confirmation_id = %s,
                    pending_preview_turn = %s,
                    pending_requires_high_value = %s,
                    pending_total_paise = %s,
                    confirmation_acks = %s,
                    updated_at = now()
                WHERE id = %s AND user_id = %s
                """,
                (
                    turn_index,
                    cid,
                    pending_preview_turn,
                    pending_requires_high_value,
                    total_paise,
                    confirmation_acks,
                    session_id,
                    user_id,
                ),
            )
    conn.commit()


def append_chat_message(
    conn: Connection[dict[str, Any]],
    *,
    session_id: str,
    user_id: str,
    role: str,
    content: str,
    tool_trace: list[dict[str, Any]] | None = None,
    metrics: dict[str, Any] | None = None,
) -> None:
    if not _is_valid_uuid(session_id):
        return
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO chat_messages (session_id, user_id, role, content, tool_trace, metrics)
            VALUES (%s, %s, %s, %s, %s::jsonb, %s::jsonb)
            """,
            (
                session_id,
                user_id,
                role,
                content,
                json.dumps(tool_trace or [], ensure_ascii=False),
                json.dumps(metrics) if metrics is not None else None,
            ),
        )
        cur.execute("UPDATE chat_sessions SET updated_at = now() WHERE id = %s AND user_id = %s", (session_id, user_id))
    conn.commit()


def list_chat_sessions_paginated(
    conn: Connection[dict[str, Any]],
    user_id: str,
    *,
    page: int = 1,
    page_size: int = 10,
    q: str | None = None,
) -> dict[str, Any]:
    import math

    p = max(1, int(page or 1))
    ps = int(page_size or 10)
    if ps not in (5, 10, 20, 50):
        ps = 10
    conditions = ["s.user_id = %s"]
    params: list[Any] = [user_id]
    if q and q.strip():
        esc = q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        conditions.append(r"LOWER(s.title) LIKE LOWER(%s) ESCAPE '\'")
        params.append(f"%{esc}%")
    where_sql = " AND ".join(conditions)

    with conn.cursor() as cur:
        cur.execute(f"SELECT COUNT(*)::int AS cnt FROM chat_sessions s WHERE {where_sql}", tuple(params))
        total_count = int(cur.fetchone()["cnt"])
        total_pages = max(1, math.ceil(total_count / ps)) if total_count > 0 else 1
        p = min(p, total_pages)
        offset = (p - 1) * ps
        cur.execute(
            f"""
            SELECT
                s.id::text AS session_id,
                s.title,
                s.created_at,
                s.updated_at,
                (SELECT COUNT(*)::int FROM chat_messages m WHERE m.session_id = s.id) AS message_count
            FROM chat_sessions s
            WHERE {where_sql}
            ORDER BY s.updated_at DESC
            LIMIT %s OFFSET %s
            """,
            tuple(params + [ps, offset]),
        )
        rows = cur.fetchall()
    items = [
        {
            "session_id": r["session_id"],
            "title": r["title"],
            "message_count": int(r["message_count"]),
            "created_at": r["created_at"].isoformat(),
            "updated_at": r["updated_at"].isoformat(),
        }
        for r in rows
    ]
    return {"count": len(items), "sessions": items, "page": p, "page_size": ps, "total_count": total_count, "total_pages": total_pages}


def list_chat_sessions(conn: Connection[dict[str, Any]], user_id: str) -> list[dict[str, Any]]:
    return list_chat_sessions_paginated(conn, user_id, page=1, page_size=20)["sessions"]


def get_chat_session_detail(
    conn: Connection[dict[str, Any]], user_id: str, session_id: str
) -> dict[str, Any]:
    if not _is_valid_uuid(session_id):
        raise ValidationError("Invalid session_id format.")
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT
                id::text AS session_id,
                title,
                turn_index,
                pending_confirmation_id::text AS pending_confirmation_id,
                pending_preview_turn,
                pending_requires_high_value,
                pending_total_paise,
                confirmation_acks,
                created_at,
                updated_at
            FROM chat_sessions
            WHERE id = %s AND user_id = %s
            """,
            (session_id, user_id),
        )
        sess = cur.fetchone()
        if not sess:
            raise NotFoundError("Chat session not found.")

        cur.execute(
            """
            SELECT role, content, tool_trace, metrics, created_at
            FROM chat_messages
            WHERE session_id = %s AND user_id = %s
            ORDER BY id ASC
            LIMIT 100
            """,
            (session_id, user_id),
        )
        msgs = cur.fetchall()

    return {
        "session_id": sess["session_id"],
        "title": sess["title"],
        "turn_index": int(sess["turn_index"]),
        "pending_confirmation_id": sess["pending_confirmation_id"],
        "pending_preview_turn": sess["pending_preview_turn"],
        "pending_requires_high_value": bool(sess["pending_requires_high_value"]),
        "pending_total": round(int(sess["pending_total_paise"]) / 100, 2)
        if sess["pending_total_paise"] is not None
        else None,
        "confirmation_acks": int(sess["confirmation_acks"]),
        "created_at": sess["created_at"].isoformat(),
        "updated_at": sess["updated_at"].isoformat(),
        "messages": [
            {
                "role": m["role"],
                "content": m["content"],
                "tool_trace": m["tool_trace"] or [],
                "metrics": m["metrics"],
                "created_at": m["created_at"].isoformat(),
            }
            for m in msgs
        ],
    }


def delete_chat_session(conn: Connection[dict[str, Any]], user_id: str, session_id: str) -> None:
    if not _is_valid_uuid(session_id):
        return
    with conn.cursor() as cur:
        cur.execute("DELETE FROM chat_sessions WHERE id = %s AND user_id = %s", (session_id, user_id))
    conn.commit()
