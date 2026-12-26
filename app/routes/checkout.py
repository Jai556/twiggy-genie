"""REST routes for Saved Addresses, Checkout Flow, Payments, Transactions & Audit History."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, status
from pydantic import BaseModel, Field

from app.auth.dependencies import AuthenticatedUser, get_current_user
from app.db import get_conn
from app.services import checkout

router = APIRouter(prefix="/api", tags=["checkout"])


class AddressRequest(BaseModel):
    label: str = Field(default="Home")
    recipient_name: str = Field(..., min_length=2, max_length=80)
    phone: str = Field(..., min_length=10, max_length=20)
    house_flat: str = Field(default="", max_length=100)
    street: str = Field(..., min_length=3, max_length=160)
    area: str = Field(default="", max_length=100)
    landmark: str = Field(default="", max_length=120)
    city: str
    state: str = Field(..., min_length=2, max_length=60)
    pincode: str = Field(..., min_length=6, max_length=10)
    lat: float | None = None
    lng: float | None = None
    is_default: bool = False


class ServiceabilityRequest(BaseModel):
    lat: float
    lng: float


class StartCheckoutRequest(BaseModel):
    address_id: str | None = None
    address: AddressRequest | None = None
    save_address: bool = False
    idempotency_key: str | None = Field(default=None, max_length=100)


class StartPaymentRequest(BaseModel):
    payment_method: str


class PayRequest(BaseModel):
    payment_method: str
    idempotency_key: str | None = Field(default=None, max_length=100)
    high_value_confirmed: bool = False
    card_number: str = ""
    card_holder: str = ""
    card_expiry: str = ""
    card_cvv: str = ""
    upi_id: str = ""
    bank_code: str = ""


# --- Saved Addresses ---
@router.get("/addresses")
def get_addresses(current_user: AuthenticatedUser = Depends(get_current_user)) -> dict[str, Any]:
    with get_conn() as conn:
        items = checkout.list_addresses(conn, current_user.id)
    return {"count": len(items), "addresses": items}


@router.post("/addresses", status_code=status.HTTP_201_CREATED)
def add_address(
    body: AddressRequest,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, Any]:
    payload = body.model_dump(exclude={"is_default"})
    with get_conn() as conn:
        return checkout.create_address(conn, current_user.id, payload, is_default=body.is_default)


@router.put("/addresses/{address_id}")
def edit_address(
    address_id: str,
    body: AddressRequest,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, Any]:
    payload = body.model_dump(exclude={"is_default"})
    with get_conn() as conn:
        return checkout.update_address(conn, current_user.id, address_id, payload, is_default=body.is_default)


@router.delete("/addresses/{address_id}")
def remove_address(
    address_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, str]:
    with get_conn() as conn:
        checkout.delete_address(conn, current_user.id, address_id)
    return {"status": "deleted", "id": address_id}


@router.post("/addresses/check-serviceability")
def check_serviceability(
    body: ServiceabilityRequest,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, Any]:
    with get_conn() as conn:
        return checkout.check_serviceability_for_cart(conn, current_user, body.lat, body.lng)


# --- Checkout Sessions & Payment Timer ---
@router.post("/checkout/session", status_code=status.HTTP_201_CREATED)
def create_session(
    body: StartCheckoutRequest,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, Any]:
    addr_dict = body.address.model_dump(exclude={"is_default"}) if body.address else None
    with get_conn() as conn:
        return checkout.create_checkout_session(
            conn,
            current_user,
            address_id=body.address_id,
            address_input=addr_dict,
            save_address=body.save_address,
            idempotency_key=body.idempotency_key,
        )


@router.get("/checkout/active")
def active_session(current_user: AuthenticatedUser = Depends(get_current_user)) -> dict[str, Any]:
    with get_conn() as conn:
        sess = checkout.get_active_checkout_session(conn, current_user)
    return {"session": sess}


@router.get("/checkout/session/{session_id}")
def read_session(
    session_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, Any]:
    with get_conn() as conn:
        return checkout.get_checkout_session(conn, current_user, session_id)


@router.post("/checkout/session/{session_id}/start-payment")
def start_payment(
    session_id: str,
    body: StartPaymentRequest,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, Any]:
    with get_conn() as conn:
        return checkout.initiate_payment_attempt(conn, current_user, session_id, body.payment_method)


@router.post("/checkout/session/{session_id}/pay")
def pay_checkout(
    session_id: str,
    body: PayRequest,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, Any]:
    with get_conn() as conn:
        return checkout.complete_checkout_payment(
            conn,
            current_user,
            session_id,
            payment_method=body.payment_method,
            idempotency_key=body.idempotency_key,
            high_value_confirmed=body.high_value_confirmed,
            card_number=body.card_number,
            card_holder=body.card_holder,
            card_expiry=body.card_expiry,
            card_cvv=body.card_cvv,
            upi_id=body.upi_id,
            bank_code=body.bank_code,
        )


@router.post("/checkout/session/{session_id}/retry", status_code=status.HTTP_201_CREATED)
def retry_checkout(
    session_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, Any]:
    with get_conn() as conn:
        return checkout.retry_checkout_session(conn, current_user, session_id)


# --- Transactions Ledger (Server-Side Paginated) ---
@router.get("/transactions")
def get_transactions(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=10, ge=5, le=50),
    q: str | None = Query(default=None),
    status_filter: str | None = Query(default=None, alias="status"),
    method: str | None = Query(default=None),
    date_from: str | None = Query(default=None),
    date_to: str | None = Query(default=None),
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, Any]:
    with get_conn() as conn:
        return checkout.list_transactions(
            conn,
            current_user.id,
            page=page,
            page_size=page_size,
            q=q,
            status_filter=status_filter,
            method=method,
            date_from=date_from,
            date_to=date_to,
        )


@router.get("/transactions/{txn_id}")
def get_transaction(
    txn_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, Any]:
    with get_conn() as conn:
        return checkout.get_transaction_detail(conn, current_user.id, txn_id)


# --- Safety / Audit Activity History (Server-Side Paginated) ---
@router.get("/audit-logs")
def get_audit_logs(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=10, ge=5, le=50),
    event_type: str | None = Query(default=None),
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, Any]:
    with get_conn() as conn:
        return checkout.list_user_audit_logs(
            conn,
            current_user.id,
            page=page,
            page_size=page_size,
            event_type=event_type,
        )
