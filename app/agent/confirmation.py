"""Code-side conversation state and explicit-confirmation gates for Genie (M4 + M5).

Why enforce confirmation here in Python *in addition* to SQL?
- SQL (`commerce.place_order`) guarantees a `confirmation_id` exists, is unexpired,
  is single-use, and matches the live cart.
- This module guarantees the LLM cannot call `preview_order` AND `place_order` in
  the same turn, and cannot lie about `high_value_confirmed=True` before the user
  actually confirms a ₹2,000+ order across separate messages!
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

SESSION_TTL_SECONDS = 3600  # 1 hour idle expiry
MAX_HISTORY_MESSAGES = 30

_CONFIRM_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^\s*(yes|yep|yeah|yup|ok|okay|sure|confirm|confirmed|go ahead|place it|place order|proceed|do it|book it|order it)\b", re.I),
    re.compile(r"\b(yes,?\s*(please|confirm|go ahead|place|proceed|order))\b", re.I),
    re.compile(r"\b(haan|ha|theek hai|thik hai|kar do|kardo|confirm kar|bhej do|order kar do)\b", re.I),  # Hinglish support
)

_CANCEL_WORDS = re.compile(
    r"\b(no|nope|don't|do not|cancel|stop|wait|hold on|change|swap|never mind|nahi|nahin|ruko|mat karo|rehna do)\b",
    re.I,
)


def is_explicit_confirmation(text: str) -> bool:
    """Return True only when the user message clearly approves placing an order."""
    cleaned = text.strip()
    if not cleaned:
        return False
    if _CANCEL_WORDS.search(cleaned):
        return False
    return any(pat.search(cleaned) for pat in _CONFIRM_PATTERNS)


@dataclass
class AgentSession:
    session_id: str
    user_id: str
    messages: list[dict[str, Any]] = field(default_factory=list)
    turn_index: int = 0
    # Pending confirmation ticket issued by `preview_order`.
    pending_confirmation_id: str | None = None
    pending_preview_turn: int | None = None
    pending_requires_high_value: bool = False
    pending_total: float | None = None
    # Tracks how many separate user confirmation messages arrived AFTER preview.
    confirmation_acks: int = 0
    last_active: float = field(default_factory=time.time)

    def record_preview(
        self,
        *,
        confirmation_id: str,
        requires_high_value: bool,
        total: float,
    ) -> None:
        self.pending_confirmation_id = confirmation_id
        self.pending_preview_turn = self.turn_index
        self.pending_requires_high_value = requires_high_value
        self.pending_total = total
        self.confirmation_acks = 0

    def clear_preview(self) -> None:
        self.pending_confirmation_id = None
        self.pending_preview_turn = None
        self.pending_requires_high_value = False
        self.pending_total = None
        self.confirmation_acks = 0

    def register_user_turn(self, text: str) -> None:
        self.turn_index += 1
        self.last_active = time.time()
        if self.pending_confirmation_id and self.pending_preview_turn is not None:
            if self.turn_index > self.pending_preview_turn and is_explicit_confirmation(text):
                self.confirmation_acks += 1
            elif _CANCEL_WORDS.search(text):
                self.confirmation_acks = 0

    def check_place_order_gate(self, confirmation_id: str) -> tuple[bool, str | None, bool]:
        """Validate whether Genie is allowed to call `place_order` on this turn.

        Returns (allowed, error_message_if_blocked, allow_high_value_flag).
        """
        if not self.pending_confirmation_id or self.pending_confirmation_id != confirmation_id:
            return (
                False,
                "[CONFIRMATION_REQUIRED] Call preview_order first and show the cart summary to the user before placing an order.",
                False,
            )
        if self.pending_preview_turn == self.turn_index:
            return (
                False,
                "[USER_CONFIRMATION_REQUIRED] Preview was just generated in this turn. Show the summary to the user and wait for them to say yes before calling place_order.",
                False,
            )
        if self.confirmation_acks < 1:
            return (
                False,
                "[USER_CONFIRMATION_REQUIRED] The user has not explicitly confirmed this preview yet. Ask them to reply 'yes' to place the order.",
                False,
            )
        if self.pending_requires_high_value and self.confirmation_acks < 2:
            total_str = f"₹{self.pending_total}" if self.pending_total is not None else "over ₹2,000"
            return (
                False,
                f"[HIGH_VALUE_RECONFIRM_REQUIRED] This order totals {total_str} (above ₹2,000). Ask the user to explicitly confirm one more time before placing the order.",
                False,
            )
        return True, None, self.pending_requires_high_value

    def trim_history(self) -> None:
        if len(self.messages) <= MAX_HISTORY_MESSAGES:
            return
        # Keep trimming from the front until we land on a clean user message boundary.
        trimmed = self.messages[-MAX_HISTORY_MESSAGES:]
        for idx, msg in enumerate(trimmed):
            if msg.get("role") == "user":
                self.messages = trimmed[idx:]
                return
        self.messages = trimmed


class SessionStore:
    """In-memory session store strictly scoped by `(user_id, session_id)`."""

    def __init__(self) -> None:
        self._sessions: dict[tuple[str, str], AgentSession] = {}

    def _evict_expired(self) -> None:
        cutoff = time.time() - SESSION_TTL_SECONDS
        expired = [k for k, v in self._sessions.items() if v.last_active < cutoff]
        for key in expired:
            del self._sessions[key]

    def get_or_create(self, user_id: str, session_id: str | None = None) -> AgentSession:
        self._evict_expired()
        sid = (session_id or "").strip() or str(uuid4())
        key = (user_id, sid)
        session = self._sessions.get(key)
        if session is None:
            session = AgentSession(session_id=sid, user_id=user_id)
            self._sessions[key] = session
        session.last_active = time.time()
        return session

    def reset(self, user_id: str, session_id: str) -> None:
        self._sessions.pop((user_id, session_id), None)


session_store = SessionStore()
