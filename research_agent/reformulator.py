"""
Query Reformulator — makes the agent conversational.

Rewrites vague follow-up messages into standalone questions before
they hit the agent. Resolves pronouns ("What about their dividends?"
-> "What are Zenith Bank's dividend payments?") using conversation context.
"""

from __future__ import annotations

import logging
import threading
from typing import Any

from langchain.chat_models import init_chat_model
from langchain_core.output_parsers import StrOutputParser
from langchain_core.prompts import ChatPromptTemplate

from research_agent.config import CHAT_MODEL

logger = logging.getLogger("research_agent.reformulator")

# ---------------------------------------------------------------------------
# Reformulation Prompt & Lazy Chain
# ---------------------------------------------------------------------------

reformulation_prompt = ChatPromptTemplate.from_messages([
    ("system",
     "Rewrite the user's latest message as a standalone question that can "
     "be understood WITHOUT any conversation history. Resolve all pronouns "
     "and references using the conversation context provided. "
     "Do NOT answer the question — only rewrite it. "
     "If it is already a standalone question, return it as-is."),
    ("human",
     "Conversation summary:\n{summary}\n\n"
     "Recent messages:\n{recent_messages}\n\n"
     "User's latest message: {question}\n\n"
     "Standalone question:"),
])

_reformulation_chain: Any = None
_chain_lock = threading.Lock()


def _get_reformulation_chain() -> Any:
    """Lazily initialize and cache the reformulation LLM chain."""
    global _reformulation_chain
    if _reformulation_chain is None:
        with _chain_lock:
            if _reformulation_chain is None:
                model = init_chat_model(CHAT_MODEL)
                _reformulation_chain = reformulation_prompt | model | StrOutputParser()
    return _reformulation_chain


def reformulate(
    question: str,
    recent_messages: list[dict[str, Any]],
    summary: str = "",
) -> str:
    """Rewrite *question* as a standalone query using conversation context.

    Args:
        question:        The user's raw message.
        recent_messages: List of recent messages [{"role": ..., "content": ...}].
        summary:         Rolling conversation summary (may be empty).

    Returns:
        A standalone question string suitable for vector search / agent input.
        Falls back to the original question on any error.
    """
    if not recent_messages and not summary:
        return question

    try:
        formatted = "\n".join(
            f"{'User' if m['role'] == 'user' else 'Assistant'}: {m['content'][:200]}"
            for m in recent_messages[-10:]
        )

        chain = _get_reformulation_chain()
        result = chain.invoke({
            "question": question,
            "recent_messages": formatted,
            "summary": summary or "(none)",
        })

        return result.strip()

    except Exception as exc:
        logger.warning("Reformulation failed: %s — using raw question", exc)
        return question
