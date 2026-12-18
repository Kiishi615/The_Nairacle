import logging
import re
import sys
import time
from pathlib import Path
from logging.handlers import RotatingFileHandler


def _sanitize_log_name(log_name: str) -> str:
    """Sanitize a log base filename to safe [A-Za-z0-9_-] characters."""
    base = log_name[:-4] if log_name.lower().endswith(".log") else log_name
    cleaned = re.sub(r"[^A-Za-z0-9_-]", "", base)
    return cleaned or "nairacle"


def setup_logging(
    level=logging.INFO,
    log_dir="logs",
    max_bytes=10_000_000,
    backup_count=5,
    enable_console=False,
    log_name="nairacle",
):
    """Configure logging with file + optional console output.

    Args:
        level:          Logging level (10=DEBUG, 20=INFO, 30=WARNING).
        log_dir:        Directory for log files.
        max_bytes:      Max size per log file before rotation.
        backup_count:   Number of rotated log files to keep.
        enable_console: If True, also log to stdout (required for cloud
                        platforms like Koyeb where stdout is the only
                        log target).
        log_name:       Base name for the log file (default: "nairacle").
    """
    safe_name = _sanitize_log_name(log_name)
    log_filename = Path(log_dir) / f"{safe_name}.log"

    logger = logging.getLogger()
    logger.setLevel(logging.DEBUG)

    for existing in list(logger.handlers):
        logger.removeHandler(existing)
        existing.close()

    # File handler — always enabled for local persistence
    try:
        Path(log_dir).mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(
            log_filename,
            maxBytes=max_bytes,
            backupCount=backup_count,
            encoding="utf-8",
        )
        file_handler.setLevel(level)
        file_format = logging.Formatter(
            "%(asctime)s | %(name)s | %(levelname)s | %(funcName)s | %(message)s"
        )
        file_format.converter = time.gmtime
        file_handler.setFormatter(file_format)
        logger.addHandler(file_handler)
    except (OSError, PermissionError):
        # On read-only filesystems (some cloud platforms), skip file logging
        enable_console = True  # Force console if files aren't writable

    # Console handler — enabled on cloud or when explicitly requested
    if enable_console:
        console_handler = logging.StreamHandler(sys.stdout)
        console_handler.setLevel(level)
        console_format = logging.Formatter(
            "%(asctime)s | %(levelname)s | %(name)s | %(message)s"
        )
        console_format.converter = time.gmtime
        console_handler.setFormatter(console_format)
        logger.addHandler(console_handler)

    # ------------------------------------------------------------------
    # Silence noisy third-party loggers
    # ------------------------------------------------------------------
    for noisy in (
        "httpx", "httpcore", "openai", "anthropic", "google",
        "langchain", "langgraph", "langsmith",
        "pinecone", "tavily", "urllib3",
    ):
        lib_logger = logging.getLogger(noisy)
        lib_logger.setLevel(logging.WARNING)
        lib_logger.propagate = False
        for h in list(lib_logger.handlers):
            if isinstance(h, logging.StreamHandler) and not isinstance(h, logging.FileHandler):
                lib_logger.removeHandler(h)

    return str(log_filename)
