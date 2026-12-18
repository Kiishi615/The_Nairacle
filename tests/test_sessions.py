"""Integration tests for SQLite session persistence, transactions, and SessionManager."""

from __future__ import annotations

import asyncio
import importlib
import os
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, patch

import aiosqlite
import pytest

# Ensure config can be imported in isolated environments without live API keys.
os.environ.setdefault("OPENAI_API_KEY", "test-openai-key")
os.environ.setdefault("PINECONE_API_KEY", "test-pinecone-key")
os.environ.setdefault("PINECONE_INDEX_NAME", "test-index")
os.environ.setdefault("TELEGRAM_API_KEY", "test-telegram-token")
os.environ.setdefault("TAVILY_API_KEY", "test-tavily-key")
os.environ.setdefault("GOOGLE_API_KEY", "test-google-key")
os.environ.setdefault("ANTHROPIC_API_KEY", "test-anthropic-key")

from research_agent.sessions import database as db  # noqa: E402
from research_agent.sessions import manager as manager_mod  # noqa: E402
from research_agent.sessions import models as models_mod  # noqa: E402
from research_agent.sessions.manager import SessionManager  # noqa: E402


@pytest.fixture
def isolated_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Point database.DB_PATH at an isolated temporary SQLite file."""
    db_path = tmp_path / "sessions_test.db"
    monkeypatch.setattr(db, "DB_PATH", db_path)
    return db_path


def test_init_db_wal_unique_index_and_legacy_dedup(isolated_db: Path) -> None:
    async def _run() -> None:
        # Simulate a legacy database that already has duplicate active rows per user.
        async with aiosqlite.connect(isolated_db) as conn:
            await conn.executescript(db.SCHEMA)
            await conn.execute(
                "INSERT INTO sessions (id, user_id, title, is_active, created_at, updated_at) "
                "VALUES (?, ?, ?, 1, ?, ?)",
                ("u1-old", 101, "Old", "2026-01-01T00:00:00.000000+00:00", "2026-01-01T00:00:00.000000+00:00"),
            )
            await conn.execute(
                "INSERT INTO sessions (id, user_id, title, is_active, created_at, updated_at) "
                "VALUES (?, ?, ?, 1, ?, ?)",
                ("u1-new", 101, "New", "2026-01-02T00:00:00.000000+00:00", "2026-01-02T00:00:00.000000+00:00"),
            )
            # Duplicate active rows with identical updated_at for user 202.
            await conn.execute(
                "INSERT INTO sessions (id, user_id, title, is_active, created_at, updated_at) "
                "VALUES (?, ?, ?, 1, ?, ?)",
                ("u2-first", 202, "First", "2026-01-03T00:00:00.000000+00:00", "2026-01-03T00:00:00.000000+00:00"),
            )
            await conn.execute(
                "INSERT INTO sessions (id, user_id, title, is_active, created_at, updated_at) "
                "VALUES (?, ?, ?, 1, ?, ?)",
                ("u2-second", 202, "Second", "2026-01-03T00:00:00.000000+00:00", "2026-01-03T00:00:00.000000+00:00"),
            )
            await conn.commit()

        await db.init_db()

        journal_mode = await db.fetch_scalar("PRAGMA journal_mode")
        assert str(journal_mode).lower() == "wal"

        idx = await db.fetch_one(
            "SELECT name FROM sqlite_master WHERE type = 'index' AND name = 'idx_sessions_one_active'"
        )
        assert idx is not None

        u1_active = await db.fetch_all(
            "SELECT id FROM sessions WHERE user_id = 101 AND is_active = 1"
        )
        assert [r["id"] for r in u1_active] == ["u1-new"]

        u2_active = await db.fetch_all(
            "SELECT id FROM sessions WHERE user_id = 202 AND is_active = 1"
        )
        assert [r["id"] for r in u2_active] == ["u2-second"]

        # Partial unique index must block inserting a second active session for user 101.
        with pytest.raises(aiosqlite.IntegrityError):
            await db.execute(
                "INSERT INTO sessions (id, user_id, is_active) VALUES (?, ?, 1)",
                ("u1-dup", 101),
            )

    asyncio.run(_run())


def test_same_timestamp_message_ordering_and_utc_iso(
    isolated_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _run() -> None:
        await db.init_db()
        sm = SessionManager()
        session = await sm.create_session(user_id=42)

        # Verify session timestamps are UTC ISO-8601 with microsecond precision.
        row = await db.fetch_one("SELECT created_at, updated_at FROM sessions WHERE id = ?", (session.id,))
        assert row is not None
        assert row["created_at"].endswith("+00:00")
        assert "." in row["created_at"]
        datetime.fromisoformat(row["created_at"])

        # Force identical timestamps for back-to-back user + assistant messages.
        fixed_ts = "2026-05-01T10:15:30.123456+00:00"
        monkeypatch.setattr(manager_mod, "_utcnow_iso", lambda: fixed_ts)

        await sm.add_message(session.id, "user", "First question")
        await sm.add_message(session.id, "assistant", "First answer")
        await sm.add_message(session.id, "user", "Second question")
        await sm.add_message(session.id, "assistant", "Second answer")

        messages = await sm.get_messages(session.id)
        assert [(m["role"], m["content"]) for m in messages] == [
            ("user", "First question"),
            ("assistant", "First answer"),
            ("user", "Second question"),
            ("assistant", "Second answer"),
        ]
        assert all(m["created_at"] == fixed_ts for m in messages)

        # Verify session.updated_at was updated in the same atomic write.
        updated_session = await db.fetch_one("SELECT updated_at FROM sessions WHERE id = ?", (session.id,))
        assert updated_session is not None
        assert updated_session["updated_at"] == fixed_ts

        # get_context_window must return last N in chronological order.
        ctx = await sm.get_context_window(session.id, limit=2)
        assert ctx == [
            {"role": "user", "content": "Second question"},
            {"role": "assistant", "content": "Second answer"},
        ]

        # list_sessions last_message must resolve to the final assistant message.
        listed = await sm.list_sessions(user_id=42)
        assert len(listed) == 1
        assert listed[0]["msg_count"] == 4
        assert listed[0]["last_message"] == "Second answer"

    asyncio.run(_run())


def test_concurrent_get_or_create_active_atomicity(isolated_db: Path) -> None:
    async def _run() -> None:
        await db.init_db()
        sm = SessionManager()

        sessions = await asyncio.gather(
            *(sm.get_or_create_active(user_id=777) for _ in range(10))
        )

        ids = {s.id for s in sessions}
        assert len(ids) == 1

        total = await db.fetch_scalar("SELECT COUNT(*) FROM sessions WHERE user_id = 777")
        active = await db.fetch_scalar(
            "SELECT COUNT(*) FROM sessions WHERE user_id = 777 AND is_active = 1"
        )
        assert total == 1
        assert active == 1

    asyncio.run(_run())


def test_concurrent_create_and_switch_session_atomicity(isolated_db: Path) -> None:
    async def _run() -> None:
        await db.init_db()
        sm = SessionManager()

        created = await asyncio.gather(
            *(sm.create_session(user_id=888) for _ in range(8))
        )
        assert len({s.id for s in created}) == 8

        active_after_create = await db.fetch_scalar(
            "SELECT COUNT(*) FROM sessions WHERE user_id = 888 AND is_active = 1"
        )
        assert active_after_create == 1

        await asyncio.gather(
            *(sm.switch_session(888, s.id) for s in created)
        )
        active_after_switch = await db.fetch_scalar(
            "SELECT COUNT(*) FROM sessions WHERE user_id = 888 AND is_active = 1"
        )
        assert active_after_switch == 1

    asyncio.run(_run())


def test_transaction_rolls_back_on_exception(isolated_db: Path) -> None:
    async def _run() -> None:
        await db.init_db()

        with pytest.raises(RuntimeError, match="boom"):
            async with db.transaction() as conn:
                await conn.execute(
                    "INSERT INTO sessions (id, user_id, is_active) VALUES (?, ?, 1)",
                    ("rolled-back", 999),
                )
                raise RuntimeError("boom")

        row = await db.fetch_one("SELECT id FROM sessions WHERE id = ?", ("rolled-back",))
        assert row is None

    asyncio.run(_run())


def test_crud_clear_delete_cascade_rename_and_negative_page(isolated_db: Path) -> None:
    async def _run() -> None:
        await db.init_db()
        sm = SessionManager()
        session = await sm.create_session(user_id=55)

        await sm.add_message(session.id, "user", "Hello")
        await sm.add_message(session.id, "assistant", "Hi there")
        await db.execute("UPDATE sessions SET summary = ? WHERE id = ?", ("Old summary", session.id))

        await sm.rename_session(session.id, "NGX Bank Analysis")
        loaded = await sm.load_session(session.id)
        assert loaded is not None
        assert loaded.title == "NGX Bank Analysis"

        # clear_session wipes messages and summary, keeps session shell.
        await sm.clear_session(session.id)
        assert await sm.get_message_count(session.id) == 0
        assert await sm.get_summary(session.id) == ""
        assert await sm.load_session(session.id) is not None

        # delete_session removes session and cascades to messages.
        await sm.add_message(session.id, "user", "Will be cascaded")
        assert await sm.get_message_count(session.id) == 1
        await sm.delete_session(session.id)
        assert await sm.load_session(session.id) is None
        assert await sm.get_message_count(session.id) == 0

        # Crash early on invalid pagination arguments.
        with pytest.raises(ValueError, match="page must be >= 0"):
            await sm.list_sessions(user_id=55, page=-1)

        with pytest.raises(ValueError, match="per_page must be > 0"):
            await sm.list_sessions(user_id=55, page=0, per_page=0)

    asyncio.run(_run())


def test_maybe_update_summary_trigger_one_and_auto_title(
    isolated_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _run() -> None:
        await db.init_db()
        sm = SessionManager()
        session = await sm.create_session(user_id=66)
        await sm.add_message(session.id, "user", "Tell me about Zenith Bank")

        fake_summary_chain = AsyncMock()
        fake_summary_chain.ainvoke.return_value = "  Discussed Zenith Bank fundamentals.  "
        fake_title_chain = AsyncMock()
        fake_title_chain.ainvoke.return_value = '"Zenith Bank Fundamentals"'

        monkeypatch.setattr(manager_mod, "SUMMARY_TRIGGER", 1)
        monkeypatch.setattr(manager_mod, "_get_summary_chain", lambda: fake_summary_chain)
        monkeypatch.setattr(manager_mod, "_get_title_chain", lambda: fake_title_chain)

        # SUMMARY_TRIGGER == 1 must not raise ZeroDivisionError.
        await sm.maybe_update_summary(session.id)
        fake_summary_chain.ainvoke.assert_awaited_once()
        assert await sm.get_summary(session.id) == "Discussed Zenith Bank fundamentals."

        # auto_title sets clean title once and skips already-titled sessions.
        await sm.auto_title(session.id, "Tell me about Zenith Bank", "Zenith Bank is a tier-1 lender.")
        fake_title_chain.ainvoke.assert_awaited_once()
        loaded = await sm.load_session(session.id)
        assert loaded is not None
        assert loaded.title == "Zenith Bank Fundamentals"

        await sm.auto_title(session.id, "Another question", "Another reply")
        fake_title_chain.ainvoke.assert_awaited_once()

    asyncio.run(_run())


def test_lazy_llm_init_and_message_model_removed() -> None:
    assert not hasattr(models_mod, "Message")

    with patch("langchain.chat_models.init_chat_model") as mock_init:
        reloaded = importlib.reload(manager_mod)
        mock_init.assert_not_called()
        assert reloaded._model is None
        assert reloaded._summary_chain is None
        assert reloaded._title_chain is None


def test_check_db_health_healthy_and_error(
    isolated_db: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async def _run() -> None:
        # Uninitialized empty DB file (missing sessions table) must report unhealthy.
        empty_db = tmp_path / "empty_uninitialized.db"
        empty_db.touch()
        monkeypatch.setattr(db, "DB_PATH", empty_db)
        assert await db.check_db_health() is False

        monkeypatch.setattr(db, "DB_PATH", isolated_db)
        await db.init_db()
        assert await db.check_db_health() is True

        # Unreachable parent directory should return False cleanly.
        monkeypatch.setattr(db, "DB_PATH", tmp_path / "missing_dir" / "nope.db")
        assert await db.check_db_health() is False

    asyncio.run(_run())


def test_postgres_session_backend_selection_translation_and_tx(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from datetime import datetime, timezone

    # 1. Explicit NAIRACLE_DB_PATH or non-default DB_PATH always keeps SQLite isolated
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@example.com/db")
    monkeypatch.setenv("NAIRACLE_DB_PATH", str(tmp_path / "override.db"))
    assert db._use_postgres() is False

    monkeypatch.delenv("NAIRACLE_DB_PATH", raising=False)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "custom.db")
    assert db._use_postgres() is False

    # 2. Default DB_PATH + DATABASE_URL selects PostgreSQL
    monkeypatch.setattr(db, "DB_PATH", db._DEFAULT_DB_PATH)
    assert db._use_postgres() is True
    assert db._to_pg_sql("SELECT * FROM sessions WHERE id = ? AND user_id = ?") == (
        "SELECT * FROM sessions WHERE id = %s AND user_id = %s"
    )

    # 3. Verify Postgres transaction, fetch_one, and datetime UTC ISO normalization
    executed: list[tuple[str, tuple]] = []
    committed = []
    rolled_back = []

    class _FakeCursor:
        def __init__(self) -> None:
            self.description = [("id",), ("created_at",)]

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, sql: str, params: tuple = ()):
            executed.append((sql, params))

        def fetchone(self):
            return ("sess-pg-1", datetime(2026, 12, 18, 22, 0, 0, tzinfo=timezone.utc))

        def fetchall(self):
            return [self.fetchone()]

    class _FakePgConn:
        def cursor(self):
            return _FakeCursor()

        def commit(self):
            committed.append(True)

        def rollback(self):
            rolled_back.append(True)

        def close(self):
            pass

    monkeypatch.setattr(db, "_pg_connect_sync", lambda _dsn: _FakePgConn())

    async def _run() -> None:
        row = await db.fetch_one("SELECT id, created_at FROM sessions WHERE id = ?", ("sess-pg-1",))
        assert row == {
            "id": "sess-pg-1",
            "created_at": "2026-12-18T22:00:00.000000+00:00",
        }
        assert executed[-1] == ("SELECT id, created_at FROM sessions WHERE id = %s", ("sess-pg-1",))

        async with db.transaction() as conn:
            cur = await conn.execute("UPDATE sessions SET title = ? WHERE id = ?", ("NGX", "sess-pg-1"))
            fetched = await cur.fetchone()
            assert fetched["id"] == "sess-pg-1"
        assert len(committed) == 1

        with pytest.raises(RuntimeError):
            async with db.transaction() as conn:
                await conn.execute("DELETE FROM sessions WHERE id = ?", ("sess-pg-1",))
                raise RuntimeError("abort")
        assert len(rolled_back) == 1

    asyncio.run(_run())
