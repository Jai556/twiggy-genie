"""Postgres connection pool helper for the isolated `twiggy` schema.

Every query uses parameterized placeholders (%s) — never string formatting —
to prevent SQL injection. Connections set `search_path = twiggy` so table
queries stay clean and cannot accidentally touch `public`.
"""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from typing import Any

from psycopg import Connection
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from app.config import get_settings

_pool: ConnectionPool | None = None


def _configure_connection(conn: Connection[Any]) -> None:
    # Keep all queries scoped to our private `twiggy` schema.
    conn.execute("SET search_path TO twiggy")
    conn.commit()


def init_pool() -> None:
    global _pool
    if _pool is not None:
        return
    settings = get_settings()
    _pool = ConnectionPool(
        conninfo=settings.database_url,
        min_size=1,
        max_size=10,
        # prepare_threshold=None plays safely with Supabase transaction pooler (PgBouncer)
        kwargs={"row_factory": dict_row, "prepare_threshold": None},
        configure=_configure_connection,
        open=True,
    )


def close_pool() -> None:
    global _pool
    if _pool is not None:
        _pool.close()
        _pool = None


@contextmanager
def get_conn() -> Generator[Connection[dict[str, Any]], None, None]:
    if _pool is None:
        init_pool()
    assert _pool is not None
    with _pool.connection() as conn:
        # Re-apply search_path on every checkout so Supabase PgBouncer transaction pooling
        # never drops back to `public` after backend rotation.
        conn.execute("SET search_path TO twiggy")
        yield conn
