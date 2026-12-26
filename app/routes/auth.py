"""User authentication & profile routes (M1): register, login, me, update profile."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from psycopg import errors as pg_errors
from pydantic import BaseModel, Field

from app.auth.city import get_city_center
from app.auth.dependencies import AuthenticatedUser, get_current_user, load_authenticated_user
from app.auth.normalizers import (
    normalize_allergens,
    normalize_city,
    normalize_diet,
    rupees_to_paise,
)
from app.auth.passwords import hash_password, verify_password
from app.auth.tokens import create_access_token
from app.db import get_conn
from app.services.location import format_full_address

router = APIRouter(prefix="/api/auth", tags=["auth"])

_VALID_LABELS = {"Home", "Work", "Other"}


def _clean_label(raw: str | None) -> str:
    val = (raw or "Home").strip().title()
    return val if val in _VALID_LABELS else "Home"


def _clean_phone(raw: str | None) -> str:
    val = (raw or "").strip()
    if not val:
        return ""
    digits = "".join(ch for ch in val if ch.isdigit())
    if len(digits) < 10 or len(digits) > 13:
        raise HTTPException(
            status_code=400,
            detail="Please enter a valid 10-digit phone number (with optional +91 prefix).",
        )
    return val[:20]


def _clean_avatar_url(raw: str | None) -> str:
    val = (raw or "").strip()
    if not val:
        return ""
    # Allow only safe compressed raster image data URLs (blocks SVG/JS XSS).
    if not val.startswith(("data:image/jpeg;base64,", "data:image/png;base64,", "data:image/webp;base64,")):
        raise HTTPException(
            status_code=400,
            detail="Profile photo must be a JPEG, PNG, or WebP image.",
        )
    if len(val) > 360_000:
        raise HTTPException(
            status_code=400,
            detail="Profile photo is too large (max ~250 KB after compression).",
        )
    return val


class RegisterRequest(BaseModel):
    email: str = Field(..., min_length=3)
    password: str = Field(..., min_length=8, max_length=128)
    address: str = Field(default="", max_length=300)
    house_flat: str = Field(default="", max_length=120)
    street: str = Field(default="", max_length=160)
    area: str = Field(default="", max_length=120)
    landmark: str = Field(default="", max_length=160)
    pincode: str = Field(default="", max_length=12)
    address_label: str = Field(default="Home", max_length=20)
    city: str
    lat: float | None = Field(default=None, ge=-90, le=90)
    lng: float | None = Field(default=None, ge=-180, le=180)
    diet: str = Field(default="veg")
    allergens: list[str] = Field(default_factory=list)
    default_budget: float | None = Field(default=None, gt=0)
    phone: str = Field(default="", max_length=20)
    avatar_url: str = Field(default="", max_length=360000)


class LoginRequest(BaseModel):
    email: str
    password: str


class UpdateProfileRequest(BaseModel):
    address: str | None = Field(default=None, max_length=300)
    house_flat: str | None = Field(default=None, max_length=120)
    street: str | None = Field(default=None, max_length=160)
    area: str | None = Field(default=None, max_length=120)
    landmark: str | None = Field(default=None, max_length=160)
    pincode: str | None = Field(default=None, max_length=12)
    address_label: str | None = Field(default=None, max_length=20)
    city: str | None = None
    lat: float | None = Field(default=None, ge=-90, le=90)
    lng: float | None = Field(default=None, ge=-180, le=180)
    diet: str | None = None
    allergens: list[str] | None = None
    default_budget: float | None = Field(default=None, gt=0)
    phone: str | None = Field(default=None, max_length=20)
    avatar_url: str | None = Field(default=None, max_length=360000)


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(..., min_length=1)
    new_password: str = Field(..., min_length=8, max_length=128)


class DeleteAccountRequest(BaseModel):
    password: str = Field(..., min_length=1)
    confirm_text: str = Field(..., min_length=1)


@router.post("/register", status_code=status.HTTP_201_CREATED)
def register(body: RegisterRequest) -> dict[str, Any]:
    email = body.email.strip().lower()
    if "@" not in email or "." not in email.split("@")[-1]:
        raise HTTPException(status_code=400, detail="Please enter a valid email address")

    try:
        diet = normalize_diet(body.diet)
        city = normalize_city(body.city)
        allergens = normalize_allergens(body.allergens)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    budget_paise = rupees_to_paise(body.default_budget) if body.default_budget is not None else None
    phone = _clean_phone(body.phone)
    avatar_url = _clean_avatar_url(body.avatar_url)
    pw_hash = hash_password(body.password)

    try:
        with get_conn() as conn:
            if body.lat is not None and body.lng is not None:
                lat, lng = body.lat, body.lng
            else:
                lat, lng = get_city_center(conn, city)

            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO users (email, password_hash, is_eval)
                    VALUES (%s, %s, false)
                    RETURNING id::text AS id
                    """,
                    (email, pw_hash),
                )
                user_id = cur.fetchone()["id"]

                label = _clean_label(body.address_label)
                full_address = format_full_address(
                    house_flat=body.house_flat,
                    street=body.street,
                    area=body.area,
                    landmark=body.landmark,
                    city=city,
                    pincode=body.pincode,
                    fallback=body.address,
                )
                cur.execute(
                    """
                    INSERT INTO user_profiles (
                        user_id, address, house_flat, street, area, landmark, pincode, address_label,
                        city, lat, lng, diet, allergens, default_budget_paise, phone, avatar_url
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        user_id,
                        full_address,
                        body.house_flat.strip(),
                        body.street.strip(),
                        body.area.strip(),
                        body.landmark.strip(),
                        body.pincode.strip(),
                        label,
                        city,
                        lat,
                        lng,
                        diet,
                        allergens,
                        budget_paise,
                        phone,
                        avatar_url,
                    ),
                )
            conn.commit()
    except pg_errors.UniqueViolation as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email already exists",
        ) from exc

    token = create_access_token(user_id=user_id, is_eval=False)
    user = load_authenticated_user(token)
    return {"token": token, "user": user.to_public_dict()}


@router.post("/login")
def login(body: LoginRequest) -> dict[str, Any]:
    email = body.email.strip().lower()
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id::text AS id, password_hash, is_eval
                FROM users
                WHERE email = %s
                """,
                (email,),
            )
            row = cur.fetchone()

    # Same generic error whether email or password is wrong (prevents user enumeration).
    if not row or row["is_eval"] or not verify_password(body.password, row["password_hash"]):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password",
        )

    token = create_access_token(user_id=row["id"], is_eval=False)
    user = load_authenticated_user(token)
    return {"token": token, "user": user.to_public_dict()}


@router.get("/me")
def get_me(current_user: AuthenticatedUser = Depends(get_current_user)) -> dict[str, Any]:
    return current_user.to_public_dict()


@router.put("/profile")
def update_profile(
    body: UpdateProfileRequest,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, Any]:
    try:
        city = normalize_city(body.city) if body.city is not None else current_user.city
        diet = normalize_diet(body.diet) if body.diet is not None else current_user.diet
        allergens = (
            normalize_allergens(body.allergens)
            if body.allergens is not None
            else current_user.allergens
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    house_flat = body.house_flat.strip() if body.house_flat is not None else current_user.house_flat
    street = body.street.strip() if body.street is not None else current_user.street
    area = body.area.strip() if body.area is not None else current_user.area
    landmark = body.landmark.strip() if body.landmark is not None else current_user.landmark
    pincode = body.pincode.strip() if body.pincode is not None else current_user.pincode
    address_label = (
        _clean_label(body.address_label)
        if body.address_label is not None
        else current_user.address_label
    )
    structured_touched = any(
        x is not None
        for x in (body.house_flat, body.street, body.area, body.landmark, body.pincode)
    )
    if structured_touched:
        address = format_full_address(
            house_flat=house_flat,
            street=street,
            area=area,
            landmark=landmark,
            city=city,
            pincode=pincode,
            fallback=body.address if body.address is not None else current_user.address,
        )
    else:
        address = body.address.strip() if body.address is not None else current_user.address

    # Respect explicit null in JSON (`"default_budget": null`) so users can clear their budget!
    if "default_budget" in body.model_fields_set:
        budget_paise = (
            rupees_to_paise(body.default_budget)
            if body.default_budget is not None
            else None
        )
    else:
        budget_paise = current_user.default_budget_paise

    phone = _clean_phone(body.phone) if "phone" in body.model_fields_set else current_user.phone
    avatar_url = (
        _clean_avatar_url(body.avatar_url)
        if "avatar_url" in body.model_fields_set
        else current_user.avatar_url
    )

    with get_conn() as conn:
        if body.lat is not None and body.lng is not None:
            lat, lng = body.lat, body.lng
        elif city != current_user.city:
            lat, lng = get_city_center(conn, city)
        else:
            lat, lng = current_user.lat, current_user.lng

        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE user_profiles
                SET address = %s,
                    house_flat = %s,
                    street = %s,
                    area = %s,
                    landmark = %s,
                    pincode = %s,
                    address_label = %s,
                    city = %s,
                    lat = %s,
                    lng = %s,
                    diet = %s,
                    allergens = %s,
                    default_budget_paise = %s,
                    phone = %s,
                    avatar_url = %s,
                    updated_at = now()
                WHERE user_id = %s
                """,
                (
                    address,
                    house_flat,
                    street,
                    area,
                    landmark,
                    pincode,
                    address_label,
                    city,
                    lat,
                    lng,
                    diet,
                    allergens,
                    budget_paise,
                    phone,
                    avatar_url,
                    current_user.id,
                ),
            )
        conn.commit()

    refreshed = {
        "id": current_user.id,
        "email": current_user.email,
        "is_eval": current_user.is_eval,
        "profile": {
            "address": address,
            "house_flat": house_flat,
            "street": street,
            "area": area,
            "landmark": landmark,
            "pincode": pincode,
            "address_label": address_label,
            "city": city,
            "lat": lat,
            "lng": lng,
            "diet": diet,
            "allergens": allergens,
            "default_budget": None if budget_paise is None else round(budget_paise / 100, 2),
            "phone": phone,
            "avatar_url": avatar_url,
        },
    }
    return refreshed


@router.post("/change-password")
def change_password(
    body: ChangePasswordRequest,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, str]:
    if current_user.is_eval:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Password changes are unavailable for temporary eval accounts.",
        )
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT password_hash FROM users WHERE id = %s", (current_user.id,))
            row = cur.fetchone()
            if not row or not verify_password(body.current_password, row["password_hash"]):
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Current password is incorrect.",
                )
            new_hash = hash_password(body.new_password)
            cur.execute(
                "UPDATE users SET password_hash = %s WHERE id = %s",
                (new_hash, current_user.id),
            )
        conn.commit()
    return {"status": "updated"}


@router.delete("/account")
def delete_account(
    body: DeleteAccountRequest,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, str]:
    if current_user.is_eval:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Delete account is unavailable for temporary eval accounts.",
        )
    if body.confirm_text.strip().upper() != "DELETE":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Type DELETE to confirm permanent account removal.",
        )
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT password_hash FROM users WHERE id = %s", (current_user.id,))
            row = cur.fetchone()
            if not row or not verify_password(body.password, row["password_hash"]):
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Password is incorrect.",
                )
            cur.execute("DELETE FROM users WHERE id = %s", (current_user.id,))
        conn.commit()
    return {"status": "deleted"}
