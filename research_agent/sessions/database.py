"""
Session database setup and async helpers (PostgreSQL when DATABASE_URL is set, SQLite fallback).

Uses PostgreSQL via `DATABASE_URL` when configured (so chat history survives ephemeral
container restarts on Render/Railway), and falls back to local SQLite (`DB_PATH`) for
offline development, tests, and isolated verification (`NAIRACLE_DB_PATH`).
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import logging
import os
from pathlib import Path
from typing import Any

import aiosqlite

from research_agent import config as _config
from research_agent.config import DB_PATH

logger = logging.getLogger(__name__)

_CONNECT_TIMEOUT_SECONDS = 5.0
_PG_CONNECT_TIMEOUT_SECONDS = 10
_BUSY_TIMEOUT_MS = 5000
_DEFAULT_DB_PATH = _config.SCRIPT_DIR / "sessions.db"


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id         TEXT PRIMARY KEY,
    user_id    INTEGER NOT NULL,
    title      TEXT    DEFAULT 'Untitled',
    summary    TEXT    DEFAULT '',
    is_active  BOOLEAN DEFAULT 0,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS messages (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT    NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    role       TEXT    NOT NULL,
    content    TEXT    NOT NULL,
    sources    TEXT    DEFAULT '[]',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_sessions_user
    ON sessions(user_id, updated_at DESC);

CREATE INDEX IF NOT EXISTS idx_messages_session
    ON messages(session_id, created_at, id);
"""

_PG_SCHEMA_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS sessions (
        id         TEXT PRIMARY KEY,
        user_id    BIGINT NOT NULL,
        title      TEXT    DEFAULT 'Untitled',
        summary    TEXT    DEFAULT '',
        is_active  BOOLEAN DEFAULT FALSE,
        created_at TIMESTAMPTZ DEFAULT NOW(),
        updated_at TIMESTAMPTZ DEFAULT NOW()
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS messages (
        id         SERIAL PRIMARY KEY,
        session_id TEXT    NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
        role       TEXT    NOT NULL,
        content    TEXT    NOT NULL,
        sources    TEXT    DEFAULT '[]',
        created_at TIMESTAMPTZ DEFAULT NOW()
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_sessions_user
        ON sessions(user_id, updated_at DESC)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_messages_session
        ON messages(session_id, created_at, id)
    """,
)

_DEDUP_ACTIVE_SESSIONS_SQL = """
UPDATE sessions
SET is_active = 0
WHERE is_active = 1
  AND id NOT IN (
      SELECT id FROM (
          SELECT id,
                 ROW_NUMBER() OVER (
                     PARTITION BY user_id
                     ORDER BY updated_at DESC, rowid DESC
                 ) AS rn
          FROM sessions
          WHERE is_active = 1
      )
      WHERE rn = 1
  )
"""

_PG_DEDUP_ACTIVE_SESSIONS_SQL = """
UPDATE sessions
SET is_active = FALSE
WHERE is_active = TRUE
  AND id NOT IN (
      SELECT id FROM (
          SELECT id,
                 ROW_NUMBER() OVER (
                     PARTITION BY user_id
                     ORDER BY updated_at DESC, id DESC
                 ) AS rn
          FROM sessions
          WHERE is_active = TRUE
      ) sub
      WHERE rn = 1
  )
"""

_UNIQUE_ACTIVE_SESSION_INDEX_SQL = """
CREATE UNIQUE INDEX IF NOT EXISTS idx_sessions_one_active
    ON sessions(user_id)
    WHERE is_active = 1
"""

_PG_UNIQUE_ACTIVE_SESSION_INDEX_SQL = """
CREATE UNIQUE INDEX IF NOT EXISTS idx_sessions_one_active
    ON sessions(user_id)
    WHERE is_active = TRUE
"""


# ---------------------------------------------------------------------------
# Backend Selection & Value Normalization
# ---------------------------------------------------------------------------

def _session_pg_url() -> str:
    """Return PostgreSQL URL for persistent session storage, or '' for SQLite."""
    # Explicit SQLite path override (tests or verify-nairacle isolation) always wins.
    if os.getenv("NAIRACLE_DB_PATH", "").strip():
        return ""
    if Path(DB_PATH) != _DEFAULT_DB_PATH:
        return ""
    return (os.getenv("DATABASE_URL") or getattr(_config, "STOCK_DB_URL", "") or "").strip()


def _use_postgres() -> bool:
    return bool(_session_pg_url())


def _to_pg_sql(sql: str) -> str:
    """Convert SQLite `?` parameter placeholders to psycopg2 `%s` placeholders."""
    return sql.replace("?", "%s")


def _normalize_value(value: Any) -> Any:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat(timespec="microseconds")
    return value


def _row_to_dict(columns: list[str], row: tuple[Any, ...]) -> dict[str, Any]:
    return {col: _normalize_value(val) for col, val in zip(columns, row)}


# ---------------------------------------------------------------------------
# PostgreSQL Async Adapter (via asyncio.to_thread + psycopg2)
# ---------------------------------------------------------------------------

class _PgCursorProxy:
    def __init__(self, columns: list[str], rows: list[tuple[Any, ...]]) -> None:
        self._columns = columns
        self._rows = rows
        self._idx = 0

    async def fetchone(self) -> dict[str, Any] | None:
        if self._idx >= len(self._rows):
            return None
        row = self._rows[self._idx]
        self._idx += 1
        return _row_to_dict(self._columns, row)

    async def fetchall(self) -> list[dict[str, Any]]:
        remaining = self._rows[self._idx :]
        self._idx = len(self._rows)
        return [_row_to_dict(self._columns, r) for r in remaining]


class _PgTxConnection:
    def __init__(self, conn: Any) -> None:
        self._conn = conn

    def _exec_sync(self, sql: str, params: tuple[Any, ...]) -> _PgCursorProxy:
        pg_sql = _to_pg_sql(sql)
        with self._conn.cursor() as cur:
            cur.execute(pg_sql, params)
            if cur.description:
                cols = [desc[0] for desc in cur.description]
                rows = cur.fetchall()
                return _PgCursorProxy(cols, rows)
            return _PgCursorProxy([], [])

    async def execute(self, sql: str, params: tuple[Any, ...] = ()) -> _PgCursorProxy:
        return await asyncio.to_thread(self._exec_sync, sql, params)


def _pg_connect_sync(dsn: str):
    import psycopg2

    return psycopg2.connect(dsn, connect_timeout=_PG_CONNECT_TIMEOUT_SECONDS)


# ---------------------------------------------------------------------------
# Connection & Transaction Helpers
# ---------------------------------------------------------------------------

@asynccontextmanager
async def _connect(*, isolation_level: str | None = ""):
    """Open an aiosqlite connection with foreign keys and busy timeout enabled."""
    async with aiosqlite.connect(
        DB_PATH,
        timeout=_CONNECT_TIMEOUT_SECONDS,
        isolation_level=isolation_level,
    ) as db:
        await db.execute("PRAGMA foreign_keys = ON")
        await db.execute(f"PRAGMA busy_timeout = {_BUSY_TIMEOUT_MS}")
        yield db


@asynccontextmanager
async def transaction():
    """Yield a connection inside an explicit atomic transaction (Postgres or SQLite)."""
    pg_url = _session_pg_url()
    if pg_url:
        conn = await asyncio.to_thread(_pg_connect_sync, pg_url)
        tx_conn = _PgTxConnection(conn)
        try:
            yield tx_conn
        except BaseException:
            await asyncio.to_thread(conn.rollback)
            raise
        else:
            await asyncio.to_thread(conn.commit)
        finally:
            await asyncio.to_thread(conn.close)
        return

    async with _connect(isolation_level=None) as db:
        db.row_factory = aiosqlite.Row
        await db.execute("BEGIN IMMEDIATE")
        try:
            yield db
        except BaseException:
            if db.in_transaction:
                await db.execute("ROLLBACK")
            raise
        else:
            if db.in_transaction:
                await db.execute("COMMIT")


# ---------------------------------------------------------------------------
# Initialisation & Health
# ---------------------------------------------------------------------------

def _init_pg_sync(dsn: str) -> None:
    conn = _pg_connect_sync(dsn)
    try:
        with conn.cursor() as cur:
            for stmt in _PG_SCHEMA_STATEMENTS:
                cur.execute(stmt)
            cur.execute(_PG_DEDUP_ACTIVE_SESSIONS_SQL)
            cur.execute(_PG_UNIQUE_ACTIVE_SESSION_INDEX_SQL)
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


async def init_db():
    """Create tables, deduplicate active rows, and add unique active-session index."""
    pg_url = _session_pg_url()
    if pg_url:
        await asyncio.to_thread(_init_pg_sync, pg_url)
        logger.info("Session store initialised (PostgreSQL).")
        return

    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    async with _connect(isolation_level=None) as db:
        await db.execute("PRAGMA journal_mode = WAL")
        await db.executescript(SCHEMA)
        await db.execute("BEGIN IMMEDIATE")
        try:
            await db.execute(_DEDUP_ACTIVE_SESSIONS_SQL)
            await db.execute(_UNIQUE_ACTIVE_SESSION_INDEX_SQL)
            await db.execute("COMMIT")
        except BaseException:
            if db.in_transaction:
                await db.execute("ROLLBACK")
            raise
    logger.info("Session store initialised (SQLite: %s).", DB_PATH)


def _check_pg_health_sync(dsn: str) -> bool:
    conn = _pg_connect_sync(dsn)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM sessions LIMIT 1")
            cur.fetchone()
        return True
    finally:
        conn.close()


async def check_db_health() -> bool:
    """Return True if the active session database is reachable and ready."""
    pg_url = _session_pg_url()
    if pg_url:
        try:
            return await asyncio.to_thread(_check_pg_health_sync, pg_url)
        except Exception as exc:
            logger.error("PostgreSQL session health check failed: %s", exc)
            return False

    try:
        async with _connect() as db:
            cursor = await db.execute("SELECT 1 FROM sessions LIMIT 1")
            await cursor.fetchone()
            return True
    except (aiosqlite.Error, OSError) as exc:
        logger.error("Database health check failed: %s", exc)
        return False


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _pg_execute_sync(dsn: str, sql: str, params: tuple[Any, ...]) -> None:
    conn = _pg_connect_sync(dsn)
    try:
        with conn.cursor() as cur:
            cur.execute(_to_pg_sql(sql), params)
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def _pg_fetch_one_sync(dsn: str, sql: str, params: tuple[Any, ...]) -> dict[str, Any] | None:
    conn = _pg_connect_sync(dsn)
    try:
        with conn.cursor() as cur:
            cur.execute(_to_pg_sql(sql), params)
            row = cur.fetchone()
            if row is None or not cur.description:
                return None
            cols = [desc[0] for desc in cur.description]
            return _row_to_dict(cols, row)
    finally:
        conn.close()


def _pg_fetch_all_sync(dsn: str, sql: str, params: tuple[Any, ...]) -> list[dict[str, Any]]:
    conn = _pg_connect_sync(dsn)
    try:
        with conn.cursor() as cur:
            cur.execute(_to_pg_sql(sql), params)
            rows = cur.fetchall()
            if not cur.description:
                return []
            cols = [desc[0] for desc in cur.description]
            return [_row_to_dict(cols, r) for r in rows]
    finally:
        conn.close()


def _pg_fetch_scalar_sync(dsn: str, sql: str, params: tuple[Any, ...]) -> Any:
    conn = _pg_connect_sync(dsn)
    try:
        with conn.cursor() as cur:
            cur.execute(_to_pg_sql(sql), params)
            row = cur.fetchone()
            return _normalize_value(row[0]) if row else None
    finally:
        conn.close()


async def execute(sql: str, params: tuple = ()):
    """Run a write query (INSERT / UPDATE / DELETE)."""
    pg_url = _session_pg_url()
    if pg_url:
        await asyncio.to_thread(_pg_execute_sync, pg_url, sql, params)
        return

    async with _connect() as db:
        await db.execute(sql, params)
        await db.commit()


async def fetch_one(sql: str, params: tuple = ()) -> dict | None:
    """Return a single row as a dict, or None."""
    pg_url = _session_pg_url()
    if pg_url:
        return await asyncio.to_thread(_pg_fetch_one_sync, pg_url, sql, params)

    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(sql, params)
        row = await cursor.fetchone()
        if row is None:
            return None
        return dict(row)


async def fetch_all(sql: str, params: tuple = ()) -> list[dict]:
    """Return all matching rows as a list of dicts."""
    pg_url = _session_pg_url()
    if pg_url:
        return await asyncio.to_thread(_pg_fetch_all_sync, pg_url, sql, params)

    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(sql, params)
        rows = await cursor.fetchall()
        return [dict(r) for r in rows]


async def fetch_scalar(sql: str, params: tuple = ()):
    """Return a single scalar value (first column of first row)."""
    pg_url = _session_pg_url()
    if pg_url:
        return await asyncio.to_thread(_pg_fetch_scalar_sync, pg_url, sql, params)

    async with _connect() as db:
        cursor = await db.execute(sql, params)
        row = await cursor.fetchone()
        return row[0] if row else None
