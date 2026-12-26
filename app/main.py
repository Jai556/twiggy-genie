"""FastAPI entry point for Twiggy Genie (Phases 1-3: Auth, Commerce API, MCP Server)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pathlib import Path
from starlette.routing import Route

from app.config import get_settings
from app.db import close_pool, get_conn, init_pool
from app.mcp_server.server import (
    mcp as mcp_server,
    mcp_authenticated_asgi,
    reset_session_manager,
)
from app.routes import agent, auth, checkout, commerce, eval_token, group_orders, location, memory, profile_hub
from app.services.errors import ServiceError
from app.services.simulator import run_simulator_loop


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    # Fail fast if DATABASE_URL or JWT_SECRET is missing before serving requests.
    settings = get_settings()
    init_pool()
    sim_task: asyncio.Task[None] | None = None
    if settings.order_sim_interval_seconds > 0:
        sim_task = asyncio.create_task(run_simulator_loop(settings.order_sim_interval_seconds))
    # Rebuild & enter FastMCP's Streamable HTTP session manager inside FastAPI's lifespan
    # because FastAPI does not run lifespans of sub-mounted ASGI handlers automatically.
    reset_session_manager()
    async with mcp_server.session_manager.run():
        try:
            yield
        finally:
            if sim_task is not None:
                sim_task.cancel()
                try:
                    await sim_task
                except asyncio.CancelledError:
                    pass
            close_pool()


app = FastAPI(
    title="Twiggy Genie API",
    description="Commerce API, MCP Server, and Genie Web Assistant for Twiggy.",
    version="0.5.0",
    lifespan=lifespan,
)


@app.exception_handler(ServiceError)
async def service_error_handler(_request: Request, exc: ServiceError) -> JSONResponse:
    """Translate domain errors from the shared service layer into clean JSON responses."""
    return JSONResponse(
        status_code=exc.http_status,
        content={"detail": exc.message, "code": exc.code},
    )


app.include_router(auth.router)
app.include_router(eval_token.router)
app.include_router(commerce.router)
app.include_router(agent.router)
app.include_router(location.router)
app.include_router(memory.router)
app.include_router(group_orders.router)
app.include_router(profile_hub.router)
app.include_router(checkout.router)

# Serve the zero-build Genie Web UI at `/` from the same origin (single-deploy simplicity).
_STATIC_DIR = Path(__file__).resolve().parent / "static"
if _STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(_STATIC_DIR)), name="static")


@app.get("/", include_in_schema=False)
def serve_ui() -> FileResponse:
    return FileResponse(str(_STATIC_DIR / "index.html"))

# Register `/mcp` and `/mcp/` directly as Starlette Routes so clients never hit a 307 redirect.
app.router.routes.append(
    Route("/mcp", endpoint=mcp_authenticated_asgi, methods=["GET", "POST", "DELETE"], include_in_schema=False)
)
app.router.routes.append(
    Route("/mcp/", endpoint=mcp_authenticated_asgi, methods=["GET", "POST", "DELETE"], include_in_schema=False)
)


@app.get("/health", tags=["health"])
def health() -> dict[str, Any]:
    """Liveness + database connectivity check (never leaks secrets or stack traces)."""
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*)::int AS restaurants FROM restaurants")
                row = cur.fetchone()
        return {"status": "ok", "database": "connected", "restaurants": row["restaurants"]}
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Database connectivity check failed") from exc
