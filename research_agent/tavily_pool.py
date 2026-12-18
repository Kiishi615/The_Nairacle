"""
Tavily Key Pool and web/deep research tools.

Provides a thread-safe TavilyKeyPool with time-based cooldown recovery and
shared retry/rotation orchestration for `search_the_internet` and
`deep_market_research`.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from typing import Any, Callable

from langchain.tools import tool
from tavily import TavilyClient

from research_agent.config import (
    TAVILY_API_KEYS,
    TAVILY_MAX_RESULTS,
    TAVILY_RESEARCH_MAX_WAIT,
    TAVILY_RESEARCH_POLL_INTERVAL,
)

logger = logging.getLogger("research_agent")


class TavilyKeyPool:
    """Thread-safe round-robin pool of Tavily API keys with cooldown recovery.

    When a key hits a rate-limit or quota error, the pool places that key on a
    time-based cooldown (`cooldown_seconds`) and rotates to the next available
    key. Concurrent callers pass back the `key_idx` returned by `get_client()`
    so a stale 429 never burns a newly rotated healthy key.
    """

    _ROTATE_SIGNALS = (
        "rate limit",
        "quota",
        "exceeded",
        "429",
        "too many requests",
        "insufficient credits",
    )

    def __init__(
        self,
        keys: list[str],
        cooldown_seconds: float = 900.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._keys = list(keys)
        self._current_idx = 0
        self._cooldown_until: dict[int, float] = {}
        self._cooldown_seconds = cooldown_seconds
        self._clock = clock
        self._lock = threading.Lock()
        logger.info(
            "TavilyKeyPool initialised with %d key(s) (cooldown=%.0fs). Active: key #1.",
            len(self._keys),
            self._cooldown_seconds,
        )

    def _purge_expired_locked(self, now: float) -> None:
        expired = [idx for idx, until in self._cooldown_until.items() if until <= now]
        for idx in expired:
            del self._cooldown_until[idx]
            logger.info("Tavily key #%d cooldown expired — returned to pool.", idx + 1)

    def _find_available_idx_locked(self, start_idx: int, now: float) -> int | None:
        self._purge_expired_locked(now)
        total = len(self._keys)
        if total == 0:
            return None
        for offset in range(total):
            candidate = (start_idx + offset) % total
            if candidate not in self._cooldown_until:
                return candidate
        return None

    def get_client(self) -> tuple[int, TavilyClient]:
        """Return `(key_idx, TavilyClient)` for the current available key."""
        with self._lock:
            now = self._clock()
            avail_idx = self._find_available_idx_locked(self._current_idx, now)
            if avail_idx is None:
                raise RuntimeError(
                    "All Tavily API keys are on cooldown. "
                    "Please add more keys to .env or wait for cooldown expiry."
                )
            self._current_idx = avail_idx
            key = self._keys[avail_idx]
        return avail_idx, TavilyClient(api_key=key)

    def rotate(self, failed_idx: int, error: Exception | None = None) -> bool:
        """Place *failed_idx* on cooldown if it is still the active key and rotate.

        If another thread has already rotated past *failed_idx*, do not mark
        the current healthy key as cooled down.

        Returns True if an available key remains, False if all keys are on cooldown.
        """
        with self._lock:
            now = self._clock()
            self._purge_expired_locked(now)

            if not self._keys:
                return False

            if failed_idx != self._current_idx:
                # Another thread already rotated away from failed_idx.
                avail_idx = self._find_available_idx_locked(self._current_idx, now)
                if avail_idx is not None:
                    self._current_idx = avail_idx
                    return True
                return False

            self._cooldown_until[failed_idx] = now + self._cooldown_seconds
            logger.warning(
                "Tavily key #%d placed on %.0fs cooldown (error: %s). Rotating…",
                failed_idx + 1,
                self._cooldown_seconds,
                error,
            )

            next_start = (failed_idx + 1) % len(self._keys)
            candidate = self._find_available_idx_locked(next_start, now)
            if candidate is not None:
                self._current_idx = candidate
                remaining = len(self._keys) - len(self._cooldown_until)
                logger.info(
                    "Switched to Tavily key #%d (%d/%d available).",
                    candidate + 1,
                    remaining,
                    len(self._keys),
                )
                return True

            logger.error("All %d Tavily keys are on cooldown!", len(self._keys))
            return False

    def should_rotate(self, error: Exception) -> bool:
        """Check if an error indicates the current key's quota/rate limit is hit."""
        msg = str(error).lower()
        return any(signal in msg for signal in self._ROTATE_SIGNALS)

    @property
    def active_key_number(self) -> int:
        """1-indexed number of the currently active key."""
        with self._lock:
            return self._current_idx + 1

    @property
    def keys_remaining(self) -> int:
        """Number of keys currently not on cooldown."""
        with self._lock:
            self._purge_expired_locked(self._clock())
            return len(self._keys) - len(self._cooldown_until)


tavily_pool = TavilyKeyPool(TAVILY_API_KEYS)


def _run_with_tavily_pool(
    operation_name: str,
    fn: Callable[[TavilyClient, int, int], str],
    *,
    pool: TavilyKeyPool | None = None,
    extra_retries: int = 3,
    exhausted_message: str = "All Tavily API keys exhausted. Service unavailable.",
    unavailable_message_prefix: str = "Tavily request unavailable",
    sleep_fn: Callable[[float], None] = time.sleep,
) -> str:
    """Execute *fn(client, key_idx, attempt)* with key rotation and backoff retry."""
    active_pool = pool or tavily_pool
    max_attempts = max(1, active_pool.keys_remaining) + extra_retries
    last_error: Exception | None = None

    for attempt in range(1, max_attempts + 1):
        try:
            key_idx, client = active_pool.get_client()
        except RuntimeError:
            return exhausted_message

        try:
            return fn(client, key_idx, attempt)
        except Exception as exc:
            last_error = exc
            if active_pool.should_rotate(exc):
                if active_pool.rotate(key_idx, exc):
                    logger.info(
                        "%s: rotated key, retrying (attempt %d)…",
                        operation_name,
                        attempt,
                    )
                    continue
                return exhausted_message

            if attempt < max_attempts:
                delay = 2 ** attempt
                logger.warning(
                    "%s failed (attempt %d): %s — retrying in %ds…",
                    operation_name,
                    attempt,
                    exc,
                    delay,
                )
                sleep_fn(delay)

    return (
        f"{unavailable_message_prefix} after {max_attempts} attempts. "
        f"Last error: {last_error}"
    )


def _format_search_results(results: list[dict[str, Any]]) -> str:
    """Format Tavily search results into clearly separated, attributed blocks."""
    if not results:
        return "No relevant internet search results found."

    blocks: list[str] = []
    for idx, item in enumerate(results, 1):
        title = str(item.get("title") or "Untitled").strip()
        url = str(item.get("url") or "").strip()
        published = str(item.get("published_date") or "").strip()
        content = str(item.get("content") or "").strip()

        lines = [f"[{idx}] {title}"]
        if url:
            lines.append(f"URL: {url}")
        if published:
            lines.append(f"Published: {published}")
        if content:
            lines.append(content)
        blocks.append("\n".join(lines))

    return "\n\n---\n\n".join(blocks)


@tool(
    "search_the_internet",
    description=(
        "Search the internet using Tavily for current events, "
        "recent news, or real-time information. Only use this "
        "when the knowledge base does not have relevant results "
        "or the user asks about very recent events."
    ),
)
def search_the_internet(query: str) -> str:
    """Web search via Tavily — fallback when Pinecone isn't enough."""

    def _do_search(client: TavilyClient, _key_idx: int, _attempt: int) -> str:
        response = client.search(
            query=query,
            max_results=TAVILY_MAX_RESULTS,
            search_depth="advanced",
        )
        return _format_search_results(response.get("results", []))

    return _run_with_tavily_pool(
        "search_the_internet",
        _do_search,
        extra_retries=3,
        exhausted_message="All Tavily API keys exhausted. Internet search unavailable.",
        unavailable_message_prefix="Internet search unavailable",
    )


def _format_research_report(result: dict[str, Any]) -> str:
    """Format the raw Tavily research result into a clean report."""
    lines = ["═" * 60]
    lines.append("  DEEP MARKET RESEARCH REPORT")
    lines.append("═" * 60)

    content = result.get("content", "")
    if content:
        lines.append("")
        lines.append(content)

    sources = result.get("sources", [])
    if sources:
        lines.append("")
        lines.append("─" * 60)
        lines.append(f"  SOURCES ({len(sources)} references)")
        lines.append("─" * 60)
        for i, src in enumerate(sources, 1):
            if isinstance(src, dict):
                title = src.get("title", "Untitled")
                url = src.get("url", "")
                lines.append(f"  [{i}] {title}")
                if url:
                    lines.append(f"      {url}")
            else:
                lines.append(f"  [{i}] {src}")

    lines.append("")
    lines.append("═" * 60)
    return "\n".join(lines)


@tool(
    "deep_market_research",
    description=(
        "Perform comprehensive, multi-step market research using Tavily's "
        "Research API. This is NOT a simple web search — it conducts "
        "iterative searches, analyses multiple sources, deduplicates "
        "findings, and generates a structured research report with "
        "citations.\n\n"
        "Use this when:\n"
        "  • The user asks a complex question that requires deep analysis\n"
        "  • A simple search_the_internet call returned insufficient or "
        "    shallow results\n"
        "  • The question involves trends, comparisons, regulatory "
        "    changes, or sector-wide analysis\n"
        "  • The user explicitly asks for 'detailed research' or "
        "    'in-depth analysis'\n\n"
        "Do NOT use this for simple factual lookups — use "
        "search_the_internet instead. This tool is slower and consumes "
        "more API credits.\n\n"
        "Args:\n"
        "  query: A detailed, well-formed research question. The more "
        "specific and contextual, the better the report.\n"
        "  sub_topic: Optional focus area to narrow the research "
        "(e.g. 'regulatory impact', 'financial performance', "
        "'competitive landscape').\n"
    ),
)
def deep_market_research(query: str, sub_topic: str = "") -> str:
    """Comprehensive research via Tavily Research API."""
    research_input = f"{query} — Focus area: {sub_topic}" if sub_topic else query

    def _do_research(client: TavilyClient, key_idx: int, attempt: int) -> str:
        logger.info(
            "Starting deep research (key #%d, attempt %d): '%s' (sub_topic=%s)",
            key_idx + 1,
            attempt,
            query,
            sub_topic or "none",
        )

        response = client.research(input=research_input, model="pro")
        request_id = response.get("request_id")

        if not request_id:
            if response.get("content"):
                return _format_research_report(response)
            return (
                "Research task created but no request_id returned. "
                "Raw response: " + json.dumps(response, default=str)[:500]
            )

        max_wait = TAVILY_RESEARCH_MAX_WAIT
        poll_interval = TAVILY_RESEARCH_POLL_INTERVAL
        elapsed = 0

        while elapsed < max_wait:
            time.sleep(poll_interval)
            elapsed += poll_interval

            result = client.get_research(request_id)
            status = result.get("status", "").lower()

            logger.debug(
                "Research poll: status=%s, elapsed=%ds/%ds",
                status,
                elapsed,
                max_wait,
            )

            if status == "completed":
                return _format_research_report(result)
            if status in ("failed", "error"):
                error_msg = result.get("error", "Unknown error")
                return f"Research task failed: {error_msg}"

        return (
            f"Research timed out after {max_wait}s. "
            "The query may be too broad — try narrowing it down or "
            "use search_the_internet for a quicker result."
        )

    return _run_with_tavily_pool(
        "deep_market_research",
        _do_research,
        extra_retries=2,
        exhausted_message="All Tavily API keys exhausted. Deep research unavailable.",
        unavailable_message_prefix=(
            "Deep research unavailable — please try a simpler "
            "search_the_internet query instead"
        ),
    )
