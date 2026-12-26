"""End-to-end Checkout, Saved Addresses, Payment Timer, and Transactions Ledger.

Security guarantees (strictly enforced in backend code):
1. NEVER stores raw card numbers, CVV codes, or expiry dates in Postgres or logs.
   Only non-sensitive brand + last 4 digits (e.g. `Visa •••• 4242`) are saved.
2. Payment countdown timer is backed by a real DB `expires_at` timestamp so refreshing
   the browser preserves the true remaining seconds and blocks expired submissions.
3. Idempotency keys + row-level locks (`FOR UPDATE`) guarantee double-clicks or page
   refreshes never create duplicate orders or duplicate transactions.
4. Every address, checkout session, order, and transaction is strictly scoped by `user_id`.
5. No live payment gateway is configured — all card/UPI/net-banking flows run honestly
   as sandbox/test transactions (`is_sandbox = True`).
"""

from __future__ import annotations

import json
import math
import re
from datetime import datetime, timezone
from typing import Any
from uuid import UUID, uuid4

from psycopg import Connection

from app.auth.city import get_city_center
from app.auth.dependencies import AuthenticatedUser
from app.auth.normalizers import normalize_city, paise_to_rupees
from app.services.audit import record_audit_event
from app.services.commerce import (
    MAX_DELIVERY_RADIUS_KM,
    _assert_cart_items_safe,
    _block_and_audit,
    _load_cart_raw,
    _snapshot_signature,
    get_order,
)
from app.services.errors import ConflictError, NotFoundError, ValidationError
from app.services.eta import delivery_eta_minutes, delivery_fee_paise, haversine_km
from app.services.guardrails import HIGH_VALUE_THRESHOLD_PAISE
from app.services.location import format_full_address, is_within_delivery_range

# Real server-side countdown timer for sandbox payment session (5 minutes).
CHECKOUT_TTL_SECONDS = 300
# 5% GST on food subtotal (transparently itemized on Review & Payment steps).
TAX_RATE = 0.05
# Cash on Delivery handling fee & eligibility cap.
COD_FEE_PAISE = 1500  # ₹15.00
COD_MAX_TOTAL_PAISE = 500_000  # ₹5,000.00

SUPPORTED_BANKS: dict[str, str] = {
    "HDFC": "HDFC Bank",
    "ICICI": "ICICI Bank",
    "SBI": "State Bank of India",
    "AXIS": "Axis Bank",
    "KOTAK": "Kotak Mahindra Bank",
}

_PINCODE_RE = re.compile(r"^\d{6}$")
_PHONE_DIGITS_RE = re.compile(r"\D+")
_UPI_RE = re.compile(r"^[a-zA-Z0-9._-]{2,256}@[a-zA-Z]{2,64}$")
_EXPIRY_RE = re.compile(r"^(0[1-9]|1[0-2])\s*/\s*(\d{2}|\d{4})$")
_CVV_RE = re.compile(r"^\d{3,4}$")


def _parse_uuid(val: str | None, field: str) -> str:
    try:
        return str(UUID(str(val or "").strip()))
    except (ValueError, TypeError) as exc:
        raise ValidationError(f"Invalid {field} format.") from exc


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _clean_page_params(page: int, page_size: int) -> tuple[int, int, int]:
    p = max(1, int(page or 1))
    ps = int(page_size or 10)
    if ps not in (5, 10, 20, 50):
        ps = 10
    offset = (p - 1) * ps
    return p, ps, offset


def _pagination_meta(page: int, page_size: int, total_count: int) -> dict[str, int]:
    total_pages = max(1, math.ceil(total_count / page_size)) if total_count > 0 else 1
    safe_page = min(page, total_pages)
    return {
        "page": safe_page,
        "page_size": page_size,
        "total_count": total_count,
        "total_pages": total_pages,
    }


def _gen_txn_ref() -> str:
    day = datetime.now(timezone.utc).strftime("%Y%m%d")
    return f"TXN-{day}-{uuid4().hex[:6].upper()}"


def _calc_tax_paise(subtotal_paise: int) -> int:
    return int(round(subtotal_paise * TAX_RATE))


# ---------------------------------------------------------------------------
# Payment input validators (stateless — NEVER persisted raw!)
# ---------------------------------------------------------------------------
def luhn_check(card_number: str) -> bool:
    digits = re.sub(r"\D+", "", card_number)
    if not (13 <= len(digits) <= 19) or len(set(digits)) == 1:
        return False
    total = 0
    reverse = digits[::-1]
    for i, ch in enumerate(reverse):
        n = int(ch)
        if i % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def detect_card_brand(digits: str) -> str:
    if digits.startswith("4"):
        return "Visa"
    if digits[:2] in ("34", "37"):
        return "Amex"
    if re.match(r"^(5[1-5]|2[2-7])", digits):
        return "Mastercard"
    if re.match(r"^(60|65|81|82|508)", digits):
        return "RuPay"
    return "Card"


def validate_card_details(
    *,
    card_number: str,
    card_holder: str,
    expiry: str,
    cvv: str,
) -> tuple[str, bool]:
    """Validate card inputs without retaining them.

    Returns `(masked_label, should_sandbox_decline)`.
    Test convention: valid Luhn card ending in `0002` triggers a deterministic sandbox decline.
    """
    holder = (card_holder or "").strip()
    if len(holder) < 2:
        raise ValidationError("Enter the cardholder name (at least 2 characters).")

    digits = re.sub(r"\D+", "", card_number or "")
    if not luhn_check(digits):
        raise ValidationError("Please enter a valid card number and try again.")

    m_exp = _EXPIRY_RE.match((expiry or "").strip())
    if not m_exp:
        raise ValidationError("Enter expiry in MM/YY format.")
    exp_month = int(m_exp.group(1))
    exp_year = int(m_exp.group(2))
    if exp_year < 100:
        exp_year += 2000
    now = datetime.now(timezone.utc)
    if (exp_year, exp_month) < (now.year, now.month):
        raise ValidationError("This card has expired. Use a valid future expiry date.")

    cvv_clean = (cvv or "").strip()
    if not _CVV_RE.match(cvv_clean):
        raise ValidationError("Enter a valid 3- or 4-digit CVV.")

    brand = detect_card_brand(digits)
    last4 = digits[-4:]
    label = f"{brand} •••• {last4}"
    should_decline = last4 == "0002"
    return label, should_decline


def validate_upi_id(upi_id: str) -> tuple[str, bool]:
    cleaned = (upi_id or "").strip().lower()
    if not _UPI_RE.match(cleaned):
        raise ValidationError("Enter a valid UPI ID (example: name@okhdfcbank).")
    should_decline = cleaned.startswith("fail@") or cleaned.startswith("decline@")
    return cleaned, should_decline


def validate_bank_code(bank_code: str) -> tuple[str, bool]:
    code = (bank_code or "").strip().upper()
    if code not in SUPPORTED_BANKS:
        raise ValidationError(f"Select a supported bank: {', '.join(SUPPORTED_BANKS.keys())}.")
    return f"{SUPPORTED_BANKS[code]} (Sandbox)", False


def validate_address_fields(
    conn: Connection[dict[str, Any]],
    *,
    label: str = "Home",
    recipient_name: str,
    phone: str,
    house_flat: str = "",
    street: str,
    area: str = "",
    landmark: str = "",
    city: str,
    state: str,
    pincode: str,
    lat: float | None = None,
    lng: float | None = None,
) -> dict[str, Any]:
    clean_label = (label or "Home").strip().title()
    if clean_label not in ("Home", "Work", "Other"):
        raise ValidationError("Address label must be Home, Work, or Other.")
    name = (recipient_name or "").strip()
    if len(name) < 2:
        raise ValidationError("Recipient name must be at least 2 characters.")
    phone_digits = _PHONE_DIGITS_RE.sub("", phone or "")
    if len(phone_digits) < 10 or len(phone_digits) > 13:
        raise ValidationError("Enter a valid 10-digit mobile number.")
    clean_phone = (phone or "").strip()[:20]
    clean_street = (street or "").strip()
    if len(clean_street) < 3:
        raise ValidationError("Enter a street or road name.")
    clean_state = (state or "").strip()
    if len(clean_state) < 2:
        raise ValidationError("Enter a valid state.")
    clean_pin = (pincode or "").strip()
    if not _PINCODE_RE.match(clean_pin):
        raise ValidationError("Enter a valid 6-digit PIN code.")
    try:
        clean_city = normalize_city(city)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc

    if lat is not None and lng is not None:
        final_lat, final_lng = float(lat), float(lng)
        if not (-90 <= final_lat <= 90 and -180 <= final_lng <= 180):
            raise ValidationError("Latitude/longitude out of valid range.")
    else:
        final_lat, final_lng = get_city_center(conn, clean_city)

    full_address = format_full_address(
        house_flat=house_flat,
        street=clean_street,
        area=area,
        landmark=landmark,
        city=f"{clean_city}, {clean_state}",
        pincode=clean_pin,
    )
    return {
        "label": clean_label,
        "recipient_name": name[:80],
        "phone": clean_phone,
        "house_flat": (house_flat or "").strip()[:100],
        "street": clean_street[:160],
        "area": (area or "").strip()[:100],
        "landmark": (landmark or "").strip()[:120],
        "city": clean_city,
        "state": clean_state[:60],
        "pincode": clean_pin,
        "full_address": full_address[:320],
        "lat": round(final_lat, 6),
        "lng": round(final_lng, 6),
    }


# ---------------------------------------------------------------------------
# 1. Saved Delivery Addresses CRUD & Serviceability
# ---------------------------------------------------------------------------
def _format_address(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "label": row["label"],
        "recipient_name": row["recipient_name"],
        "phone": row["phone"],
        "house_flat": row["house_flat"],
        "street": row["street"],
        "area": row["area"],
        "landmark": row["landmark"],
        "city": row["city"],
        "state": row["state"],
        "pincode": row["pincode"],
        "full_address": row["full_address"],
        "lat": float(row["lat"]),
        "lng": float(row["lng"]),
        "is_default": bool(row["is_default"]),
        "created_at": row["created_at"].isoformat(),
        "updated_at": row["updated_at"].isoformat(),
    }


def list_addresses(conn: Connection[dict[str, Any]], user_id: str) -> list[dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT id::text AS id, label, recipient_name, phone, house_flat, street, area,
                   landmark, city, state, pincode, full_address, lat, lng, is_default,
                   created_at, updated_at
            FROM saved_addresses
            WHERE user_id = %s
            ORDER BY is_default DESC, updated_at DESC
            """,
            (user_id,),
        )
        rows = cur.fetchall()
    return [_format_address(r) for r in rows]


def create_address(
    conn: Connection[dict[str, Any]],
    user_id: str,
    payload: dict[str, Any],
    is_default: bool = False,
) -> dict[str, Any]:
    addr = validate_address_fields(conn, **payload)
    with conn.cursor() as cur:
        if is_default:
            cur.execute("UPDATE saved_addresses SET is_default = false WHERE user_id = %s", (user_id,))
        cur.execute(
            """
            INSERT INTO saved_addresses (
                user_id, label, recipient_name, phone, house_flat, street, area,
                landmark, city, state, pincode, full_address, lat, lng, is_default
            )
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            RETURNING id::text AS id, label, recipient_name, phone, house_flat, street, area,
                      landmark, city, state, pincode, full_address, lat, lng, is_default,
                      created_at, updated_at
            """,
            (
                user_id,
                addr["label"],
                addr["recipient_name"],
                addr["phone"],
                addr["house_flat"],
                addr["street"],
                addr["area"],
                addr["landmark"],
                addr["city"],
                addr["state"],
                addr["pincode"],
                addr["full_address"],
                addr["lat"],
                addr["lng"],
                bool(is_default),
            ),
        )
        row = cur.fetchone()
    conn.commit()
    return _format_address(row)


def update_address(
    conn: Connection[dict[str, Any]],
    user_id: str,
    address_id: str,
    payload: dict[str, Any],
    is_default: bool | None = None,
) -> dict[str, Any]:
    aid = _parse_uuid(address_id, "address_id")
    addr = validate_address_fields(conn, **payload)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT is_default FROM saved_addresses WHERE id = %s AND user_id = %s FOR UPDATE",
            (aid, user_id),
        )
        existing = cur.fetchone()
        if not existing:
            raise NotFoundError("Saved address not found.")
        def_flag = bool(existing["is_default"]) if is_default is None else bool(is_default)
        if def_flag:
            cur.execute("UPDATE saved_addresses SET is_default = false WHERE user_id = %s", (user_id,))
        cur.execute(
            """
            UPDATE saved_addresses
            SET label=%s, recipient_name=%s, phone=%s, house_flat=%s, street=%s, area=%s,
                landmark=%s, city=%s, state=%s, pincode=%s, full_address=%s,
                lat=%s, lng=%s, is_default=%s, updated_at=now()
            WHERE id=%s AND user_id=%s
            RETURNING id::text AS id, label, recipient_name, phone, house_flat, street, area,
                      landmark, city, state, pincode, full_address, lat, lng, is_default,
                      created_at, updated_at
            """,
            (
                addr["label"],
                addr["recipient_name"],
                addr["phone"],
                addr["house_flat"],
                addr["street"],
                addr["area"],
                addr["landmark"],
                addr["city"],
                addr["state"],
                addr["pincode"],
                addr["full_address"],
                addr["lat"],
                addr["lng"],
                def_flag,
                aid,
                user_id,
            ),
        )
        row = cur.fetchone()
    conn.commit()
    return _format_address(row)


def delete_address(conn: Connection[dict[str, Any]], user_id: str, address_id: str) -> None:
    aid = _parse_uuid(address_id, "address_id")
    with conn.cursor() as cur:
        cur.execute("DELETE FROM saved_addresses WHERE id = %s AND user_id = %s", (aid, user_id))
        if cur.rowcount == 0:
            raise NotFoundError("Saved address not found.")
    conn.commit()


def check_serviceability_for_cart(
    conn: Connection[dict[str, Any]],
    user: AuthenticatedUser,
    lat: float,
    lng: float,
) -> dict[str, Any]:
    raw = _load_cart_raw(conn, user)
    if not raw["restaurant"]:
        return {
            "serviceable": True,
            "has_cart": False,
            "max_delivery_km": MAX_DELIVERY_RADIUS_KM,
        }
    with conn.cursor() as cur:
        cur.execute("SELECT lat, lng, name, city FROM restaurants WHERE id = %s", (raw["restaurant"]["id"],))
        rest = cur.fetchone()
    dist_km = haversine_km(lat, lng, float(rest["lat"]), float(rest["lng"]))
    max_prep = max((int(i.get("prep_minutes", 18)) for i in raw["items"]), default=18)
    eta = delivery_eta_minutes(max_prep, dist_km)
    fee = delivery_fee_paise(dist_km)
    return {
        "serviceable": is_within_delivery_range(dist_km),
        "has_cart": True,
        "restaurant_name": rest["name"],
        "restaurant_city": rest["city"],
        "distance_km": dist_km,
        "eta_minutes": eta,
        "delivery_fee": paise_to_rupees(fee),
        "max_delivery_km": MAX_DELIVERY_RADIUS_KM,
    }


# ---------------------------------------------------------------------------
# 2. Checkout Sessions & Real Server-Backed Countdown Timer
# ---------------------------------------------------------------------------
def _format_checkout_session(row: dict[str, Any], *, now_utc: datetime | None = None) -> dict[str, Any]:
    now = now_utc or datetime.now(timezone.utc)
    exp = row["expires_at"]
    exp_utc = exp if exp.tzinfo else exp.replace(tzinfo=timezone.utc)
    remaining = max(0, int((exp_utc - now).total_seconds()))
    status = row["status"]
    if status == "PENDING" and remaining == 0:
        status = "EXPIRED"
    return {
        "session_id": row["id"],
        "status": status,
        "confirmation_id": row["confirmation_id"],
        "restaurant_id": row["restaurant_id"],
        "address": row["address_snapshot"],
        "cart": row["cart_snapshot"],
        "subtotal": paise_to_rupees(int(row["subtotal_paise"])),
        "tax": paise_to_rupees(int(row["tax_paise"])),
        "tax_rate_pct": int(TAX_RATE * 100),
        "delivery_fee": paise_to_rupees(int(row["delivery_fee_paise"])),
        "cod_fee": paise_to_rupees(int(row["cod_fee_paise"])),
        "cod_fee_option": paise_to_rupees(COD_FEE_PAISE),
        "cod_max_total": paise_to_rupees(COD_MAX_TOTAL_PAISE),
        "discount": paise_to_rupees(int(row["discount_paise"])),
        "total": paise_to_rupees(int(row["total_paise"])),
        "total_paise": int(row["total_paise"]),
        "requires_high_value_confirm": int(row["total_paise"]) > HIGH_VALUE_THRESHOLD_PAISE,
        "high_value_threshold": paise_to_rupees(HIGH_VALUE_THRESHOLD_PAISE),
        "expires_at": exp_utc.isoformat(),
        "remaining_seconds": remaining,
        "order_id": row["order_id"],
        "created_at": row["created_at"].isoformat(),
        "is_sandbox_payment": True,
    }


def _expire_if_due(conn: Connection[dict[str, Any]], row: dict[str, Any]) -> dict[str, Any]:
    """Lazily mark overdue PENDING checkout sessions and their pending txns as EXPIRED."""
    now = datetime.now(timezone.utc)
    exp = row["expires_at"]
    exp_utc = exp if exp.tzinfo else exp.replace(tzinfo=timezone.utc)
    if row["status"] == "PENDING" and now >= exp_utc:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE checkout_sessions SET status = 'EXPIRED', updated_at = now() WHERE id = %s AND status = 'PENDING'",
                (row["id"],),
            )
            cur.execute(
                """
                UPDATE transactions
                SET status = 'EXPIRED', failure_reason = 'Payment session timer expired before completion.', updated_at = now()
                WHERE checkout_session_id = %s AND status IN ('INITIATED', 'PENDING')
                """,
                (row["id"],),
            )
        conn.commit()
        row = dict(row)
        row["status"] = "EXPIRED"
    return row


def create_checkout_session(
    conn: Connection[dict[str, Any]],
    user: AuthenticatedUser,
    *,
    address_id: str | None = None,
    address_input: dict[str, Any] | None = None,
    save_address: bool = False,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    """Validate cart & delivery address, snapshot fees+GST, and start a 5-min payment timer."""
    if idempotency_key:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id::text AS id, confirmation_id::text AS confirmation_id, restaurant_id,
                       address_snapshot, cart_snapshot, subtotal_paise, tax_paise, delivery_fee_paise,
                       cod_fee_paise, discount_paise, total_paise, status, expires_at,
                       order_id::text AS order_id, created_at
                FROM checkout_sessions
                WHERE user_id = %s AND idempotency_key = %s
                """,
                (user.id, idempotency_key.strip()[:100]),
            )
            existing = cur.fetchone()
            if existing:
                return _format_checkout_session(_expire_if_due(conn, existing))

    # Resolve & validate address
    if address_id:
        aid = _parse_uuid(address_id, "address_id")
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id::text AS id, label, recipient_name, phone, house_flat, street, area,
                       landmark, city, state, pincode, full_address, lat, lng, is_default,
                       created_at, updated_at
                FROM saved_addresses
                WHERE id = %s AND user_id = %s
                """,
                (aid, user.id),
            )
            addr_row = cur.fetchone()
            if not addr_row:
                raise NotFoundError("Saved address not found.")
        addr_snap = _format_address(addr_row)
    elif address_input:
        validated = validate_address_fields(conn, **address_input)
        if save_address:
            saved = create_address(conn, user.id, address_input, is_default=False)
            addr_snap = saved
        else:
            addr_snap = validated
    else:
        raise ValidationError("Select a saved delivery address or enter a new address.")

    raw = _load_cart_raw(conn, user)
    if not raw["items"] or not raw["restaurant"]:
        raise ConflictError("Your cart is empty. Add items before checking out.", code="EMPTY_CART")
    if not raw["restaurant"]["is_open"]:
        raise ConflictError(f"{raw['restaurant']['name']} is currently closed.", code="RESTAURANT_CLOSED")

    _assert_cart_items_safe(conn, user, raw["items"], "checkout_session")

    with conn.cursor() as cur:
        cur.execute("SELECT lat, lng FROM restaurants WHERE id = %s", (raw["restaurant"]["id"],))
        rest_coords = cur.fetchone()
    dist_km = haversine_km(addr_snap["lat"], addr_snap["lng"], float(rest_coords["lat"]), float(rest_coords["lng"]))
    if not is_within_delivery_range(dist_km):
        exc = ConflictError(
            f"{raw['restaurant']['name']} is {dist_km} km from this address, outside the {MAX_DELIVERY_RADIUS_KM:.0f} km delivery range.",
            code="OUT_OF_DELIVERY_RANGE",
        )
        _block_and_audit(conn, user_id=user.id, tool_name="checkout_session", exc=exc, metadata={"distance_km": dist_km})

    subtotal_paise = int(raw["subtotal_paise"])
    delivery_fee_paise_val = delivery_fee_paise(dist_km)
    tax_paise = _calc_tax_paise(subtotal_paise)
    discount_paise = 0
    total_paise = subtotal_paise + delivery_fee_paise_val + tax_paise - discount_paise
    max_prep = max(int(i.get("prep_minutes", 18)) for i in raw["items"]) if raw["items"] else 18
    eta_minutes = delivery_eta_minutes(max_prep, dist_km)

    cart_snapshot = {
        "restaurant": raw["restaurant"],
        "item_count": sum(int(i["quantity"]) for i in raw["items"]),
        "distance_km": dist_km,
        "eta_minutes": eta_minutes,
        "items": [
            {
                "dish_id": i["dish_id"],
                "name": i["name"],
                "veg_type": i["veg_type"],
                "spice_level": i["spice_level"],
                "quantity": int(i["quantity"]),
                "unit_price": paise_to_rupees(int(i["unit_price_paise"])),
                "unit_price_paise": int(i["unit_price_paise"]),
                "line_total": paise_to_rupees(int(i["line_total_paise"])),
                "serves_label": i.get("serves_label", "Serves 1"),
                "image_url": i.get("image_url", ""),
            }
            for i in raw["items"]
        ],
    }

    # Issue a matching SQL order_previews confirmation ticket linked to this checkout session.
    with conn.cursor() as cur:
        # Expire any prior open checkout session for this user so only one timer runs cleanly.
        cur.execute(
            """
            UPDATE checkout_sessions
            SET status = 'CANCELLED', updated_at = now()
            WHERE user_id = %s AND status = 'PENDING'
            """,
            (user.id,),
        )
        cur.execute(
            """
            UPDATE transactions
            SET status = 'CANCELLED', failure_reason = 'Superseded by a newer checkout session.', updated_at = now()
            WHERE user_id = %s AND status IN ('INITIATED', 'PENDING')
            """,
            (user.id,),
        )
        cur.execute(
            f"""
            INSERT INTO order_previews (
                user_id, restaurant_id, cart_snapshot, total_paise, eta_minutes,
                requires_high_value_confirm, expires_at
            )
            VALUES (%s, %s, %s::jsonb, %s, %s, %s, now() + interval '{CHECKOUT_TTL_SECONDS} seconds')
            RETURNING confirmation_id::text AS confirmation_id
            """,
            (
                user.id,
                raw["restaurant"]["id"],
                json.dumps(cart_snapshot),
                total_paise,
                eta_minutes,
                total_paise > HIGH_VALUE_THRESHOLD_PAISE,
            ),
        )
        cid = cur.fetchone()["confirmation_id"]

        cur.execute(
            f"""
            INSERT INTO checkout_sessions (
                user_id, confirmation_id, restaurant_id, address_snapshot, cart_snapshot,
                subtotal_paise, tax_paise, delivery_fee_paise, cod_fee_paise, discount_paise,
                total_paise, status, expires_at, idempotency_key
            )
            VALUES (%s, %s, %s, %s::jsonb, %s::jsonb, %s, %s, %s, 0, %s, %s, 'PENDING',
                    now() + interval '{CHECKOUT_TTL_SECONDS} seconds', %s)
            RETURNING id::text AS id, confirmation_id::text AS confirmation_id, restaurant_id,
                      address_snapshot, cart_snapshot, subtotal_paise, tax_paise, delivery_fee_paise,
                      cod_fee_paise, discount_paise, total_paise, status, expires_at,
                      order_id::text AS order_id, created_at
            """,
            (
                user.id,
                cid,
                raw["restaurant"]["id"],
                json.dumps(addr_snap),
                json.dumps(cart_snapshot),
                subtotal_paise,
                tax_paise,
                delivery_fee_paise_val,
                discount_paise,
                total_paise,
                idempotency_key.strip()[:100] if idempotency_key else None,
            ),
        )
        row = cur.fetchone()
    conn.commit()
    return _format_checkout_session(row)


def get_checkout_session(
    conn: Connection[dict[str, Any]], user: AuthenticatedUser, session_id: str
) -> dict[str, Any]:
    sid = _parse_uuid(session_id, "session_id")
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT id::text AS id, confirmation_id::text AS confirmation_id, restaurant_id,
                   address_snapshot, cart_snapshot, subtotal_paise, tax_paise, delivery_fee_paise,
                   cod_fee_paise, discount_paise, total_paise, status, expires_at,
                   order_id::text AS order_id, created_at
            FROM checkout_sessions
            WHERE id = %s AND user_id = %s
            """,
            (sid, user.id),
        )
        row = cur.fetchone()
    if not row:
        raise NotFoundError("Checkout session not found.")
    return _format_checkout_session(_expire_if_due(conn, row))


def get_active_checkout_session(
    conn: Connection[dict[str, Any]], user: AuthenticatedUser
) -> dict[str, Any] | None:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT id::text AS id, confirmation_id::text AS confirmation_id, restaurant_id,
                   address_snapshot, cart_snapshot, subtotal_paise, tax_paise, delivery_fee_paise,
                   cod_fee_paise, discount_paise, total_paise, status, expires_at,
                   order_id::text AS order_id, created_at
            FROM checkout_sessions
            WHERE user_id = %s AND status = 'PENDING'
            ORDER BY created_at DESC
            LIMIT 1
            """,
            (user.id,),
        )
        row = cur.fetchone()
    if not row:
        return None
    row = _expire_if_due(conn, row)
    return _format_checkout_session(row)


def initiate_payment_attempt(
    conn: Connection[dict[str, Any]],
    user: AuthenticatedUser,
    session_id: str,
    payment_method: str,
) -> dict[str, Any]:
    """Create or update an INITIATED transaction record when user enters the payment step."""
    sid = _parse_uuid(session_id, "session_id")
    method = (payment_method or "").strip().upper()
    if method not in ("CARD", "UPI", "COD", "NET_BANKING"):
        raise ValidationError("payment_method must be CARD, UPI, COD, or NET_BANKING.")

    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT id::text AS id, status, expires_at, subtotal_paise, tax_paise,
                   delivery_fee_paise, discount_paise, cart_snapshot
            FROM checkout_sessions
            WHERE id = %s AND user_id = %s
            FOR UPDATE
            """,
            (sid, user.id),
        )
        sess = cur.fetchone()
        if not sess:
            raise NotFoundError("Checkout session not found.")
        exp_utc = sess["expires_at"] if sess["expires_at"].tzinfo else sess["expires_at"].replace(tzinfo=timezone.utc)
        if sess["status"] != "PENDING" or datetime.now(timezone.utc) >= exp_utc:
            if sess["status"] == "PENDING":
                cur.execute("UPDATE checkout_sessions SET status='EXPIRED', updated_at=now() WHERE id=%s", (sid,))
                cur.execute("UPDATE transactions SET status='EXPIRED', updated_at=now() WHERE checkout_session_id=%s AND status IN ('INITIATED','PENDING')", (sid,))
                conn.commit()
            raise ConflictError("Payment session has expired. Please retry checkout.", code="CHECKOUT_EXPIRED")

        base_total = int(sess["subtotal_paise"]) + int(sess["tax_paise"]) + int(sess["delivery_fee_paise"]) - int(sess["discount_paise"])
        cod_fee = COD_FEE_PAISE if method == "COD" else 0
        final_total = base_total + cod_fee
        label = {"CARD": "Credit / Debit Card (Pending)", "UPI": "UPI (Pending)", "COD": "Cash on Delivery", "NET_BANKING": "Net Banking (Pending)"}[method]

        cur.execute(
            """
            SELECT id::text AS id FROM transactions
            WHERE checkout_session_id = %s AND user_id = %s AND status IN ('INITIATED', 'PENDING')
            ORDER BY created_at DESC LIMIT 1
            """,
            (sid, user.id),
        )
        existing_txn = cur.fetchone()
        if existing_txn:
            cur.execute(
                """
                UPDATE transactions
                SET payment_method=%s, payment_label=%s, amount_paise=%s, status='PENDING', updated_at=now()
                WHERE id=%s
                RETURNING id::text AS id, txn_ref, status
                """,
                (method, label, final_total, existing_txn["id"]),
            )
            txn = cur.fetchone()
        else:
            cur.execute(
                """
                INSERT INTO transactions (
                    txn_ref, user_id, checkout_session_id, payment_method, payment_label,
                    amount_paise, currency, status, is_sandbox, metadata
                )
                VALUES (%s,%s,%s,%s,%s,%s,'INR','INITIATED',true,%s::jsonb)
                RETURNING id::text AS id, txn_ref, status
                """,
                (
                    _gen_txn_ref(),
                    user.id,
                    sid,
                    method,
                    label,
                    final_total,
                    json.dumps({"restaurant_name": (sess["cart_snapshot"].get("restaurant") or {}).get("name", "")}),
                ),
            )
            txn = cur.fetchone()
    conn.commit()
    return {
        "transaction_id": txn["id"],
        "txn_ref": txn["txn_ref"],
        "status": txn["status"],
        "payment_method": method,
        "cod_fee": paise_to_rupees(cod_fee),
        "total": paise_to_rupees(final_total),
    }


def _record_failed_txn(
    conn: Connection[dict[str, Any]],
    *,
    user_id: str,
    session_id: str,
    method: str,
    label: str,
    amount_paise: int,
    reason: str,
    restaurant_name: str,
) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO transactions (
                txn_ref, user_id, checkout_session_id, payment_method, payment_label,
                amount_paise, currency, status, failure_reason, is_sandbox, metadata
            )
            VALUES (%s,%s,%s,%s,%s,%s,'INR','FAILED',%s,true,%s::jsonb)
            RETURNING id::text AS id, txn_ref
            """,
            (
                _gen_txn_ref(),
                user_id,
                session_id,
                method,
                label,
                amount_paise,
                reason[:220],
                json.dumps({"restaurant_name": restaurant_name}),
            ),
        )
        row = cur.fetchone()
    conn.commit()
    return row


def complete_checkout_payment(
    conn: Connection[dict[str, Any]],
    user: AuthenticatedUser,
    session_id: str,
    *,
    payment_method: str,
    idempotency_key: str | None = None,
    high_value_confirmed: bool = False,
    card_number: str = "",
    card_holder: str = "",
    card_expiry: str = "",
    card_cvv: str = "",
    upi_id: str = "",
    bank_code: str = "",
) -> dict[str, Any]:
    """Validate payment & timer atomically, create order + txn, and clear cart (idempotent)."""
    sid = _parse_uuid(session_id, "session_id")
    method = (payment_method or "").strip().upper()
    if method not in ("CARD", "UPI", "COD", "NET_BANKING"):
        raise ValidationError("Select a valid payment method: Card, UPI, Net Banking, or Cash on Delivery.")

    idem = (idempotency_key or "").strip()[:100] or None

    # Fast idempotency return if the exact same payment key already created an order.
    if idem:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT order_id::text AS order_id, id::text AS txn_id
                FROM transactions
                WHERE user_id = %s AND idempotency_key = %s AND order_id IS NOT NULL
                LIMIT 1
                """,
                (user.id, idem),
            )
            prev_txn = cur.fetchone()
        if prev_txn:
            order = get_order(conn, user, prev_txn["order_id"])
            txn = get_transaction_detail(conn, user.id, prev_txn["txn_id"])
            return {"order": order, "transaction": txn, "idempotent_replay": True}

    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT id::text AS id, confirmation_id::text AS confirmation_id, restaurant_id,
                   address_snapshot, cart_snapshot, subtotal_paise, tax_paise, delivery_fee_paise,
                   discount_paise, total_paise, status, expires_at, order_id::text AS order_id
            FROM checkout_sessions
            WHERE id = %s AND user_id = %s
            FOR UPDATE
            """,
            (sid, user.id),
        )
        sess = cur.fetchone()
        if not sess:
            raise NotFoundError("Checkout session not found.")

        # Idempotent replay if session already completed cleanly!
        if sess["status"] == "COMPLETED" and sess["order_id"]:
            order_id = sess["order_id"]
            cur.execute(
                "SELECT id::text AS id FROM transactions WHERE order_id = %s AND user_id = %s ORDER BY created_at DESC LIMIT 1",
                (order_id, user.id),
            )
            trow = cur.fetchone()
            conn.commit()
            return {
                "order": get_order(conn, user, order_id),
                "transaction": get_transaction_detail(conn, user.id, trow["id"]) if trow else None,
                "idempotent_replay": True,
            }

        exp_utc = sess["expires_at"] if sess["expires_at"].tzinfo else sess["expires_at"].replace(tzinfo=timezone.utc)
        if sess["status"] != "PENDING" or datetime.now(timezone.utc) >= exp_utc:
            if sess["status"] == "PENDING":
                cur.execute("UPDATE checkout_sessions SET status='EXPIRED', updated_at=now() WHERE id=%s", (sid,))
                cur.execute(
                    """
                    UPDATE transactions
                    SET status='EXPIRED', failure_reason='Payment session timer expired before completion.', updated_at=now()
                    WHERE checkout_session_id=%s AND status IN ('INITIATED', 'PENDING')
                    """,
                    (sid,),
                )
                conn.commit()
            raise ConflictError(
                "Your payment timer has expired. Start a new payment attempt to place this order.",
                code="CHECKOUT_EXPIRED",
            )

        base_total = (
            int(sess["subtotal_paise"])
            + int(sess["tax_paise"])
            + int(sess["delivery_fee_paise"])
            - int(sess["discount_paise"])
        )
        cod_fee = COD_FEE_PAISE if method == "COD" else 0
        final_total = base_total + cod_fee
        rest_name = (sess["cart_snapshot"].get("restaurant") or {}).get("name", "")

        if method == "COD" and final_total > COD_MAX_TOTAL_PAISE:
            raise ConflictError(
                f"Cash on Delivery is only available for orders up to ₹{COD_MAX_TOTAL_PAISE // 100}. Please pay via Card, UPI, or Net Banking.",
                code="COD_LIMIT_EXCEEDED",
            )
        if final_total > HIGH_VALUE_THRESHOLD_PAISE and not high_value_confirmed:
            raise ConflictError(
                f"This order totals ₹{paise_to_rupees(final_total)} (over ₹{HIGH_VALUE_THRESHOLD_PAISE // 100}). Please confirm the high-value acknowledgement checkbox to proceed.",
                code="HIGH_VALUE_CONFIRM_REQUIRED",
            )

        # Validate live cart still matches snapshot & passes guardrails + open check
        raw_cart = _load_cart_raw(conn, user)
        if (
            not raw_cart["items"]
            or not raw_cart["restaurant"]
            or raw_cart["restaurant"]["id"] != sess["restaurant_id"]
            or _snapshot_signature(raw_cart["items"]) != _snapshot_signature(sess["cart_snapshot"]["items"])
        ):
            raise ConflictError("Your cart changed after checkout started. Please go back and review your cart.", code="CART_CHANGED")
        if not raw_cart["restaurant"]["is_open"]:
            raise ConflictError(f"{rest_name or 'This restaurant'} is currently closed.", code="RESTAURANT_CLOSED")
        _assert_cart_items_safe(conn, user, raw_cart["items"], "checkout_pay")

        addr_snap = sess["address_snapshot"]
        cur.execute("SELECT lat, lng FROM restaurants WHERE id = %s", (sess["restaurant_id"],))
        rcoords = cur.fetchone()
        dist_km = haversine_km(addr_snap["lat"], addr_snap["lng"], float(rcoords["lat"]), float(rcoords["lng"]))
        if not is_within_delivery_range(dist_km):
            raise ConflictError("Selected delivery address is outside the 15 km delivery range.", code="OUT_OF_DELIVERY_RANGE")

    # Validate payment instrument strictly (ZERO sensitive card fields kept or logged!)
    try:
        if method == "CARD":
            payment_label, should_decline = validate_card_details(
                card_number=card_number,
                card_holder=card_holder,
                expiry=card_expiry,
                cvv=card_cvv,
            )
        elif method == "UPI":
            payment_label, should_decline = validate_upi_id(upi_id)
        elif method == "NET_BANKING":
            payment_label, should_decline = validate_bank_code(bank_code)
        else:
            payment_label, should_decline = "Cash on Delivery", False
    except ValidationError as exc:
        # Record a non-sensitive FAILED attempt so Transaction History reflects rejected payments accurately.
        safe_label = {"CARD": "Card (invalid details)", "UPI": "UPI (invalid ID)", "NET_BANKING": "Net Banking (invalid bank)", "COD": "Cash on Delivery"}[method]
        _record_failed_txn(
            conn,
            user_id=user.id,
            session_id=sid,
            method=method,
            label=safe_label,
            amount_paise=final_total,
            reason=exc.message,
            restaurant_name=rest_name,
        )
        raise

    if should_decline:
        reason = "Sandbox payment declined by test bank rule (use another card/UPI ID to succeed)."
        _record_failed_txn(
            conn,
            user_id=user.id,
            session_id=sid,
            method=method,
            label=payment_label,
            amount_paise=final_total,
            reason=reason,
            restaurant_name=rest_name,
        )
        raise ConflictError(reason, code="PAYMENT_DECLINED")

    txn_status = "COD_PENDING" if method == "COD" else "PAID"
    order_pay_status = "COD_PENDING" if method == "COD" else "PAID"

    # Re-lock & commit order + transaction + cart clear atomically!
    with conn.cursor() as cur:
        cur.execute(
            "SELECT status, expires_at FROM checkout_sessions WHERE id = %s AND user_id = %s FOR UPDATE",
            (sid, user.id),
        )
        locked = cur.fetchone()
        exp_utc = locked["expires_at"] if locked["expires_at"].tzinfo else locked["expires_at"].replace(tzinfo=timezone.utc)
        if locked["status"] != "PENDING" or datetime.now(timezone.utc) >= exp_utc:
            raise ConflictError("Your payment timer expired before completion.", code="CHECKOUT_EXPIRED")

        cid = sess["confirmation_id"]
        if cid:
            cur.execute("UPDATE order_previews SET used_at = now() WHERE confirmation_id = %s AND used_at IS NULL", (cid,))
        else:
            cur.execute(
                """
                INSERT INTO order_previews (
                    user_id, restaurant_id, cart_snapshot, total_paise, eta_minutes,
                    requires_high_value_confirm, expires_at, used_at
                )
                VALUES (%s, %s, %s::jsonb, %s, %s, %s, now() + interval '10 minutes', now())
                RETURNING confirmation_id::text AS confirmation_id
                """,
                (
                    user.id,
                    sess["restaurant_id"],
                    json.dumps(sess["cart_snapshot"]),
                    final_total,
                    int(sess["cart_snapshot"].get("eta_minutes", 25)),
                    final_total > HIGH_VALUE_THRESHOLD_PAISE,
                ),
            )
            cid = cur.fetchone()["confirmation_id"]

        txn_meta = {
            "restaurant_name": rest_name,
            "restaurant_id": sess["restaurant_id"],
            "subtotal": paise_to_rupees(int(sess["subtotal_paise"])),
            "tax": paise_to_rupees(int(sess["tax_paise"])),
            "delivery_fee": paise_to_rupees(int(sess["delivery_fee_paise"])),
            "cod_fee": paise_to_rupees(cod_fee),
            "items": sess["cart_snapshot"].get("items", []),
            "delivery_address": addr_snap["full_address"],
        }
        cur.execute(
            """
            INSERT INTO transactions (
                txn_ref, user_id, checkout_session_id, payment_method, payment_label,
                amount_paise, currency, status, is_sandbox, idempotency_key, metadata
            )
            VALUES (%s,%s,%s,%s,%s,%s,'INR',%s,true,%s,%s::jsonb)
            RETURNING id::text AS id, txn_ref
            """,
            (
                _gen_txn_ref(),
                user.id,
                sid,
                method,
                payment_label,
                final_total,
                txn_status,
                idem,
                json.dumps(txn_meta),
            ),
        )
        txn_row = cur.fetchone()
        txn_id = txn_row["id"]

        # Cancel superseded INITIATED/PENDING stub txns for this session cleanly so history isn't cluttered.
        cur.execute(
            """
            DELETE FROM transactions
            WHERE checkout_session_id = %s AND id <> %s AND status IN ('INITIATED', 'PENDING')
            """,
            (sid, txn_id),
        )

        cur.execute(
            """
            INSERT INTO orders (
                user_id, restaurant_id, confirmation_id, status, delivery_address,
                delivery_lat, delivery_lng, subtotal_paise, delivery_fee_paise,
                tax_paise, cod_fee_paise, discount_paise, total_paise, eta_minutes,
                payment_method, payment_status, transaction_id, recipient_name, recipient_phone
            )
            VALUES (%s,%s,%s,'PLACED',%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            RETURNING id::text AS id
            """,
            (
                user.id,
                sess["restaurant_id"],
                cid,
                addr_snap["full_address"],
                addr_snap["lat"],
                addr_snap["lng"],
                int(sess["subtotal_paise"]),
                int(sess["delivery_fee_paise"]),
                int(sess["tax_paise"]),
                cod_fee,
                int(sess["discount_paise"]),
                final_total,
                int(sess["cart_snapshot"].get("eta_minutes", 25)),
                method,
                order_pay_status,
                txn_id,
                addr_snap.get("recipient_name", ""),
                addr_snap.get("phone", ""),
            ),
        )
        order_id = cur.fetchone()["id"]

        for item in sess["cart_snapshot"]["items"]:
            cur.execute(
                """
                INSERT INTO order_items (order_id, dish_id, dish_name, unit_price_paise, quantity)
                VALUES (%s,%s,%s,%s,%s)
                """,
                (order_id, item["dish_id"], item["name"], int(item["unit_price_paise"]), int(item["quantity"])),
            )

        cur.execute("UPDATE transactions SET order_id = %s, updated_at = now() WHERE id = %s", (order_id, txn_id))
        cur.execute(
            """
            UPDATE checkout_sessions
            SET status='COMPLETED', cod_fee_paise=%s, total_paise=%s, order_id=%s,
                high_value_confirmed=%s, updated_at=now()
            WHERE id=%s
            """,
            (cod_fee, final_total, order_id, bool(high_value_confirmed), sid),
        )

        # Clear cart safely
        cur.execute("SELECT id::text AS cart_id FROM carts WHERE user_id = %s FOR UPDATE", (user.id,))
        cart_row = cur.fetchone()
        if cart_row:
            cur.execute("DELETE FROM cart_items WHERE cart_id = %s", (cart_row["cart_id"],))
            cur.execute("UPDATE carts SET restaurant_id = NULL, updated_at = now() WHERE id = %s", (cart_row["cart_id"],))

        record_audit_event(
            conn,
            user_id=user.id,
            event_type="ORDER_PLACED",
            tool_name="checkout_pay",
            allowed=True,
            metadata={"order_id": order_id, "txn_ref": txn_row["txn_ref"], "method": method, "total_paise": final_total},
            commit=False,
        )
    conn.commit()
    return {
        "order": get_order(conn, user, order_id),
        "transaction": get_transaction_detail(conn, user.id, txn_id),
        "idempotent_replay": False,
    }


def retry_checkout_session(
    conn: Connection[dict[str, Any]], user: AuthenticatedUser, session_id: str
) -> dict[str, Any]:
    """Create a fresh 5-minute checkout session reusing the previous validated address."""
    sid = _parse_uuid(session_id, "session_id")
    with conn.cursor() as cur:
        cur.execute(
            "SELECT address_snapshot FROM checkout_sessions WHERE id = %s AND user_id = %s",
            (sid, user.id),
        )
        old = cur.fetchone()
    if not old:
        raise NotFoundError("Checkout session not found.")
    addr = old["address_snapshot"]
    return create_checkout_session(
        conn,
        user,
        address_input={
            "label": addr.get("label", "Home"),
            "recipient_name": addr.get("recipient_name", "Customer"),
            "phone": addr.get("phone", ""),
            "house_flat": addr.get("house_flat", ""),
            "street": addr.get("street", ""),
            "area": addr.get("area", ""),
            "landmark": addr.get("landmark", ""),
            "city": addr.get("city", user.city),
            "state": addr.get("state", "Karnataka"),
            "pincode": addr.get("pincode", "560001"),
            "lat": addr.get("lat"),
            "lng": addr.get("lng"),
        },
        save_address=False,
    )


# ---------------------------------------------------------------------------
# 3. Transactions Ledger & Server-Side Paginated History
# ---------------------------------------------------------------------------
def _format_txn(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "txn_ref": row["txn_ref"],
        "order_id": row["order_id"],
        "checkout_session_id": row["checkout_session_id"],
        "payment_method": row["payment_method"],
        "payment_label": row["payment_label"],
        "amount": paise_to_rupees(int(row["amount_paise"])),
        "currency": row["currency"],
        "status": row["status"],
        "failure_reason": row["failure_reason"] or "",
        "is_sandbox": bool(row["is_sandbox"]),
        "metadata": row["metadata"] or {},
        "restaurant_name": row.get("restaurant_name") or (row["metadata"] or {}).get("restaurant_name") or "",
        "order_status": row.get("order_status"),
        "created_at": row["created_at"].isoformat(),
        "updated_at": row["updated_at"].isoformat(),
    }


def list_transactions(
    conn: Connection[dict[str, Any]],
    user_id: str,
    *,
    page: int = 1,
    page_size: int = 10,
    q: str | None = None,
    status_filter: str | None = None,
    method: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
) -> dict[str, Any]:
    p, ps, _ = _clean_page_params(page, page_size)
    conditions = ["t.user_id = %s"]
    params: list[Any] = [user_id]

    if status_filter and status_filter.strip():
        conditions.append("t.status = %s")
        params.append(status_filter.strip().upper())
    if method and method.strip():
        conditions.append("t.payment_method = %s")
        params.append(method.strip().upper())
    if q and q.strip():
        like = f"%{_escape_like(q.strip())}%"
        conditions.append(
            r"(LOWER(t.txn_ref) LIKE LOWER(%s) ESCAPE '\' "
            r"OR LOWER(COALESCE(t.payment_label,'')) LIKE LOWER(%s) ESCAPE '\' "
            r"OR LOWER(COALESCE(r.name,'')) LIKE LOWER(%s) ESCAPE '\' "
            r"OR COALESCE(t.order_id::text,'') LIKE %s ESCAPE '\')"
        )
        params.extend([like, like, like, like])
    if date_from and date_from.strip():
        conditions.append("t.created_at >= %s::date")
        params.append(date_from.strip())
    if date_to and date_to.strip():
        conditions.append("t.created_at < (%s::date + interval '1 day')")
        params.append(date_to.strip())

    where_sql = " AND ".join(conditions)
    with conn.cursor() as cur:
        cur.execute(
            f"""
            SELECT COUNT(*)::int AS cnt
            FROM transactions t
            LEFT JOIN orders o ON o.id = t.order_id
            LEFT JOIN restaurants r ON r.id = o.restaurant_id
            WHERE {where_sql}
            """,
            tuple(params),
        )
        total_count = int(cur.fetchone()["cnt"])
        meta = _pagination_meta(p, ps, total_count)
        offset = (meta["page"] - 1) * ps

        cur.execute(
            f"""
            SELECT t.id::text AS id, t.txn_ref, t.order_id::text AS order_id,
                   t.checkout_session_id::text AS checkout_session_id,
                   t.payment_method, t.payment_label, t.amount_paise, t.currency,
                   t.status, t.failure_reason, t.is_sandbox, t.metadata,
                   t.created_at, t.updated_at,
                   r.name AS restaurant_name, o.status AS order_status
            FROM transactions t
            LEFT JOIN orders o ON o.id = t.order_id
            LEFT JOIN restaurants r ON r.id = o.restaurant_id
            WHERE {where_sql}
            ORDER BY t.created_at DESC
            LIMIT %s OFFSET %s
            """,
            tuple(params + [ps, offset]),
        )
        rows = cur.fetchall()

    return {"items": [_format_txn(r) for r in rows], **meta}


def get_transaction_detail(
    conn: Connection[dict[str, Any]], user_id: str, txn_id: str
) -> dict[str, Any]:
    tid = _parse_uuid(txn_id, "transaction_id")
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT t.id::text AS id, t.txn_ref, t.order_id::text AS order_id,
                   t.checkout_session_id::text AS checkout_session_id,
                   t.payment_method, t.payment_label, t.amount_paise, t.currency,
                   t.status, t.failure_reason, t.is_sandbox, t.metadata,
                   t.created_at, t.updated_at,
                   r.name AS restaurant_name, o.status AS order_status
            FROM transactions t
            LEFT JOIN orders o ON o.id = t.order_id
            LEFT JOIN restaurants r ON r.id = o.restaurant_id
            WHERE t.id = %s AND t.user_id = %s
            """,
            (tid, user_id),
        )
        row = cur.fetchone()
    if not row:
        raise NotFoundError("Transaction not found.")
    return _format_txn(row)


def list_user_audit_logs(
    conn: Connection[dict[str, Any]],
    user_id: str,
    *,
    page: int = 1,
    page_size: int = 10,
    event_type: str | None = None,
) -> dict[str, Any]:
    p, ps, _ = _clean_page_params(page, page_size)
    conditions = ["user_id = %s"]
    params: list[Any] = [user_id]
    if event_type and event_type.strip():
        conditions.append("event_type = %s")
        params.append(event_type.strip().upper())
    where_sql = " AND ".join(conditions)

    with conn.cursor() as cur:
        cur.execute(f"SELECT COUNT(*)::int AS cnt FROM audit_logs WHERE {where_sql}", tuple(params))
        total_count = int(cur.fetchone()["cnt"])
        meta = _pagination_meta(p, ps, total_count)
        offset = (meta["page"] - 1) * ps
        cur.execute(
            f"""
            SELECT id, event_type, tool_name, allowed, reason, metadata, created_at
            FROM audit_logs
            WHERE {where_sql}
            ORDER BY created_at DESC, id DESC
            LIMIT %s OFFSET %s
            """,
            tuple(params + [ps, offset]),
        )
        rows = cur.fetchall()
    return {
        "items": [
            {
                "id": int(r["id"]),
                "event_type": r["event_type"],
                "tool_name": r["tool_name"] or "",
                "allowed": bool(r["allowed"]),
                "reason": r["reason"] or "",
                "metadata": r["metadata"] or {},
                "created_at": r["created_at"].isoformat(),
            }
            for r in rows
        ],
        **meta,
    }
