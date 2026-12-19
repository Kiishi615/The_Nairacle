"""
Mini App REST API — endpoints for the Telegram WebView frontend.

All endpoints validate Telegram initData via the verify_telegram_auth
dependency. The Mini App frontend calls these to list sessions, browse
history, switch sessions, etc.
"""

import asyncio
from collections import defaultdict, deque
import json
import logging
import re
import time
from datetime import datetime, timezone
from typing import Literal
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, field_validator

from research_agent import config as _config
from research_agent.auth import verify_telegram_auth
from research_agent.sessions.manager import SessionManager

router = APIRouter(prefix="/api", tags=["mini-app"])

sm = SessionManager()
logger = logging.getLogger("research_agent.api")

# Default timeout for agent calls — prevents infinite hangs
_AGENT_TIMEOUT = 120  # seconds

# Tool name → user-friendly label for streaming status indicators
_TOOL_LABELS = {
    "search_knowledge_base": "Searching knowledge base",
    "search_the_internet": "Searching the internet",
    "deep_market_research": "Conducting deep research",
    "lookup_nigerian_ticker": "Looking up ticker",
    "search_stock_price": "Fetching live price",
    "search_historic_stock_price": "Fetching historic prices",
    "compute_ema": "Computing EMA",
    "escalate_to_opus": "Deep analysis with Opus",
}

# Tool name → completed source label shown under "Research sources"
_TOOL_SOURCE_LABELS = {
    "search_knowledge_base": "Knowledge base",
    "search_the_internet": "Web search",
    "deep_market_research": "Deep research",
    "lookup_nigerian_ticker": "NGX ticker directory",
    "search_stock_price": "TradingView live prices",
    "search_historic_stock_price": "NGX historic prices",
    "compute_ema": "EMA technical analysis",
    "escalate_to_opus": "Deep analysis",
}

_WEB_RESEARCH_TOOLS = {"search_the_internet", "deep_market_research"}
_URL_RE = re.compile(r"https?://[^\s<>\"'\)\]]+")
_INDEXED_TITLE_RE = re.compile(r"^\s*\[\d+\]\s+(.+)$")


def _clip_phrase(text: object, max_len: int = 56) -> str:
    cleaned = " ".join(str(text or "").split()).strip()
    if len(cleaned) <= max_len:
        return cleaned
    return cleaned[: max_len - 1].rstrip() + "…"


_NAIRA_FX_RE = re.compile(
    r"\b(naira|ngn|usd/ngn|fx|forex|exchange\s+rate|dollar|parallel\s+market)\b",
    re.IGNORECASE,
)
_CBN_RE = re.compile(
    r"\b(cbn|mpr|mpc|central\s+bank|interest\s+rate|monetary\s+policy)\b",
    re.IGNORECASE,
)

_KB_PROVERBS = (
    "More than one road to the market — checking them all.",
    "One tree does not make a forest — gathering more sources.",
    "Even the market woman checks yesterday's price before calling today's.",
)

_WEB_TEMPLATES = (
    'Listening to what the market is saying on "{q}"',
    'More than one road to the market — searching the web for "{q}"',
    'One tree does not make a forest — gathering live sources on "{q}"',
)

_WEB_FALLBACKS = (
    "Listening to what the market is saying today.",
    "More than one road to the market — checking live sources.",
    "One tree does not make a forest — gathering live sources.",
)

_HISTORY_TEMPLATES = (
    "An elder looks back to see what tripped him — checking {target}",
    "Even the market woman checks yesterday's price — pulling {target}",
    "We look at where we slipped, not only where we fell — tracing {target}",
)

_DEEP_PROVERB = "The pot that will taste pepper must first feel the fire — thinking deeply."
_NAIRA_PROVERB = "The naira has many moods — checking which one it woke up with."
_CBN_PROVERB = "The CBN has spoken — interpreting the move."


def _pick_phrase(options: tuple[str, ...], seed: str) -> str:
    idx = sum(ord(ch) for ch in seed) % len(options)
    return options[idx]


def _topic_proverb(text: str, *, include_query: bool = False) -> str | None:
    if _CBN_RE.search(text):
        return f'The CBN has spoken — checking "{text}"' if include_query and text else _CBN_PROVERB
    if _NAIRA_FX_RE.search(text):
        return f'The naira has many moods — checking "{text}"' if include_query and text else _NAIRA_PROVERB
    return None


def _describe_tool_start(tool_name: str, tool_input: object) -> str:
    """Pair tight Yoruba proverbs with what the active tool is actually doing."""
    args: dict = {}
    if isinstance(tool_input, dict):
        args = tool_input
    elif isinstance(tool_input, str) and tool_input.strip():
        try:
            parsed = json.loads(tool_input)
            if isinstance(parsed, dict):
                args = parsed
            else:
                args = {"query": tool_input}
        except Exception:
            args = {"query": tool_input}

    if tool_name == "search_knowledge_base":
        q = _clip_phrase(args.get("query", ""))
        return _topic_proverb(q, include_query=False) or _pick_phrase(_KB_PROVERBS, q or tool_name)

    if tool_name == "search_the_internet":
        q = _clip_phrase(args.get("query", ""))
        topic = _topic_proverb(q, include_query=True)
        if topic:
            return topic
        if q:
            return _pick_phrase(_WEB_TEMPLATES, q).format(q=q)
        return _WEB_FALLBACKS[0]

    if tool_name == "deep_market_research":
        focus = _clip_phrase(args.get("sub_topic") or args.get("query", ""))
        topic = _topic_proverb(focus, include_query=True)
        if topic:
            return topic
        if focus:
            return f'The pot that will taste pepper must first feel the fire — digging into "{focus}"'
        return _DEEP_PROVERB

    if tool_name == "escalate_to_opus":
        return _DEEP_PROVERB

    if tool_name == "lookup_nigerian_ticker":
        term = _clip_phrase(args.get("search_term", ""), 40)
        if term:
            return f'Numbers speak first, then I speak — locating "{term}" on the NGX'
        return "Numbers speak first, then I speak — locating NGX ticker"

    if tool_name == "search_stock_price":
        ticker = _clip_phrase(args.get("ticker", ""), 30)
        if ticker:
            return f"The crab watches its head with its own eyes — watching {ticker} numbers"
        return "The crab watches its head with its own eyes — watching the numbers"

    if tool_name == "search_historic_stock_price":
        stock = _clip_phrase(args.get("stock_name", ""), 36)
        start = str(args.get("start_date") or "").strip()
        end = str(args.get("end_date") or "").strip()
        if stock and start and end:
            target = f"{stock} history ({start} to {end})"
        elif stock and start:
            target = f"{stock} on {start}"
        elif stock:
            target = f"{stock} history"
        else:
            target = "price history"
        return _pick_phrase(_HISTORY_TEMPLATES, stock + start or tool_name).format(target=target)

    if tool_name == "compute_ema":
        stock = _clip_phrase(args.get("stock_name", ""), 36)
        if stock:
            return f"Numbers speak first, then I speak — computing {stock} EMA"
        return "Numbers speak first, then I speak — computing EMA"

    return _TOOL_LABELS.get(tool_name, "Listening to what the market is saying today.")


def _tool_output_text(output: object) -> str:
    if output is None:
        return ""
    if isinstance(output, str):
        return output
    content = getattr(output, "content", None)
    if content is not None:
        return extract_message_text(content)
    return str(output)


def _extract_web_sources(text: str, max_sources: int = 8) -> list[dict[str, str]]:
    """Extract deduplicated {label, url, title?} dicts from web/deep research tool output."""
    sources: list[dict[str, str]] = []
    seen_urls: set[str] = set()
    pending_title = ""

    for raw_line in text.splitlines():
        line = raw_line.strip()
        title_match = _INDEXED_TITLE_RE.match(line)
        if title_match:
            candidate = title_match.group(1).strip()
            if not candidate.startswith(("http://", "https://")):
                pending_title = candidate

        for match in _URL_RE.findall(line):
            url = match.rstrip(".,;:!?")
            if url in seen_urls:
                continue
            parsed = urlparse(url)
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                continue
            seen_urls.add(url)
            domain = parsed.netloc.lower()
            if domain.startswith("www."):
                domain = domain[4:]
            entry: dict[str, str] = {"label": domain, "url": url}
            if pending_title:
                entry["title"] = pending_title
                pending_title = ""
            sources.append(entry)
            if len(sources) >= max_sources:
                return sources

    return sources


def _extract_tool_sources(tool_name: str, output: object) -> list[dict[str, str]]:
    """Convert a completed tool execution into user-facing source attribution entries."""
    if tool_name == "search_knowledge_base":
        return [{"label": "Knowledge base"}]

    if tool_name in _WEB_RESEARCH_TOOLS:
        web_sources = _extract_web_sources(_tool_output_text(output))
        if web_sources:
            return web_sources
        return [{"label": _TOOL_SOURCE_LABELS[tool_name]}]

    label = _TOOL_SOURCE_LABELS.get(tool_name, tool_name)
    return [{"label": label}]


def _merge_sources(target: list[dict[str, str]], new_items: list[dict[str, str]]) -> None:
    seen = {(item.get("label", ""), item.get("url", "")) for item in target}
    for item in new_items:
        key = (item.get("label", ""), item.get("url", ""))
        if key not in seen and item.get("label"):
            seen.add(key)
            target.append(item)


# ---------------------------------------------------------------------------
# Request / Response models
# ---------------------------------------------------------------------------

class RenameRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=100)

    @field_validator("title", mode="before")
    @classmethod
    def _strip_title(cls, v: object) -> object:
        if isinstance(v, str):
            return v.strip()
        return v


class MessageRequest(BaseModel):
    content: str = Field(..., min_length=1, max_length=16000)

    @field_validator("content", mode="before")
    @classmethod
    def _strip_content(cls, v: object) -> object:
        if isinstance(v, str):
            return v.strip()
        return v


class HistoryItem(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(..., min_length=1, max_length=16000)

    @field_validator("content", mode="before")
    @classmethod
    def _strip_item(cls, v: object) -> object:
        if isinstance(v, str):
            return v.strip()
        return v


class StatelessChatRequest(BaseModel):
    content: str = Field(..., min_length=1, max_length=16000)
    history: list[HistoryItem] = Field(default_factory=list, max_length=20)

    @field_validator("content", mode="before")
    @classmethod
    def _strip_content(cls, v: object) -> object:
        if isinstance(v, str):
            return v.strip()
        return v


# ---------------------------------------------------------------------------
# In-memory sliding-window rate limiter (protects free demo quota)
# ---------------------------------------------------------------------------

_RATE_WINDOW_SECONDS = 3600.0
_rate_buckets: dict[str, deque[float]] = defaultdict(deque)


def _client_rate_key(request: Request) -> str:
    forwarded = request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
    if forwarded:
        return f"ip:{forwarded}"
    anon = request.headers.get("X-Anonymous-User-Id", "").strip()
    if anon:
        return f"anon:{anon}"
    host = request.client.host if request.client else "unknown"
    return f"ip:{host}"


def _enforce_demo_rate_limit(request: Request) -> None:
    if not getattr(_config, "DEMO_MODE", False):
        return
    limit = int(getattr(_config, "DEMO_RATE_LIMIT_PER_HOUR", 30))
    if limit <= 0:
        return
    now = time.monotonic()
    key = _client_rate_key(request)
    bucket = _rate_buckets[key]
    cutoff = now - _RATE_WINDOW_SECONDS
    while bucket and bucket[0] <= cutoff:
        bucket.popleft()
    if len(bucket) >= limit:
        raise HTTPException(
            status_code=429,
            detail="Hourly demo limit reached. Please try again later.",
        )
    bucket.append(now)


async def _build_stateless_messages(
    user_content: str,
    history: list[HistoryItem],
) -> list[dict[str, str]]:
    """Build agent message list from browser-cached conversation history (zero DB I/O)."""
    from research_agent.reformulator import reformulate

    window_size = int(getattr(_config, "CONTEXT_WINDOW_SIZE", 8))
    recent = [{"role": m.role, "content": m.content} for m in history[-window_size:]]

    if recent:
        try:
            refined_query = await asyncio.to_thread(reformulate, user_content, recent, "")
        except Exception as exc:
            logger.warning("Stateless reformulation failed: %s — using raw message", exc)
            refined_query = user_content
    else:
        refined_query = user_content

    return [*recent, {"role": "user", "content": refined_query}]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def extract_message_text(content) -> str:
    """Normalize LLM message content (str or list of content blocks) to text."""
    try:
        from research_agent import agent as agent_mod
    except ImportError:
        agent_mod = None

    fn = getattr(agent_mod, "extract_message_text", None) if agent_mod is not None else None
    if callable(fn):
        return fn(content)

    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("type", "text") == "text":
                text = block.get("text", "")
                if isinstance(text, str) and text:
                    parts.append(text)
        return "".join(parts)
    return str(content)


async def _verify_session_ownership(session_id: str, user_id: int):
    """Ensure the session belongs to the authenticated user."""
    session = await sm.load_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="Session not found")
    if session.user_id != user_id:
        raise HTTPException(status_code=403, detail="Access denied")
    return session


def _sse_event(event_type: str, data: dict) -> str:
    """Format a Server-Sent Event string."""
    payload = json.dumps(data, ensure_ascii=False)
    return f"event: {event_type}\ndata: {payload}\n\n"


async def build_agent_messages(
    session_id: str,
    user_content: str,
    session_manager: SessionManager | None = None,
) -> list[dict]:
    """Build the context + reformulated message list for the agent.

    Call BEFORE persisting the current user turn so the prompt is not duplicated.
    Shared by the REST API, SSE stream, and Telegram webhook handler.
    """
    from research_agent.reformulator import reformulate

    mgr = session_manager or sm
    context_msgs = await mgr.get_context_window(session_id)
    summary = await mgr.get_summary(session_id)

    try:
        refined_query = await asyncio.to_thread(
            reformulate, user_content, context_msgs, summary
        )
    except Exception as exc:
        logger.warning(
            "Reformulation failed for session %s: %s — using raw message",
            session_id,
            exc,
        )
        refined_query = user_content

    messages_for_agent = []
    if summary:
        messages_for_agent.append({
            "role": "system",
            "content": f"Conversation summary so far: {summary}",
        })
    for m in context_msgs:
        messages_for_agent.append(m)
    messages_for_agent.append({"role": "user", "content": refined_query})

    return messages_for_agent


_build_agent_messages = build_agent_messages


async def save_turn_and_summarize(
    session_id: str,
    user_content: str,
    assistant_reply: str,
    *,
    user_saved: bool = False,
    sources: list[dict] | None = None,
    session_manager: SessionManager | None = None,
) -> None:
    """Persist turn messages, auto-title the first exchange, and update summary."""
    mgr = session_manager or sm

    if not user_saved:
        await mgr.add_message(session_id, "user", user_content)
    await mgr.add_message(session_id, "assistant", assistant_reply, sources=sources)

    msg_count = await mgr.get_message_count(session_id)
    if msg_count <= 2:
        try:
            await mgr.auto_title(session_id, user_content, assistant_reply)
        except Exception as exc:
            logger.warning("Auto-title failed for session %s: %s", session_id, exc)

    try:
        await mgr.maybe_update_summary(session_id)
    except Exception as exc:
        logger.warning("Summary update failed for session %s: %s", session_id, exc)


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@router.post("/sessions/{session_id}/messages")
async def send_message(session_id: str, body: MessageRequest,
                       user_id: int = Depends(verify_telegram_auth)):
    """Accept a user message, run the agent, return the AI response."""
    from research_agent.agent import agent

    # Verify ownership
    await _verify_session_ownership(session_id, user_id)

    # 1. Build context BEFORE saving the current user turn to avoid duplication
    messages_for_agent = await build_agent_messages(session_id, body.content)

    # 2. Save the user message
    await sm.add_message(session_id, "user", body.content)

    # 3. Run the research agent with timeout
    try:
        result = await asyncio.wait_for(
            asyncio.to_thread(agent.invoke, {"messages": messages_for_agent}),
            timeout=_AGENT_TIMEOUT,
        )
        reply = extract_message_text(result["messages"][-1].content)
    except asyncio.TimeoutError:
        logger.error("Agent timed out after %ds for session %s", _AGENT_TIMEOUT, session_id)
        reply = "The research took too long. Try a more specific question."
    except Exception as e:
        logger.error("Agent error for session %s: %s", session_id, e, exc_info=True)
        # Sanitize — don't leak internals to the client
        reply = "I encountered an error while researching. Please try again."

    # 4. Save the assistant response, auto-title, and maybe summarize
    await save_turn_and_summarize(session_id, body.content, reply, user_saved=True)

    return {
        "message": {
            "role": "assistant",
            "content": reply,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
    }


# ---------------------------------------------------------------------------
# SSE Streaming Endpoint
# ---------------------------------------------------------------------------

@router.post("/sessions/{session_id}/messages/stream")
async def stream_message(session_id: str, body: MessageRequest,
                         user_id: int = Depends(verify_telegram_auth)):
    """Stream the agent's response token-by-token via Server-Sent Events.

    SSE event types:
        token      — {"content": "..."} — a text delta from the LLM
        tool_start — {"tool": "...", "label": "..."} — tool invocation began
        tool_end   — {"tool": "..."} — tool invocation finished
        done       — {"content": "..."} — final complete message
        error      — {"message": "..."} — something went wrong
    """
    from research_agent.agent import agent

    # Verify ownership (must happen before we return the StreamingResponse)
    await _verify_session_ownership(session_id, user_id)

    # Build context BEFORE saving the current user turn to avoid duplication
    messages_for_agent = await build_agent_messages(session_id, body.content)

    # Save the user message immediately
    await sm.add_message(session_id, "user", body.content)

    async def sse_generator():
        """Async generator that yields SSE events."""
        full_response = ""
        collected_sources: list[dict[str, str]] = []

        try:
            async with asyncio.timeout(_AGENT_TIMEOUT):
                async for event in agent.astream_events(
                    {"messages": messages_for_agent},
                    version="v2",
                ):
                    kind = event.get("event", "")
                    meta = event.get("metadata", {})

                    # --- Token deltas from the final LLM response ----------------
                    if kind == "on_chat_model_stream":
                        chunk = event.get("data", {}).get("chunk")
                        if chunk and hasattr(chunk, "content") and chunk.content:
                            # Only stream tokens from the model node, not from
                            # internal tool-calling sub-chains.
                            # create_agent (langchain v1.2+) uses "model";
                            # legacy create_react_agent used "agent".
                            node = meta.get("langgraph_node", "")
                            if node in ("model", "agent"):
                                text = extract_message_text(chunk.content)
                                if text:
                                    full_response += text
                                    yield _sse_event("token", {"content": text})

                    # --- Tool lifecycle ------------------------------------------
                    elif kind == "on_tool_start":
                        tool_name = event.get("name", "unknown")
                        tool_input = event.get("data", {}).get("input")
                        label = _describe_tool_start(tool_name, tool_input)
                        yield _sse_event("tool_start", {
                            "tool": tool_name,
                            "label": label,
                        })

                    elif kind == "on_tool_end":
                        tool_name = event.get("name", "unknown")
                        tool_output = event.get("data", {}).get("output")
                        sources = _extract_tool_sources(tool_name, tool_output)
                        _merge_sources(collected_sources, sources)
                        yield _sse_event("tool_end", {
                            "tool": tool_name,
                            "sources": sources,
                        })

        except asyncio.TimeoutError:
            logger.error("Stream timed out after %ds for session %s", _AGENT_TIMEOUT, session_id)
            yield _sse_event("error", {
                "message": "The research took too long. Try a more specific question."
            })
            full_response = full_response or "The research took too long. Try a more specific question."

        except Exception as e:
            logger.error("Stream error for session %s: %s", session_id, e, exc_info=True)
            yield _sse_event("error", {
                "message": "I encountered an error while researching. Please try again."
            })
            full_response = full_response or "I encountered an error while researching. Please try again."

        if not full_response:
            full_response = "I wasn't able to generate a response. Please try again."

        # Persist assistant turn BEFORE yielding `done` so disconnects or immediate
        # sidebar reloads never lose the message or miss the generated title.
        await save_turn_and_summarize(
            session_id,
            body.content,
            full_response,
            user_saved=True,
            sources=collected_sources,
        )

        yield _sse_event("done", {
            "content": full_response,
            "sources": collected_sources,
        })

    return StreamingResponse(
        sse_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",  # Disable nginx buffering
        },
    )


@router.get("/sessions")
async def list_sessions(page: int = Query(0, ge=0),
                        user_id: int = Depends(verify_telegram_auth)):
    """Return a paginated list of the user's sessions."""
    sessions = await sm.list_sessions(user_id, page=page)
    return {"sessions": sessions}


@router.get("/sessions/{session_id}/messages")
async def get_messages(session_id: str,
                       user_id: int = Depends(verify_telegram_auth)):
    """Return all messages for a session (full chat history)."""
    await _verify_session_ownership(session_id, user_id)
    messages = await sm.get_messages(session_id)
    return {"messages": messages}


@router.post("/sessions", status_code=201)
async def create_session(user_id: int = Depends(verify_telegram_auth)):
    """Create a new session and make it active."""
    session = await sm.create_session(user_id)
    return {"id": session.id, "title": session.title}


@router.post("/sessions/{session_id}/switch")
async def switch_session(session_id: str,
                         user_id: int = Depends(verify_telegram_auth)):
    """Switch the active session."""
    await _verify_session_ownership(session_id, user_id)
    await sm.switch_session(user_id, session_id)
    session = await sm.load_session(session_id)
    title = session.title if session else "Unknown"
    return {"ok": True, "title": title}


@router.put("/sessions/{session_id}/rename")
async def rename_session(session_id: str, body: RenameRequest,
                         user_id: int = Depends(verify_telegram_auth)):
    """Rename a session."""
    await _verify_session_ownership(session_id, user_id)
    await sm.rename_session(session_id, body.title)
    return {"ok": True}


@router.post("/chat")
async def stateless_chat(body: StatelessChatRequest, request: Request):
    """Stateless non-streaming research endpoint backed by browser-cached history (zero DB writes)."""
    from research_agent.agent import agent

    _enforce_demo_rate_limit(request)
    messages_for_agent = await _build_stateless_messages(body.content, body.history)

    try:
        result = await asyncio.wait_for(
            asyncio.to_thread(agent.invoke, {"messages": messages_for_agent}),
            timeout=_AGENT_TIMEOUT,
        )
        reply = extract_message_text(result["messages"][-1].content)
    except asyncio.TimeoutError:
        logger.error("Stateless agent timed out after %ds", _AGENT_TIMEOUT)
        reply = "The research took too long. Try a more specific question."
    except Exception as e:
        logger.error("Stateless agent error: %s", e, exc_info=True)
        reply = "I encountered an error while researching. Please try again."

    return {
        "message": {
            "role": "assistant",
            "content": reply,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "sources": [],
        }
    }


@router.post("/chat/stream")
async def stateless_chat_stream(body: StatelessChatRequest, request: Request):
    """Stateless SSE research endpoint backed by browser-cached history (zero DB writes)."""
    from research_agent.agent import agent

    _enforce_demo_rate_limit(request)
    messages_for_agent = await _build_stateless_messages(body.content, body.history)

    async def sse_generator():
        full_response = ""
        collected_sources: list[dict[str, str]] = []

        try:
            async with asyncio.timeout(_AGENT_TIMEOUT):
                async for event in agent.astream_events(
                    {"messages": messages_for_agent},
                    version="v2",
                ):
                    kind = event.get("event", "")
                    meta = event.get("metadata", {})

                    if kind == "on_chat_model_stream":
                        chunk = event.get("data", {}).get("chunk")
                        if chunk and hasattr(chunk, "content") and chunk.content:
                            node = meta.get("langgraph_node", "")
                            if node in ("model", "agent"):
                                text = extract_message_text(chunk.content)
                                if text:
                                    full_response += text
                                    yield _sse_event("token", {"content": text})

                    elif kind == "on_tool_start":
                        tool_name = event.get("name", "unknown")
                        tool_input = event.get("data", {}).get("input")
                        label = _describe_tool_start(tool_name, tool_input)
                        yield _sse_event("tool_start", {
                            "tool": tool_name,
                            "label": label,
                        })

                    elif kind == "on_tool_end":
                        tool_name = event.get("name", "unknown")
                        tool_output = event.get("data", {}).get("output")
                        sources = _extract_tool_sources(tool_name, tool_output)
                        _merge_sources(collected_sources, sources)
                        yield _sse_event("tool_end", {
                            "tool": tool_name,
                            "sources": sources,
                        })

        except asyncio.TimeoutError:
            logger.error("Stateless stream timed out after %ds", _AGENT_TIMEOUT)
            yield _sse_event("error", {
                "message": "The research took too long. Try a more specific question."
            })
            full_response = full_response or "The research took too long. Try a more specific question."

        except Exception as e:
            logger.error("Stateless stream error: %s", e, exc_info=True)
            yield _sse_event("error", {
                "message": "I encountered an error while researching. Please try again."
            })
            full_response = full_response or "I encountered an error while researching. Please try again."

        if not full_response:
            full_response = "I wasn't able to generate a response. Please try again."

        yield _sse_event("done", {
            "content": full_response,
            "sources": collected_sources,
        })

    return StreamingResponse(
        sse_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.delete("/sessions/{session_id}")
async def delete_session(session_id: str,
                         user_id: int = Depends(verify_telegram_auth)):
    """Delete a session and all its messages."""
    await _verify_session_ownership(session_id, user_id)
    await sm.delete_session(session_id)
    return {"ok": True}
