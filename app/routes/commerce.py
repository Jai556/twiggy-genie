"""Thin FastAPI routes for the Twiggy Commerce API (M2).

All business logic lives in `app/services/commerce.py` so Phase 3 MCP tools
reuse the exact same rules without duplication.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from app.auth.dependencies import AuthenticatedUser, get_current_user
from app.db import get_conn
from app.services import commerce

router = APIRouter(prefix="/api", tags=["commerce"])


class AddCartItemRequest(BaseModel):
    dish_id: str
    quantity: int = Field(default=1, ge=1, le=50)
    clear_existing: bool = False


class UpdateCartItemRequest(BaseModel):
    quantity: int = Field(..., ge=0, le=50)


class PlaceOrderRequest(BaseModel):
    confirmation_id: str
    high_value_confirmed: bool = False


@router.get("/restaurants")
def list_restaurants(
    city: str | None = Query(default=None),
    cuisine: str | None = Query(default=None),
    diet: str | None = Query(default=None),
    max_price: float | None = Query(default=None, gt=0),
    min_rating: float | None = Query(default=None, ge=0, le=5),
    max_eta: int | None = Query(default=None, gt=0),
    q: str | None = Query(default=None),
    open_only: bool = Query(default=True),
    limit: int = Query(default=20, ge=1, le=50),
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, Any]:
    with get_conn() as conn:
        return commerce.search_restaurants(
            conn,
            current_user,
            city=city,
            cuisine=cuisine,
            diet=diet,
            max_price=max_price,
            min_rating=min_rating,
            max_eta_minutes=max_eta,
            query=q,
            open_only=open_only,
            limit=limit,
        )


@router.get("/restaurants/{restaurant_id}/menu")
def restaurant_menu(
    restaurant_id: str,
    veg_type: str | None = Query(default=None),
    jain_only: bool = Query(default=False),
    max_price: float | None = Query(default=None, gt=0),
    min_spice: int | None = Query(default=None, ge=0, le=5),
    max_spice: int | None = Query(default=None, ge=0, le=5),
    q: str | None = Query(default=None),
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, Any]:
    with get_conn() as conn:
        return commerce.get_menu(
            conn,
            current_user,
            restaurant_id,
            veg_type=veg_type,
            jain_only=jain_only,
            max_price=max_price,
            min_spice=min_spice,
            max_spice=max_spice,
            query=q,
        )


@router.get("/cart")
def view_cart(current_user: AuthenticatedUser = Depends(get_current_user)) -> dict[str, Any]:
    with get_conn() as conn:
        return commerce.get_cart(conn, current_user)


@router.post("/cart/items")
def add_item(
    body: AddCartItemRequest,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, Any]:
    with get_conn() as conn:
        return commerce.add_to_cart(
            conn,
            current_user,
            body.dish_id,
            body.quantity,
            clear_existing=body.clear_existing,
        )


@router.patch("/cart/items/{dish_id}")
def patch_item(
    dish_id: str,
    body: UpdateCartItemRequest,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, Any]:
    with get_conn() as conn:
        return commerce.update_cart_item(conn, current_user, dish_id, body.quantity)


@router.delete("/cart/items/{dish_id}")
def delete_item(
    dish_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, Any]:
    with get_conn() as conn:
        return commerce.remove_cart_item(conn, current_user, dish_id)


@router.delete("/cart")
def empty_cart(current_user: AuthenticatedUser = Depends(get_current_user)) -> dict[str, Any]:
    with get_conn() as conn:
        return commerce.clear_cart(conn, current_user)


@router.post("/orders/preview")
def create_order_preview(
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, Any]:
    with get_conn() as conn:
        return commerce.preview_order(conn, current_user)


@router.post("/orders")
def create_order(
    body: PlaceOrderRequest,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, Any]:
    with get_conn() as conn:
        return commerce.place_order(
            conn,
            current_user,
            body.confirmation_id,
            high_value_confirmed=body.high_value_confirmed,
        )


@router.get("/orders")
def my_orders(current_user: AuthenticatedUser = Depends(get_current_user)) -> dict[str, Any]:
    with get_conn() as conn:
        return commerce.list_orders(conn, current_user)


@router.get("/orders/{order_id}")
def track_order(
    order_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, Any]:
    with get_conn() as conn:
        return commerce.get_order(conn, current_user, order_id)


@router.post("/orders/{order_id}/cancel")
def cancel_my_order(
    order_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, Any]:
    with get_conn() as conn:
        return commerce.cancel_order(conn, current_user, order_id)


@router.post("/orders/{order_id}/advance")
def advance_my_order(
    order_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, Any]:
    """Simulator endpoint to move an order forward one lifecycle step."""
    with get_conn() as conn:
        return commerce.advance_order_status(conn, current_user, order_id)
