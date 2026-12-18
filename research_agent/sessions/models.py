"""
Data models for sessions.
"""

from dataclasses import dataclass, field
from datetime import datetime, timezone


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class Session:
    """A single research conversation belonging to one user."""

    id: str                                        # UUID
    user_id: int                                   # Telegram user ID
    title: str = "Untitled"                        # Auto-generated or user-set
    summary: str = ""                              # Rolling LLM summary
    is_active: bool = False
    created_at: datetime = field(default_factory=_utcnow)
    updated_at: datetime = field(default_factory=_utcnow)
