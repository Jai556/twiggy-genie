"""Application settings loaded from environment variables.

Fails fast on startup if required secrets (DATABASE_URL, JWT_SECRET) are missing
so we never accidentally run with a hardcoded fallback secret.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv

# Load `.env` from the repo root if present (does not override real env vars).
ROOT_DIR = Path(__file__).resolve().parent.parent
load_dotenv(ROOT_DIR / ".env")


@dataclass(frozen=True)
class Settings:
    port: int
    environment: str
    database_url: str
    jwt_secret: str
    jwt_algorithm: str
    jwt_expire_hours: int
    eval_token_expire_hours: int
    order_sim_interval_seconds: int
    mcp_allowed_hosts: tuple[str, ...]
    llm_api_key: str
    llm_base_url: str
    llm_model: str
    llm_max_tokens: int
    llm_input_cost_per_1m: float
    llm_output_cost_per_1m: float


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    database_url = os.getenv("DATABASE_URL", "").strip()
    jwt_secret = os.getenv("JWT_SECRET", "").strip()

    if not database_url:
        raise RuntimeError(
            "DATABASE_URL is not set. Copy .env.example to .env and paste your Supabase Postgres URL."
        )
    if len(jwt_secret) < 32:
        raise RuntimeError(
            "JWT_SECRET must be set and at least 32 characters long. "
            'Generate one with: python -c "import secrets; print(secrets.token_urlsafe(48))"'
        )

    raw_hosts = os.getenv("MCP_ALLOWED_HOSTS", "").strip()
    allowed_hosts = tuple(h.strip() for h in raw_hosts.split(",") if h.strip())

    return Settings(
        port=int(os.getenv("PORT", "8000")),
        environment=os.getenv("ENVIRONMENT", "development").strip(),
        database_url=database_url,
        jwt_secret=jwt_secret,
        jwt_algorithm=os.getenv("JWT_ALGORITHM", "HS256").strip(),
        jwt_expire_hours=int(os.getenv("JWT_EXPIRE_HOURS", "24")),
        eval_token_expire_hours=int(os.getenv("EVAL_TOKEN_EXPIRE_HOURS", "6")),
        order_sim_interval_seconds=int(os.getenv("ORDER_SIM_INTERVAL_SECONDS", "30")),
        mcp_allowed_hosts=allowed_hosts,
        # OpenAI-compatible LLM endpoint (works with Gemini, Groq, or OpenRouter).
        llm_api_key=os.getenv("LLM_API_KEY", "").strip(),
        llm_base_url=os.getenv(
            "LLM_BASE_URL", "https://generativelanguage.googleapis.com/v1beta/openai"
        ).strip().rstrip("/"),
        llm_model=os.getenv("LLM_MODEL", "gemini-2.5-flash").strip(),
        llm_max_tokens=int(os.getenv("LLM_MAX_TOKENS", "1024")),
        llm_input_cost_per_1m=float(os.getenv("LLM_INPUT_COST_PER_1M", "0.30")),
        llm_output_cost_per_1m=float(os.getenv("LLM_OUTPUT_COST_PER_1M", "2.50")),
    )
