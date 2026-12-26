"""REST routes for Profile Hub (stats, full order history, restaurant likes/dislikes & saved groups)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, status
from pydantic import BaseModel, Field

from app.auth.dependencies import AuthenticatedUser, get_current_user
from app.db import get_conn
from app.services import profile_hub

router = APIRouter(prefix="/api", tags=["profile-hub"])


class RestaurantPrefRequest(BaseModel):
    restaurant_id: str
    sentiment: str
    note: str = Field(default="", max_length=160)


class CreateSavedGroupRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=60)
    default_payment_mode: str = Field(default="INDIVIDUAL_PAYS")
    default_member_budget: float | None = Field(default=None, gt=0)
    default_party_budget: float | None = Field(default=None, gt=0)
    default_max_items: int | None = Field(default=None, ge=1, le=20)


class AddSavedMemberRequest(BaseModel):
    member_name: str = Field(..., min_length=1, max_length=60)
    diet: str = Field(default="nonveg")
    allergens: list[str] = Field(default_factory=list)


@router.get("/profile/overview")
def overview(current_user: AuthenticatedUser = Depends(get_current_user)) -> dict[str, Any]:
    with get_conn() as conn:
        return profile_hub.get_profile_overview(conn, current_user.id)


@router.get("/profile/order-history")
def order_history(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=10, ge=5, le=50),
    q: str | None = Query(default=None),
    status_filter: str | None = Query(default=None, alias="status"),
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, Any]:
    with get_conn() as conn:
        return profile_hub.get_order_history_paginated(
            conn,
            current_user.id,
            page=page,
            page_size=page_size,
            q=q,
            status_filter=status_filter,
        )


@router.get("/preferences/restaurants")
def get_rest_prefs(current_user: AuthenticatedUser = Depends(get_current_user)) -> dict[str, Any]:
    with get_conn() as conn:
        return profile_hub.list_restaurant_preferences(conn, current_user.id)


@router.post("/preferences/restaurants", status_code=status.HTTP_201_CREATED)
def save_rest_pref(
    body: RestaurantPrefRequest,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, Any]:
    with get_conn() as conn:
        return profile_hub.set_restaurant_preference(
            conn,
            current_user.id,
            body.restaurant_id,
            body.sentiment,
            body.note,
        )


@router.delete("/preferences/restaurants/{restaurant_id}")
def delete_rest_pref(
    restaurant_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, str]:
    with get_conn() as conn:
        profile_hub.remove_restaurant_preference(conn, current_user.id, restaurant_id)
    return {"status": "removed", "restaurant_id": restaurant_id.upper()}


@router.get("/saved-groups")
def get_saved_groups(current_user: AuthenticatedUser = Depends(get_current_user)) -> dict[str, Any]:
    with get_conn() as conn:
        groups = profile_hub.list_saved_groups(conn, current_user.id)
    return {"count": len(groups), "groups": groups}


@router.post("/saved-groups", status_code=status.HTTP_201_CREATED)
def create_saved_group(
    body: CreateSavedGroupRequest,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, Any]:
    with get_conn() as conn:
        return profile_hub.create_saved_group(
            conn,
            current_user.id,
            name=body.name,
            default_payment_mode=body.default_payment_mode,
            default_member_budget=body.default_member_budget,
            default_party_budget=body.default_party_budget,
            default_max_items=body.default_max_items,
        )


@router.delete("/saved-groups/{group_id}")
def delete_saved_group(
    group_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, str]:
    with get_conn() as conn:
        profile_hub.delete_saved_group(conn, current_user.id, group_id)
    return {"status": "deleted", "id": group_id}


@router.post("/saved-groups/{group_id}/members", status_code=status.HTTP_201_CREATED)
def add_member(
    group_id: str,
    body: AddSavedMemberRequest,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, Any]:
    with get_conn() as conn:
        return profile_hub.add_saved_group_member(
            conn,
            current_user.id,
            group_id,
            member_name=body.member_name,
            diet=body.diet,
            allergens=body.allergens,
        )


@router.delete("/saved-groups/{group_id}/members/{member_id}")
def remove_member(
    group_id: str,
    member_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, Any]:
    with get_conn() as conn:
        return profile_hub.remove_saved_group_member(conn, current_user.id, group_id, member_id)
