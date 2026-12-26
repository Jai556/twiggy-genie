"""Audit logging helper writing security and guardrail events to `twiggy.audit_logs`.

Important Postgres subtlety (great walkthrough point!):
When a guardrail blocks `add_to_cart` or `place_order`, we must COMMIT the audit
log entry (or insert it in its own transaction) instead of letting an exception
roll it back along with the rejected action.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from psycopg import Connection

logger = logging.getLogger(__name__)


def record_audit_event(
    conn: Connection[dict[str, Any]],
    *,
    user_id: str | None,
    event_type: str,
    tool_name: str | None = None,
    allowed: bool,
    reason: str | None = None,
    metadata: dict[str, Any] | None = None,
    commit: bool = False,
) -> None:
    """Persist an audit log row; never crashes the user flow if logging fails."""
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO audit_logs (user_id, event_type, tool_name, allowed, reason, metadata)
                VALUES (%s, %s, %s, %s, %s, %s::jsonb)
                """,
                (
                    user_id,
                    event_type,
                    tool_name,
                    allowed,
                    reason,
                    json.dumps(metadata or {}),
                ),
            )
        if commit:
            conn.commit()
    except Exception:
        logger.exception("Failed to write audit log event=%s", event_type)
        try:
            conn.rollback()
        except Exception:
            pass
