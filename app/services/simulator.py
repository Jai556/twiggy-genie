"""Background order-status simulator (M2).

Advances active orders every `ORDER_SIM_INTERVAL_SECONDS` through:
    PLACED -> ACCEPTED -> PREPARING -> OUT_FOR_DELIVERY -> DELIVERED

Set ORDER_SIM_INTERVAL_SECONDS=0 to disable auto-advancing (e.g. in tests).
Manual stepping is always available via POST /api/orders/{order_id}/advance.
"""

from __future__ import annotations

import asyncio
import logging

from app.db import get_conn
from app.services.commerce import ORDER_LIFECYCLE, next_order_status

logger = logging.getLogger(__name__)


def advance_due_orders(min_age_seconds: int) -> int:
    """Advance any non-terminal order that has sat in its current status long enough."""
    if min_age_seconds <= 0:
        return 0
    active_statuses = list(ORDER_LIFECYCLE[:-1])  # all except DELIVERED
    updated = 0
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id::text AS id, status, payment_status, transaction_id::text AS transaction_id
                FROM orders
                WHERE status = ANY(%s)
                  AND updated_at <= now() - make_interval(secs => %s)
                FOR UPDATE SKIP LOCKED
                """,
                (active_statuses, min_age_seconds),
            )
            rows = cur.fetchall()
            for row in rows:
                nxt = next_order_status(row["status"])
                if nxt is not None:
                    new_pay = "COD_COLLECTED" if (nxt == "DELIVERED" and row.get("payment_status") == "COD_PENDING") else row.get("payment_status", "PENDING")
                    cur.execute(
                        "UPDATE orders SET status = %s, payment_status = %s, updated_at = now() WHERE id = %s",
                        (nxt, new_pay, row["id"]),
                    )
                    if nxt == "DELIVERED" and row.get("transaction_id") and row.get("payment_status") == "COD_PENDING":
                        cur.execute(
                            "UPDATE transactions SET status = 'COD_COLLECTED', updated_at = now() WHERE id = %s AND status = 'COD_PENDING'",
                            (row["transaction_id"],),
                        )
                    updated += 1
        conn.commit()
    return updated


async def run_simulator_loop(interval_seconds: int) -> None:
    """Periodically tick the order simulator until cancelled on server shutdown."""
    if interval_seconds <= 0:
        return
    logger.info("Order simulator enabled (interval=%ss)", interval_seconds)
    while True:
        await asyncio.sleep(interval_seconds)
        try:
            count = await asyncio.to_thread(advance_due_orders, interval_seconds)
            if count:
                logger.info("Order simulator advanced %s order(s)", count)
        except Exception:
            # Never let a transient DB hiccup kill the FastAPI background loop.
            logger.exception("Order simulator tick failed")
