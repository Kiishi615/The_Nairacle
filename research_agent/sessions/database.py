"""
SQLite database setup and async helpers.

Creates the sessions and messages tables on first run.
All queries go through the helpers here so the rest of the code
never touches raw SQL. Remote PostgreSQL (DATABASE_URL) is reserved
exclusively for read-only historic stock prices.
"""

from contextlib import asynccontextmanager
import logging

import aiosqlite

from research_agent.config import DB_PATH

logger = logging.getLogger(__name__)

_CONNECT_TIMEOUT_SECONDS = 5.0
_BUSY_TIMEOUT_MS = 5000


# ---------------------------------------------------------------------------
# Schema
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

_UNIQUE_ACTIVE_SESSION_INDEX_SQL = """
CREATE UNIQUE INDEX IF NOT EXISTS idx_sessions_one_active
    ON sessions(user_id)
    WHERE is_active = 1
"""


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
    """Yield a connection inside an explicit atomic BEGIN IMMEDIATE transaction."""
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

async def init_db():
    """Create tables, enable WAL mode, deduplicate active rows, and add unique index."""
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


async def check_db_health() -> bool:
    """Return True if SQLite is reachable and the sessions table exists, False on error."""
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

async def execute(sql: str, params: tuple = ()):
    """Run a write query (INSERT / UPDATE / DELETE)."""
    async with _connect() as db:
        await db.execute(sql, params)
        await db.commit()


async def fetch_one(sql: str, params: tuple = ()) -> dict | None:
    """Return a single row as a dict, or None."""
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(sql, params)
        row = await cursor.fetchone()
        if row is None:
            return None
        return dict(row)


async def fetch_all(sql: str, params: tuple = ()) -> list[dict]:
    """Return all matching rows as a list of dicts."""
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(sql, params)
        rows = await cursor.fetchall()
        return [dict(r) for r in rows]


async def fetch_scalar(sql: str, params: tuple = ()):
    """Return a single scalar value (first column of first row)."""
    async with _connect() as db:
        cursor = await db.execute(sql, params)
        row = await cursor.fetchone()
        return row[0] if row else None
