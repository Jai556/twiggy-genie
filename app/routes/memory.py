"""REST routes for persistent chat history, favorites, preference memory (G2) & order reviews."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, status
from pydantic import BaseModel, Field

from app.agent.confirmation import session_store
from app.auth.dependencies import AuthenticatedUser, get_current_user
from app.db import get_conn
from app.services import memory

router = APIRouter(prefix="/api", tags=["memory"])


class FavoriteRequest(BaseModel):
    dish_id: str
    note: str = Field(default="", max_length=160)


class MemoryRequest(BaseModel):
    memory_text: str = Field(..., min_length=2, max_length=180)
    category: str = Field(default="preference")


class OrderReviewRequest(BaseModel):
    rating: int = Field(..., ge=1, le=5)
    liked_dish_ids: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    improvements: str = Field(default="", max_length=400)


# --- Persistent Chat History ---
@router.get("/chat/sessions")
def list_sessions(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=10, ge=5, le=50),
    q: str | None = Query(default=None),
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, Any]:
    with get_conn() as conn:
        return memory.list_chat_sessions_paginated(conn, current_user.id, page=page, page_size=page_size, q=q)


@router.get("/chat/sessions/{session_id}")
def get_session(
    session_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, Any]:
    with get_conn() as conn:
        return memory.get_chat_session_detail(conn, current_user.id, session_id)


@router.delete("/chat/sessions/{session_id}")
def remove_session(
    session_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, str]:
    session_store.reset(current_user.id, session_id)
    with get_conn() as conn:
        memory.delete_chat_session(conn, current_user.id, session_id)
    return {"status": "deleted", "session_id": session_id}


# --- Saved / Liked Dishes (Favorites) ---
@router.get("/favorites")
def get_favorites(current_user: AuthenticatedUser = Depends(get_current_user)) -> dict[str, Any]:
    with get_conn() as conn:
        favs = memory.list_favorites(conn, current_user.id)
    return {"count": len(favs), "favorites": favs}


@router.post("/favorites", status_code=status.HTTP_201_CREATED)
def save_favorite(
    body: FavoriteRequest,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, Any]:
    with get_conn() as conn:
        return memory.add_favorite(conn, current_user.id, body.dish_id, body.note)


@router.delete("/favorites/{dish_id}")
def unsave_favorite(
    dish_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, str]:
    with get_conn() as conn:
        memory.remove_favorite(conn, current_user.id, dish_id)
    return {"status": "removed", "dish_id": dish_id.upper()}


# --- Preference Memory ---
@router.get("/memories")
def get_memories(current_user: AuthenticatedUser = Depends(get_current_user)) -> dict[str, Any]:
    with get_conn() as conn:
        return {
            "memories": memory.list_memories(conn, current_user.id),
            "usuals": memory.get_usual_dishes(conn, current_user.id),
            "reviews": memory.list_user_reviews(conn, current_user.id),
        }


@router.post("/memories", status_code=status.HTTP_201_CREATED)
def create_memory(
    body: MemoryRequest,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, Any]:
    with get_conn() as conn:
        item = memory.add_memory(
            conn,
            current_user.id,
            body.memory_text,
            category=body.category,
            source="manual",
        )
    if item is None:
        return {"status": "ignored"}
    return item


@router.delete("/memories/{memory_id}")
def remove_memory(
    memory_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, str]:
    with get_conn() as conn:
        memory.delete_memory(conn, current_user.id, memory_id)
    return {"status": "deleted", "id": memory_id}


# --- Post-Delivery Ratings & Improvement Feedback ---
@router.get("/reviews/tags")
def review_tags() -> dict[str, list[str]]:
    return {"tags": list(memory.ALLOWED_REVIEW_TAGS)}


@router.post("/orders/{order_id}/review")
def rate_order(
    order_id: str,
    body: OrderReviewRequest,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, Any]:
    with get_conn() as conn:
        return memory.submit_order_review(
            conn,
            current_user.id,
            order_id,
            rating=body.rating,
            liked_dish_ids=body.liked_dish_ids,
            tags=body.tags,
            improvements=body.improvements,
        )


@router.get("/reviews")
def my_reviews(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=10, ge=5, le=50),
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, Any]:
    with get_conn() as conn:
        return memory.list_user_reviews_paginated(conn, current_user.id, page=page, page_size=page_size)
