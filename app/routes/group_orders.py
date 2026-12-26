"""Group Order REST endpoints + shareable `/group/{share_code}` page + Reorder suggestion."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Query, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app.auth.dependencies import AuthenticatedUser, get_current_user
from app.db import get_conn
from app.services import group_orders

router = APIRouter(tags=["group-orders"])
_STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


class CreateGroupOrderRequest(BaseModel):
    restaurant_id: str
    title: str | None = Field(default=None, max_length=80)
    payment_mode: str | None = None
    party_budget: float | None = Field(default=None, gt=0)
    member_budget: float | None = Field(default=None, gt=0)
    max_items_per_member: int | None = Field(default=None, ge=1, le=20)
    saved_group_id: str | None = None


class JoinGroupRequest(BaseModel):
    member_name: str = Field(..., min_length=1, max_length=60)
    diet: str = Field(default="nonveg")
    allergens: list[str] = Field(default_factory=list)


class GroupItemRequest(BaseModel):
    member_id: str
    dish_id: str
    quantity: int = Field(..., ge=0, le=20)


class MarkPaidRequest(BaseModel):
    is_paid: bool = True


@router.get("/group/{share_code}", include_in_schema=False)
def serve_group_page(share_code: str) -> FileResponse:
    _ = share_code
    return FileResponse(str(_STATIC_DIR / "group.html"))


@router.post("/api/group-orders", status_code=status.HTTP_201_CREATED)
def create_group(
    body: CreateGroupOrderRequest,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, Any]:
    with get_conn() as conn:
        return group_orders.create_group_order(
            conn,
            current_user,
            restaurant_id=body.restaurant_id,
            title=body.title,
            payment_mode=body.payment_mode,
            party_budget=body.party_budget,
            member_budget=body.member_budget,
            max_items_per_member=body.max_items_per_member,
            saved_group_id=body.saved_group_id,
        )


@router.get("/api/group-orders")
def my_groups(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=10, ge=5, le=50),
    status_filter: str | None = Query(default=None, alias="status"),
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, Any]:
    with get_conn() as conn:
        return group_orders.list_host_group_orders_paginated(
            conn,
            current_user,
            page=page,
            page_size=page_size,
            status_filter=status_filter,
        )


@router.get("/api/group-orders/{share_code}")
def get_group(
    share_code: str,
    member_id: str | None = Query(default=None),
) -> dict[str, Any]:
    with get_conn() as conn:
        return group_orders.get_group_order_view(conn, share_code, viewer_member_id=member_id)


@router.post("/api/group-orders/{share_code}/join", status_code=status.HTTP_201_CREATED)
def join_group(share_code: str, body: JoinGroupRequest) -> dict[str, Any]:
    with get_conn() as conn:
        return group_orders.join_group_order(
            conn,
            share_code,
            member_name=body.member_name,
            diet=body.diet,
            allergens=body.allergens,
        )


@router.post("/api/group-orders/{share_code}/items")
def update_group_item(share_code: str, body: GroupItemRequest) -> dict[str, Any]:
    with get_conn() as conn:
        return group_orders.set_group_item(
            conn,
            share_code,
            member_id=body.member_id,
            dish_id=body.dish_id,
            quantity=body.quantity,
        )


@router.post("/api/group-orders/{share_code}/members/{member_id}/pay")
def mark_paid(share_code: str, member_id: str, body: MarkPaidRequest) -> dict[str, Any]:
    with get_conn() as conn:
        return group_orders.mark_member_paid(conn, share_code, member_id, body.is_paid)


@router.post("/api/group-orders/{share_code}/place")
def finalize_group(
    share_code: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, Any]:
    with get_conn() as conn:
        return group_orders.place_group_order(conn, current_user, share_code)


@router.delete("/api/group-orders/{share_code}")
def cancel_group(
    share_code: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, Any]:
    with get_conn() as conn:
        return group_orders.cancel_group_order(conn, current_user, share_code)


@router.get("/api/suggestions/reorder")
def reorder_suggestion(
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, Any]:
    with get_conn() as conn:
        item = group_orders.get_reorder_suggestion(conn, current_user)
    return {"suggestion": item}
