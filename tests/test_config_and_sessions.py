"""Tests for isolated DB path resolution and session database initialization."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

import pytest


def test_nairacle_db_path_override(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    target = tmp_path / "nested" / "verify-sessions.db"
    monkeypatch.setenv("NAIRACLE_DB_PATH", str(target))

    import research_agent.config as cfg
    import research_agent.sessions.database as db_mod

    try:
        importlib.reload(cfg)
        importlib.reload(db_mod)
        assert cfg.DB_PATH == target
        assert db_mod.DB_PATH == target

        import asyncio

        asyncio.run(db_mod.init_db())
        assert target.exists()
    finally:
        monkeypatch.delenv("NAIRACLE_DB_PATH", raising=False)
        importlib.reload(cfg)
        importlib.reload(db_mod)


def test_validate_init_data_rejects_empty_and_tampered() -> None:
    from research_agent.auth import validate_init_data

    assert validate_init_data("", "bot-token") is None
    assert validate_init_data("auth_date=1700000000&hash=deadbeef&user=%7B%22id%22%3A1%7D", "bot-token") is None
