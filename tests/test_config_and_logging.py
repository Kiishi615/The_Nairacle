"""Tests for configuration validation, logging setup, webhook helpers, and Docker hygiene."""

from __future__ import annotations

import importlib
import io
import logging
import sys
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest


EXPECTED_CONFIG_EXPORTS = [
    "SCRIPT_DIR",
    "CONFIG_DIR",
    "NIGERIAN_STOCKS_PATH",
    "MINI_APP_DIR",
    "APP_ENV",
    "LOG_DIR",
    "OPENAI_API_KEY",
    "PINECONE_API_KEY",
    "PINECONE_INDEX_NAME",
    "TELEGRAM_BOT_TOKEN",
    "TAVILY_API_KEYS",
    "WEBHOOK_SECRET",
    "CHAT_MODEL",
    "EMBEDDING_MODEL",
    "OPUS_MODEL",
    "OPUS_THINKING_BUDGET",
    "USE_RERANKER",
    "PINECONE_TOP_K",
    "RERANKER_TOP_K",
    "TAVILY_MAX_RESULTS",
    "TAVILY_RESEARCH_POLL_INTERVAL",
    "TAVILY_RESEARCH_MAX_WAIT",
    "CONTEXT_WINDOW_SIZE",
    "SUMMARY_TRIGGER",
    "RETRIEVAL_STRATEGY",
    "DEFAULT_CUTOFF_MONTHS",
    "RECENCY_HALF_LIFE_DAYS",
    "RECENCY_BOOST_WEIGHT",
    "DB_PATH",
    "STOCK_DB_URL",
    "ALLOWED_ORIGINS",
    "LANGSMITH_TRACING_ENABLED",
    "LANGSMITH_PROJECT",
    "validate_required_env",
]


@pytest.fixture
def reload_config(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Reload research_agent.config safely and restore clean defaults afterward."""
    import dotenv
    import research_agent.config as cfg

    monkeypatch.setattr(dotenv, "load_dotenv", lambda *args, **kwargs: False)
    monkeypatch.setenv("APP_LOGGING_LOG_DIR", str(tmp_path / "logs"))

    def _reload():
        return importlib.reload(cfg)

    try:
        yield _reload
    finally:
        monkeypatch.undo()
        importlib.reload(cfg)


def _set_all_required_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-test")
    monkeypatch.setenv("PINECONE_API_KEY", "pc-test")
    monkeypatch.setenv("PINECONE_INDEX_NAME", "nairacle-index")
    monkeypatch.setenv("TELEGRAM_API_KEY", "123456:telegram-test")
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-test-1")
    monkeypatch.setenv("GOOGLE_API_KEY", "google-test-key")
    monkeypatch.setenv("WEBHOOK_SECRET", "test-webhook-secret")


def _clear_all_required_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        "OPENAI_API_KEY",
        "PINECONE_API_KEY",
        "PINECONE_INDEX_NAME",
        "TELEGRAM_API_KEY",
        "TAVILY_API_KEY",
        "TAVILY_API_KEY_2",
        "TAVILY_API_KEY_3",
        "TAVILY_API_KEY_4",
        "TAVILY_API_KEY_5",
        "TAVILY_API_KEY_6",
        "GOOGLE_API_KEY",
        "ANTHROPIC_API_KEY",
    ):
        monkeypatch.delenv(key, raising=False)


# ---------------------------------------------------------------------------
# Config tests
# ---------------------------------------------------------------------------


def test_invalid_app_env_raises_file_not_found(monkeypatch: pytest.MonkeyPatch, reload_config) -> None:
    monkeypatch.setenv("APP_ENV", "staging_nonexistent")
    with pytest.raises(FileNotFoundError) as exc_info:
        reload_config()
    message = str(exc_info.value)
    assert "staging_nonexistent" in message
    assert "dev.cfg" in message
    assert "prod.cfg" in message


def test_import_succeeds_without_api_keys_and_exports_constants(
    monkeypatch: pytest.MonkeyPatch, reload_config
) -> None:
    _clear_all_required_env(monkeypatch)
    monkeypatch.setenv("APP_ENV", "dev")

    cfg = reload_config()

    for name in EXPECTED_CONFIG_EXPORTS:
        assert hasattr(cfg, name), f"Missing expected config export: {name}"
    assert not hasattr(cfg, "PORT")
    assert cfg.OPENAI_API_KEY == ""
    assert cfg.TAVILY_API_KEYS == []
    assert cfg.RECENCY_HALF_LIFE_DAYS == 180
    assert cfg.RECENCY_BOOST_WEIGHT == 0.15


def test_env_candidates_do_not_leak_grandparent_directory(reload_config) -> None:
    cfg = reload_config()
    grandparent_env = cfg.SCRIPT_DIR.parent.parent / ".env"
    assert grandparent_env not in cfg._env_candidates


def test_nairacle_db_path_override_and_default(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, reload_config
) -> None:
    custom_db = tmp_path / "nested" / "custom.db"
    monkeypatch.setenv("NAIRACLE_DB_PATH", str(custom_db))
    cfg = reload_config()
    assert cfg.DB_PATH == custom_db

    monkeypatch.delenv("NAIRACLE_DB_PATH", raising=False)
    cfg = reload_config()
    assert cfg.DB_PATH == cfg.SCRIPT_DIR / "sessions.db"


def test_validate_required_env_happy_path(monkeypatch: pytest.MonkeyPatch, reload_config) -> None:
    _set_all_required_env(monkeypatch)
    cfg = reload_config()
    cfg.validate_required_env()


@pytest.mark.parametrize(
    "missing_key",
    [
        "OPENAI_API_KEY",
        "PINECONE_API_KEY",
        "PINECONE_INDEX_NAME",
        "TELEGRAM_API_KEY",
        "TAVILY_API_KEY",
        "GOOGLE_API_KEY",
    ],
)
def test_validate_required_env_missing_keys_raise(
    monkeypatch: pytest.MonkeyPatch, reload_config, missing_key: str
) -> None:
    _set_all_required_env(monkeypatch)
    cfg = reload_config()
    monkeypatch.delenv(missing_key, raising=False)
    if missing_key == "TAVILY_API_KEY":
        for i in range(2, 7):
            monkeypatch.delenv(f"TAVILY_API_KEY_{i}", raising=False)

    with pytest.raises(RuntimeError, match=missing_key):
        cfg.validate_required_env()


@pytest.mark.parametrize("strategy", ["chronological", "reranker", "hybrid"])
def test_retrieval_strategy_valid_values(
    monkeypatch: pytest.MonkeyPatch, reload_config, strategy: str
) -> None:
    monkeypatch.setenv("APP_AGENT_RETRIEVAL_STRATEGY", strategy)
    cfg = reload_config()
    assert cfg.RETRIEVAL_STRATEGY == strategy


def test_retrieval_strategy_invalid_raises_value_error(
    monkeypatch: pytest.MonkeyPatch, reload_config
) -> None:
    monkeypatch.setenv("APP_AGENT_RETRIEVAL_STRATEGY", "bogus_strategy")
    with pytest.raises(ValueError, match="retrieval_strategy"):
        reload_config()


def test_summary_trigger_validation(monkeypatch: pytest.MonkeyPatch, reload_config) -> None:
    monkeypatch.setenv("APP_AGENT_SUMMARY_TRIGGER", "2")
    cfg = reload_config()
    assert cfg.SUMMARY_TRIGGER == 2

    monkeypatch.setenv("APP_AGENT_SUMMARY_TRIGGER", "1")
    with pytest.raises(ValueError, match="summary_trigger"):
        reload_config()


def test_allowed_origins_parsing(monkeypatch: pytest.MonkeyPatch, reload_config) -> None:
    monkeypatch.delenv("ALLOWED_ORIGINS", raising=False)
    cfg = reload_config()
    assert cfg.ALLOWED_ORIGINS == []

    monkeypatch.setenv(
        "ALLOWED_ORIGINS",
        " https://miniapp.example.com , , https://t.me ,  ",
    )
    cfg = reload_config()
    assert cfg.ALLOWED_ORIGINS == ["https://miniapp.example.com", "https://t.me"]


# ---------------------------------------------------------------------------
# Logging tests
# ---------------------------------------------------------------------------


def test_setup_logging_closes_existing_handlers(tmp_path: Path) -> None:
    from research_agent.logging_setup import setup_logging

    root = logging.getLogger()
    original_handlers = list(root.handlers)
    dummy_handler = MagicMock(spec=logging.Handler)
    dummy_handler.level = logging.INFO
    root.handlers = [dummy_handler]

    try:
        setup_logging(level=logging.INFO, log_dir=str(tmp_path), enable_console=False)
        dummy_handler.close.assert_called_once()
        assert dummy_handler not in root.handlers
    finally:
        for h in list(root.handlers):
            root.removeHandler(h)
            h.close()
        root.handlers = original_handlers


def test_setup_logging_with_stringio_stdout_and_no_global_converter_mutation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from research_agent.logging_setup import setup_logging

    root = logging.getLogger()
    original_handlers = list(root.handlers)
    original_converter = logging.Formatter.converter
    logging.Formatter.converter = time.localtime

    fake_stdout = io.StringIO()
    monkeypatch.setattr(sys, "stdout", fake_stdout)

    try:
        setup_logging(level=logging.INFO, log_dir=str(tmp_path), enable_console=True)

        assert logging.Formatter.converter is time.localtime

        for handler in root.handlers:
            assert handler.formatter is not None
            assert handler.formatter.converter is time.gmtime

        logging.getLogger("test.capture").info("hello captured stdout")
        assert "hello captured stdout" in fake_stdout.getvalue()
    finally:
        for h in list(root.handlers):
            root.removeHandler(h)
            h.close()
        root.handlers = original_handlers
        logging.Formatter.converter = original_converter


def test_setup_logging_deterministic_and_sanitized_filename(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from research_agent.logging_setup import setup_logging

    root = logging.getLogger()
    original_handlers = list(root.handlers)
    monkeypatch.setattr(sys, "argv", ["-c"])

    try:
        default_path = Path(
            setup_logging(level=logging.INFO, log_dir=str(tmp_path), enable_console=False)
        )
        assert default_path.name == "nairacle.log"
        assert default_path.parent == tmp_path

        sanitized_path = Path(
            setup_logging(
                level=logging.INFO,
                log_dir=str(tmp_path),
                enable_console=False,
                log_name="../worker 1!.log",
            )
        )
        assert sanitized_path.name == "worker1.log"
        assert sanitized_path.parent == tmp_path
    finally:
        for h in list(root.handlers):
            root.removeHandler(h)
            h.close()
        root.handlers = original_handlers


# ---------------------------------------------------------------------------
# Webhook script & Dockerignore tests
# ---------------------------------------------------------------------------


def test_set_webhook_validation_and_masking() -> None:
    import set_webhook

    url, token = set_webhook.validate_webhook_inputs(
        "  https://nairacle.up.railway.app/  ",
        "  supersecret1234  ",
    )
    assert url == "https://nairacle.up.railway.app"
    assert token == "supersecret1234"

    with pytest.raises(ValueError):
        set_webhook.validate_webhook_inputs("", "secret")
    with pytest.raises(ValueError):
        set_webhook.validate_webhook_inputs("http://insecure.example.com", "secret")
    with pytest.raises(ValueError):
        set_webhook.validate_webhook_inputs("https://", "secret")
    with pytest.raises(ValueError):
        set_webhook.validate_webhook_inputs("https://nairacle.example.com", "   ")

    masked = set_webhook.mask_secret("supersecret1234")
    assert "supersecret" not in masked
    assert masked.endswith("1234")
    assert set_webhook.mask_secret("abc") == "****"


def test_dockerignore_excludes_sensitive_and_dev_artifacts() -> None:
    dockerignore_path = Path(__file__).resolve().parent.parent / ".dockerignore"
    lines = {
        line.strip()
        for line in dockerignore_path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    }
    for required in (
        "*.db",
        "**/*.db",
        "*.db-*",
        "**/*.db-*",
        "**/logs",
        "**/*.log",
        "tests/",
        ".agents/",
        ".pytest_cache/",
        ".benchmarks/",
        ".mcp.json",
        "AGENTS.md",
        "delete_me.py",
        "docs/",
        "VIOLATIONS.md",
        "ARCHITECTURE.md",
    ):
        assert required in lines, f"Missing .dockerignore pattern: {required}"


def test_explicit_nonexistent_dotenv_path_raises(
    monkeypatch: pytest.MonkeyPatch, reload_config, tmp_path: Path
) -> None:
    monkeypatch.setenv("DOTENV_PATH", str(tmp_path / "does_not_exist.env"))
    with pytest.raises(FileNotFoundError, match="DOTENV_PATH"):
        reload_config()
