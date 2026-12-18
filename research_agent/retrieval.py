"""
Knowledge Base Retrieval — date parsing, recency boost, and Pinecone search.

Provides:
  - `retry`: exponential backoff decorator shared by tool implementations
  - `_parse_date`, `_match_date`, `_filter_matches_by_date`
  - `_apply_recency_boost` (UTC-aware, neutral recency for undated articles)
  - `search_knowledge_base` LangChain tool with lazy OpenAI & Pinecone clients
"""

from __future__ import annotations

import functools
import logging
import math
import re
import threading
import time
from datetime import date, datetime, timezone
from typing import Any, Callable

from dateutil.relativedelta import relativedelta
from langchain.tools import tool
from langsmith import traceable
from openai import OpenAI
from pinecone import Pinecone

from research_agent.config import (
    DEFAULT_CUTOFF_MONTHS,
    EMBEDDING_MODEL,
    OPENAI_API_KEY,
    PINECONE_API_KEY,
    PINECONE_INDEX_NAME,
    PINECONE_TOP_K,
    RECENCY_BOOST_WEIGHT,
    RECENCY_HALF_LIFE_DAYS,
    RERANKER_TOP_K,
    RETRIEVAL_STRATEGY,
    USE_RERANKER,
)
from research_agent.reranker import rerank, rerank_with_status

logger = logging.getLogger("research_agent")

_VALID_STRATEGIES = frozenset({"chronological", "reranker", "hybrid"})


# ---------------------------------------------------------------------------
# Retry Decorator
# ---------------------------------------------------------------------------

def retry(
    max_retries: int = 3,
    backoff_base: int = 2,
    fallback: Callable[[Exception], str] | None = None,
):
    """Retry a function up to *max_retries* times with exponential back-off."""

    def decorator(func):
        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            last_exception: Exception | None = None
            for attempt in range(1, max_retries + 2):
                try:
                    return func(*args, **kwargs)
                except Exception as exc:
                    last_exception = exc
                    if attempt <= max_retries:
                        delay = backoff_base ** attempt
                        logger.warning(
                            "Tool '%s' failed (attempt %d/%d): %s — retrying in %ds…",
                            func.__name__,
                            attempt,
                            max_retries + 1,
                            exc,
                            delay,
                        )
                        time.sleep(delay)
                    else:
                        logger.error(
                            "Tool '%s' exhausted all %d attempts. Last error: %s",
                            func.__name__,
                            max_retries + 1,
                            exc,
                        )

            assert last_exception is not None
            if fallback is not None:
                return fallback(last_exception)
            return (
                f"Error: tool '{func.__name__}' failed after "
                f"{max_retries + 1} attempts. Last error: {last_exception}"
            )

        return wrapper

    return decorator


# ---------------------------------------------------------------------------
# Lazy Clients (OpenAI embeddings + Pinecone index)
# ---------------------------------------------------------------------------

_openai_client: OpenAI | None = None
_openai_lock = threading.Lock()

_pinecone_index: Any = None
_pinecone_lock = threading.Lock()


def _get_openai_client() -> OpenAI:
    """Lazily initialize the OpenAI client used for query embeddings."""
    global _openai_client
    if _openai_client is None:
        with _openai_lock:
            if _openai_client is None:
                _openai_client = OpenAI(api_key=OPENAI_API_KEY)
    return _openai_client


def _get_pinecone_index() -> Any:
    """Lazily initialize the Pinecone index handle."""
    global _pinecone_index
    if _pinecone_index is None:
        with _pinecone_lock:
            if _pinecone_index is None:
                pc = Pinecone(api_key=PINECONE_API_KEY)
                _pinecone_index = pc.Index(name=PINECONE_INDEX_NAME)
    return _pinecone_index


@traceable(run_type="embedding", name="openai_embed_query")
def _embed_query(text: str) -> list[float]:
    """Embed a single text string using OpenAI. Traced by LangSmith."""
    client = _get_openai_client()
    response = client.embeddings.create(
        input=[text],
        model=EMBEDDING_MODEL,
    )
    return response.data[0].embedding


# ---------------------------------------------------------------------------
# Safe Date Parsing & Filtering
# ---------------------------------------------------------------------------

_ISO_DATE_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
_URL_DATE_RE = re.compile(r"/(\d{4})/(\d{2})/(\d{2})/")
_MONTH_DATE_RE = re.compile(
    r"\b("
    r"(?:January|February|March|April|May|June|July|August|September|October|November|December|"
    r"Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)"
    r"\.?\s+\d{1,2},\s+\d{4}"
    r")\b"
)


def _parse_date(raw_date: str | None, url: str = "") -> date | None:
    """Parse an article or cutoff date into a `datetime.date`, or `None`.

    Checks in order:
      1. First YYYY-MM-DD in *raw_date*
      2. First month-name date (e.g. 'July 30, 2026') in *raw_date*
      3. /YYYY/MM/DD/ inside *url*
      4. `None` if nothing matches
    """
    text = str(raw_date or "").strip()

    iso_match = _ISO_DATE_RE.search(text)
    if iso_match:
        try:
            return datetime.strptime(iso_match.group(1), "%Y-%m-%d").date()
        except ValueError:
            pass

    month_match = _MONTH_DATE_RE.search(text)
    if month_match:
        token = month_match.group(1).replace("Sept", "Sep").replace(".", "")
        for fmt in ("%B %d, %Y", "%b %d, %Y"):
            try:
                return datetime.strptime(token, fmt).date()
            except ValueError:
                continue

    url_match = _URL_DATE_RE.search(str(url or ""))
    if url_match:
        candidate = f"{url_match.group(1)}-{url_match.group(2)}-{url_match.group(3)}"
        try:
            return datetime.strptime(candidate, "%Y-%m-%d").date()
        except ValueError:
            pass

    return None


def _match_date(match: Any) -> date | None:
    """Extract and parse the publication date from a Pinecone match."""
    meta = getattr(match, "metadata", None) or {}
    return _parse_date(meta.get("date", ""), meta.get("url", ""))


def _filter_matches_by_date(matches: list[Any], min_date: date) -> list[Any]:
    """Filter matches to those dated on/after *min_date*, falling back if empty."""
    filtered = [
        m for m in matches
        if (article_date := _match_date(m)) is not None and article_date >= min_date
    ]
    if not filtered:
        logger.info(
            "Date filter (%s) removed all results — falling back to unfiltered.",
            min_date.isoformat(),
        )
        return matches
    return filtered


def _apply_recency_boost(
    ranked: list[tuple[Any, float]],
    half_life_days: int = RECENCY_HALF_LIFE_DAYS,
    boost_weight: float = RECENCY_BOOST_WEIGHT,
    *,
    today: date | None = None,
) -> list[tuple[Any, float]]:
    """Blend relevance scores with a soft UTC time-decay recency bonus.

    Formula:
        recency_weight = 1 / (1 + age_days / half_life_days)   (or 0.5 if undated)
        final_score = relevance * ((1 - boost_weight) + boost_weight * recency_weight)
    """
    if not ranked or boost_weight <= 0.0:
        return ranked

    ref_today = today or datetime.now(timezone.utc).date()
    needs_sigmoid = any(score < 0.0 or score > 1.0 for _, score in ranked)

    boosted: list[tuple[Any, float]] = []
    for match, raw_score in ranked:
        rel = (
            1.0 / (1.0 + math.exp(-max(-50.0, min(50.0, float(raw_score)))))
            if needs_sigmoid
            else float(raw_score)
        )
        article_date = _match_date(match)
        if article_date is None:
            # Neutral recency factor so undated articles are neither penalized
            # as decades old nor artificially promoted above fresh news.
            recency_weight = 0.5
        else:
            age_days = max(0, (ref_today - article_date).days)
            recency_weight = 1.0 / (1.0 + age_days / max(1, half_life_days))
        final_score = rel * ((1.0 - boost_weight) + boost_weight * recency_weight)
        boosted.append((match, final_score))

    boosted.sort(key=lambda item: item[1], reverse=True)
    return boosted


def _format_kb_matches(
    ranked: list[tuple[Any, float]],
    score_label: str,
) -> str:
    """Format ranked KB matches into numbered text blocks."""
    output: list[str] = []
    for i, (match, score) in enumerate(ranked, 1):
        meta = match.metadata or {}
        output.append(
            f"[{i}] {meta.get('title', 'Untitled')} "
            f"({meta.get('date', 'unknown date')})\n"
            f"    {score_label}: {score:.4f}\n"
            f"    Summary: {meta.get('summary', 'No summary')}\n"
            f"    URL: {meta.get('url', '')}"
        )
    return "\n\n".join(output) if output else "No relevant articles found after filtering."


# ---------------------------------------------------------------------------
# Knowledge Base Tool
# ---------------------------------------------------------------------------

@tool(
    "search_knowledge_base",
    description=(
        "Search the internal knowledge base of Nigerian financial "
        "news articles from Nairametrics. Use this FIRST for any question "
        "about Nigerian finance, economy, banking, markets, or policy. "
        "Returns article summaries with titles, dates, and URLs.\n\n"
        "Args:\n"
        "  query: The search query.\n"
        "  cutoff_date: Optional earliest date in strict YYYY-MM-DD format "
        "(e.g. '2026-03-01' or '2024-01-01'). NEVER pass month names or "
        "phrases like 'March 2026', 'last 2 months', or '2024'. Only articles "
        "on or after this date are returned. If the user asks about a relative "
        "or historical period (e.g. 'last 2 months', 'Q4 2023', 'first half of "
        "2024'), compute the period's start date in YYYY-MM-DD and pass it. "
        "Leave empty ('') if no timeframe is mentioned (searches the full "
        "archive with a soft preference for newer articles)."
    ),
)
def search_knowledge_base(query: str, cutoff_date: str = "") -> str:
    """Embed *query* and retrieve the top-k articles from Pinecone."""
    strategy = RETRIEVAL_STRATEGY.strip().lower()
    if strategy not in _VALID_STRATEGIES:
        raise ValueError(
            f"Invalid RETRIEVAL_STRATEGY {strategy!r}. "
            f"Expected one of {sorted(_VALID_STRATEGIES)}."
        )

    @retry(
        max_retries=2,
        fallback=lambda e: f"Knowledge base temporarily unavailable. Error: {e}",
    )
    def _search(q: str) -> str:
        query_vector = _embed_query(q)
        results = _get_pinecone_index().query(
            vector=query_vector,
            top_k=PINECONE_TOP_K,
            include_metadata=True,
        )

        if not results.matches:
            return "No relevant articles found in the knowledge base."

        explicit_min_date = _parse_date(cutoff_date) if cutoff_date else None
        if explicit_min_date is not None:
            filtered = _filter_matches_by_date(results.matches, explicit_min_date)
        else:
            filtered = list(results.matches)

        if strategy == "chronological":
            if explicit_min_date is None:
                default_min_date = (
                    datetime.now(timezone.utc).date()
                    - relativedelta(months=DEFAULT_CUTOFF_MONTHS)
                )
                filtered = _filter_matches_by_date(filtered, default_min_date)
            filtered = sorted(
                filtered,
                key=lambda m: _match_date(m) or date.min,
                reverse=True,
            )
            ranked = [(m, float(getattr(m, "score", 0.0))) for m in filtered[:RERANKER_TOP_K]]
            return _format_kb_matches(ranked, "Cosine score")

        if strategy == "reranker":
            if USE_RERANKER:
                ranked, used_fallback = rerank_with_status(q, filtered, top_k=RERANKER_TOP_K)
                label = "Cosine score" if used_fallback else "Relevance"
                return _format_kb_matches(ranked, label)
            ranked = [(m, float(getattr(m, "score", 0.0))) for m in filtered[:RERANKER_TOP_K]]
            return _format_kb_matches(ranked, "Cosine score")

        # hybrid — explicit cutoff (if given) OR soft recency boost + rerank
        if USE_RERANKER:
            if explicit_min_date is not None:
                ranked, used_fallback = rerank_with_status(q, filtered, top_k=RERANKER_TOP_K)
            else:
                all_ranked, used_fallback = rerank_with_status(q, filtered, top_k=len(filtered))
                ranked = _apply_recency_boost(all_ranked)[:RERANKER_TOP_K]
            label = "Cosine score" if used_fallback else "Relevance"
            return _format_kb_matches(ranked, label)

        base_ranked = [(m, float(getattr(m, "score", 0.0))) for m in filtered]
        if explicit_min_date is not None:
            ranked = base_ranked[:RERANKER_TOP_K]
        else:
            ranked = _apply_recency_boost(base_ranked)[:RERANKER_TOP_K]
        return _format_kb_matches(ranked, "Cosine score")

    return _search(query)
