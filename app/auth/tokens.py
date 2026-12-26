"""Thin JWT creation and verification.

Design choice (walkthrough-ready):
The JWT ONLY carries `sub` (user UUID), `is_eval`, `iat`, and `exp`.
It does NOT carry `diet`, `allergens`, or `budget` inside the token because:
1. JWT payloads are only base64-encoded (anyone can decode them).
2. We always load the user's current profile from Postgres on each request,
   so profile edits take effect immediately and deleted users lose access right away.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID

import jwt

from app.config import get_settings


def create_access_token(*, user_id: str | UUID, is_eval: bool = False) -> str:
    settings = get_settings()
    now = datetime.now(timezone.utc)
    hours = settings.eval_token_expire_hours if is_eval else settings.jwt_expire_hours
    payload: dict[str, Any] = {
        "sub": str(user_id),
        "is_eval": is_eval,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(hours=hours)).timestamp()),
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def decode_access_token(token: str) -> dict[str, Any]:
    settings = get_settings()
    payload: dict[str, Any] = jwt.decode(
        token,
        settings.jwt_secret,
        algorithms=[settings.jwt_algorithm],
        options={"require": ["sub", "exp", "iat"]},
    )
    # Validate UUID format early so malformed subjects never reach SQL.
    UUID(str(payload["sub"]))
    return payload
