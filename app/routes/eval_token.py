"""Automated test token endpoint: POST /api/eval/token.

Input:
  {"diet": "veg" | "jain" | "eggetarian" | "nonveg", "allergens": [...], "city": "...", "budget": 500}
  (`budget` is optional because some sample intents omit it.)

Output:
  {"token": "<bearer jwt>"}

Every call creates a brand-new isolated eval user (`is_eval = true`, `password_hash = NULL`)
with an empty cart so automated test runs never leak state into each other.
"""

from __future__ import annotations

from uuid import uuid4

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.auth.city import get_city_center
from app.auth.normalizers import (
    normalize_allergens,
    normalize_city,
    normalize_diet,
    rupees_to_paise,
)
from app.auth.tokens import create_access_token
from app.db import get_conn

router = APIRouter(prefix="/api/eval", tags=["eval"])


class EvalTokenRequest(BaseModel):
    diet: str
    allergens: list[str] = Field(default_factory=list)
    city: str
    budget: float | None = Field(default=None, gt=0)
    address: str | None = Field(default=None, max_length=300)


class EvalTokenResponse(BaseModel):
    token: str


@router.post("/token", response_model=EvalTokenResponse)
def create_eval_token(body: EvalTokenRequest) -> EvalTokenResponse:
    try:
        diet = normalize_diet(body.diet)
        city = normalize_city(body.city)
        allergens = normalize_allergens(body.allergens)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    budget_paise = rupees_to_paise(body.budget) if body.budget is not None else None
    eval_email = f"eval-{uuid4()}@eval.twiggy.local"
    address = body.address.strip() if body.address and body.address.strip() else f"{city} City Center"

    with get_conn() as conn:
        lat, lng = get_city_center(conn, city)
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO users (email, password_hash, is_eval)
                VALUES (%s, NULL, true)
                RETURNING id::text AS id
                """,
                (eval_email,),
            )
            user_id = cur.fetchone()["id"]

            cur.execute(
                """
                INSERT INTO user_profiles (
                    user_id, address, city, lat, lng, diet, allergens, default_budget_paise
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (user_id, address, city, lat, lng, diet, allergens, budget_paise),
            )
        conn.commit()

    return EvalTokenResponse(token=create_access_token(user_id=user_id, is_eval=True))
