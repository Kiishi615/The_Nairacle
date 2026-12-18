"""
Reranker — hosted reranking for Pinecone retrieval results.

Uses Pinecone's Serverless Inference API (`pinecone-rerank-v0`) to reorder
candidate documents by query-passage relevance, improving precision over
embedding-only search.
"""

from __future__ import annotations

import logging
import threading
from typing import Any

from pinecone import Pinecone

from research_agent.config import PINECONE_API_KEY

logger = logging.getLogger("research_agent.reranker")

# ---------------------------------------------------------------------------
# Lazy Pinecone Client for Inference API
# ---------------------------------------------------------------------------
_pc: Pinecone | None = None
_pc_lock = threading.Lock()


def _get_pinecone_client() -> Pinecone:
    """Return a lazily-initialized Pinecone client for Inference API calls."""
    global _pc
    if _pc is None:
        with _pc_lock:
            if _pc is None:
                _pc = Pinecone(api_key=PINECONE_API_KEY)
    return _pc


def rerank_with_status(
    query: str,
    matches: list[Any],
    top_k: int,
) -> tuple[list[tuple[Any, float]], bool]:
    """Rerank Pinecone matches using Pinecone's `pinecone-rerank-v0` model.

    Args:
        query:   The user's search query.
        matches: List of Pinecone ScoredVector objects (must have `.metadata`).
        top_k:   How many results to keep after reranking.

    Returns:
        A tuple of `(scored, used_fallback)` where:
          - `scored` is a list of `(match, score)` tuples trimmed to *top_k*.
          - `used_fallback` is `False` when scores come from `pinecone-rerank-v0`,
            and `True` when the API failed and original cosine similarity scores
            were returned instead.
    """
    if not matches:
        return [], False

    passages = []
    for m in matches:
        meta = m.metadata or {}
        article_date = str(meta.get("date", "")).strip()
        date_prefix = f"Date: {article_date}. " if article_date else ""
        text = (
            f"{date_prefix}"
            f"{meta.get('title', '')}. "
            f"{meta.get('summary', '')}"
        )
        passages.append(text)

    try:
        client = _get_pinecone_client()
        result = client.inference.rerank(
            model="pinecone-rerank-v0",
            query=query,
            documents=passages,
            top_n=top_k,
            return_documents=False,
        )

        scored: list[tuple[Any, float]] = []
        for r in result.data:
            idx = r.index if hasattr(r, "index") else r["index"]
            score = r.score if hasattr(r, "score") else r["score"]
            scored.append((matches[idx], float(score)))

        return scored, False
    except Exception as exc:
        logger.error(
            "Pinecone Inference rerank (pinecone-rerank-v0) failed: %s — "
            "falling back to original cosine similarity scores (not cross-encoder scores)",
            exc,
        )
        fallback_scored = [
            (m, float(getattr(m, "score", 0.0))) for m in matches[:top_k]
        ]
        return fallback_scored, True


def rerank(query: str, matches: list[Any], top_k: int) -> list[tuple[Any, float]]:
    """Rerank Pinecone matches using Pinecone's `pinecone-rerank-v0` model.

    Returns a list of `(match, score)` tuples trimmed to *top_k*. If the
    inference API fails, logs an error and returns original cosine similarity
    scores. Use :func:`rerank_with_status` when callers need to distinguish
    reranker scores from cosine fallback scores explicitly.
    """
    scored, _ = rerank_with_status(query, matches, top_k)
    return scored
