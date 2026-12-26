"""Reusable Bearer-token auth dependency for FastAPI routes (and later `/mcp`)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.auth.normalizers import paise_to_rupees
from app.auth.tokens import decode_access_token
from app.db import get_conn

bearer_scheme = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class AuthenticatedUser:
    id: str
    email: str
    is_eval: bool
    address: str
    city: str
    lat: float
    lng: float
    diet: str
    allergens: list[str]
    default_budget_paise: int | None
    house_flat: str = ""
    street: str = ""
    area: str = ""
    landmark: str = ""
    pincode: str = ""
    address_label: str = "Home"
    phone: str = ""
    avatar_url: str = ""

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "email": self.email,
            "is_eval": self.is_eval,
            "profile": {
                "address": self.address,
                "house_flat": self.house_flat,
                "street": self.street,
                "area": self.area,
                "landmark": self.landmark,
                "pincode": self.pincode,
                "address_label": self.address_label,
                "city": self.city,
                "lat": self.lat,
                "lng": self.lng,
                "diet": self.diet,
                "allergens": self.allergens,
                "default_budget": paise_to_rupees(self.default_budget_paise),
                "phone": self.phone,
                "avatar_url": self.avatar_url,
            },
        }


def load_authenticated_user(token: str) -> AuthenticatedUser:
    """Verify a Bearer JWT and load the user's live profile from Postgres."""
    try:
        payload = decode_access_token(token)
    except (jwt.InvalidTokenError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    user_id = str(payload["sub"])
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    u.id::text AS id,
                    u.email,
                    u.is_eval,
                    p.address,
                    p.house_flat,
                    p.street,
                    p.area,
                    p.landmark,
                    p.pincode,
                    p.address_label,
                    p.city,
                    p.lat,
                    p.lng,
                    p.diet,
                    p.allergens,
                    p.default_budget_paise,
                    p.phone,
                    p.avatar_url
                FROM users u
                JOIN user_profiles p ON p.user_id = u.id
                WHERE u.id = %s
                """,
                (user_id,),
            )
            row = cur.fetchone()

    if not row:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found for token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    return AuthenticatedUser(
        id=row["id"],
        email=row["email"],
        is_eval=row["is_eval"],
        address=row["address"],
        house_flat=row.get("house_flat") or "",
        street=row.get("street") or "",
        area=row.get("area") or "",
        landmark=row.get("landmark") or "",
        pincode=row.get("pincode") or "",
        address_label=row.get("address_label") or "Home",
        city=row["city"],
        lat=row["lat"],
        lng=row["lng"],
        diet=row["diet"],
        allergens=list(row["allergens"] or []),
        default_budget_paise=row["default_budget_paise"],
        phone=row.get("phone") or "",
        avatar_url=row.get("avatar_url") or "",
    )


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> AuthenticatedUser:
    if credentials is None or credentials.scheme.lower() != "bearer" or not credentials.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing Authorization: Bearer <token> header",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return load_authenticated_user(credentials.credentials)
