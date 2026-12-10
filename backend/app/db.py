"""
Database access: a small psycopg3 connection pool against Supabase Postgres.

Supabase's direct host (db.<ref>.supabase.co) resolves to IPv6 only, which
Render cannot reach. Use the Session/Transaction pooler connection string from
Supabase → Project Settings → Database → Connection string → "Session pooler".
"""

from __future__ import annotations

import logging
import pathlib
from contextlib import contextmanager
from typing import Any, Optional

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from .config import DATABASE_URL, DB_POOL_SIZE

log = logging.getLogger(__name__)

_pool: Optional[ConnectionPool] = None

SCHEMA_PATH = pathlib.Path(__file__).with_name("schema.sql")


def pool() -> ConnectionPool:
    global _pool
    if _pool is None:
        if not DATABASE_URL:
            raise RuntimeError("DATABASE_URL is not set — see backend/.env.example")
        _pool = ConnectionPool(
            DATABASE_URL,
            min_size=1,
            max_size=DB_POOL_SIZE,
            kwargs={"row_factory": dict_row},
            open=True,
            timeout=15,
            # Supabase's pooler drops connections that have been sitting idle, and
            # a web service is idle most of the time. Without these, the first
            # request after a quiet spell is handed a dead connection and fails.
            check=ConnectionPool.check_connection,   # tested before it is handed out
            max_lifetime=600,                        # recycled every 10 minutes
            max_idle=120,                            # spare ones closed after 2
            reconnect_timeout=30,
        )
    return _pool


def close_pool() -> None:
    global _pool
    if _pool is not None:
        _pool.close()
        _pool = None


def query(sql: str, params: tuple = ()) -> list[dict]:
    with pool().connection() as conn, conn.cursor() as cur:
        cur.execute(sql, params)
        return list(cur.fetchall()) if cur.description else []


def one(sql: str, params: tuple = ()) -> Optional[dict]:
    rows = query(sql, params)
    return rows[0] if rows else None


def execute(sql: str, params: tuple = ()) -> None:
    with pool().connection() as conn, conn.cursor() as cur:
        cur.execute(sql, params)


@contextmanager
def transaction():
    """One connection, one transaction: commits on a clean exit, rolls back on error.

    Saving a report touches four tables (the record, its revision, and the
    normalized rows), so it has to be all-or-nothing.
    """
    with pool().connection() as conn:
        with conn.cursor() as cur:
            yield cur


def init_schema() -> None:
    """Create the application tables if they are not there yet."""
    sql = SCHEMA_PATH.read_text(encoding="utf-8")
    with pool().connection() as conn, conn.cursor() as cur:
        cur.execute(sql)
    log.info("database schema is up to date")


def healthy() -> tuple[bool, str]:
    try:
        with pool().connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT 1 AS ok")
            cur.fetchone()
        return True, "ok"
    except Exception as exc:  # pragma: no cover - reported through /health
        return False, f"{type(exc).__name__}: {exc}"[:200]
