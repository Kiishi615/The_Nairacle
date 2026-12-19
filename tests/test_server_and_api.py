"""Integration tests for FastAPI server, Telegram auth, webhook, health, and REST/SSE API."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import quote

import pytest
from fastapi.middleware.cors import CORSMiddleware
from fastapi.testclient import TestClient

from research_agent import api as api_mod
from research_agent import auth as auth_mod
from research_agent import config as config_mod
from research_agent import main as main_mod
from research_agent import reformulator as reformulator_mod
from research_agent.sessions import database as db_mod


def _make_init_data(
    user: dict,
    bot_token: str,
    auth_date: int | None = None,
) -> str:
    """Build a valid Telegram Mini App HMAC-SHA256 signed initData string."""
    ts = int(time.time()) if auth_date is None else auth_date
    user_json = json.dumps(user, separators=(",", ":"))
    params = {
        "auth_date": str(ts),
        "query_id": "AAEAAAE",
        "user": user_json,
    }
    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(params.items()))
    secret_key = hmac.new(
        b"WebAppData", bot_token.encode(), hashlib.sha256
    ).digest()
    computed_hash = hmac.new(
        secret_key, data_check_string.encode(), hashlib.sha256
    ).hexdigest()
    encoded = [f"{k}={quote(v, safe='')}" for k, v in sorted(params.items())]
    encoded.append(f"hash={computed_hash}")
    return "&".join(encoded)


def _parse_sse(raw_text: str) -> list[tuple[str, dict]]:
    """Parse raw SSE text into a list of (event_name, json_data) tuples."""
    events: list[tuple[str, dict]] = []
    for block in raw_text.strip().split("\n\n"):
        if not block.strip():
            continue
        event_name = ""
        data_str = ""
        for line in block.splitlines():
            if line.startswith("event: "):
                event_name = line[len("event: "):].strip()
            elif line.startswith("data: "):
                data_str = line[len("data: "):].strip()
        if event_name and data_str:
            events.append((event_name, json.loads(data_str)))
    return events


@pytest.fixture()
def isolated_app(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Provide a TestClient backed by an isolated tmp_path SQLite DB and offline bot."""
    db_file = tmp_path / "test_sessions.db"
    monkeypatch.setattr(db_mod, "DB_PATH", db_file)
    monkeypatch.setattr(config_mod, "DB_PATH", db_file)
    monkeypatch.setattr(config_mod, "APP_ENV", "dev")
    monkeypatch.setattr(config_mod, "TELEGRAM_BOT_TOKEN", "123456:TEST_BOT_TOKEN")
    monkeypatch.setattr(main_mod, "WEBHOOK_SECRET", "test-webhook-secret")

    # Prevent lifespan from making live Telegram API calls
    class _FailingBuilder:
        def token(self, _token: str):
            return self

        def build(self):
            raise RuntimeError("offline test mode")

    monkeypatch.setattr(main_mod.Application, "builder", lambda: _FailingBuilder())

    # Prevent SessionManager LLM chains from hitting external APIs
    monkeypatch.setattr(api_mod.sm, "auto_title", AsyncMock(return_value=None))
    monkeypatch.setattr(api_mod.sm, "maybe_update_summary", AsyncMock(return_value=None))
    monkeypatch.setattr(main_mod.sm, "auto_title", AsyncMock(return_value=None))
    monkeypatch.setattr(main_mod.sm, "maybe_update_summary", AsyncMock(return_value=None))

    # Default reformulator echoes the raw prompt
    monkeypatch.setattr(
        sys.modules["research_agent.reformulator"],
        "reformulate",
        lambda q, history=None, summary="": q,
    )

    asyncio.run(db_mod.init_db())

    with TestClient(main_mod.app) as client:
        yield client


# ---------------------------------------------------------------------------
# Auth tests
# ---------------------------------------------------------------------------

def test_auth_prod_rejects_missing_auth_and_tampered_init_data(
    isolated_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(config_mod, "APP_ENV", "prod")

    # Missing both headers -> 401
    res_missing = isolated_app.get("/api/sessions")
    assert res_missing.status_code == 401

    # Tampered initData MUST still be rejected in prod -> 401
    res_bad = isolated_app.get(
        "/api/sessions",
        headers={
            "X-Telegram-Init-Data": "auth_date=1700000000&user=%7B%22id%22%3A42%7D&hash=badhash"
        },
    )
    assert res_bad.status_code == 401


def test_auth_prod_accepts_anonymous_web_uuid_and_isolates_users(
    isolated_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(config_mod, "APP_ENV", "prod")
    user_a = "550e8400-e29b-41d4-a716-446655440000"
    user_b = "660e8400-e29b-41d4-a716-446655440001"

    create_res = isolated_app.post(
        "/api/sessions",
        headers={"X-Anonymous-User-Id": user_a},
    )
    assert create_res.status_code == 201
    session_id = create_res.json()["id"]

    # Same UUID sees its session
    list_a = isolated_app.get("/api/sessions", headers={"X-Anonymous-User-Id": user_a})
    assert list_a.status_code == 200
    assert [s["id"] for s in list_a.json()["sessions"]] == [session_id]

    # Different UUID cannot access user_a's session
    other_res = isolated_app.get(
        f"/api/sessions/{session_id}/messages",
        headers={"X-Anonymous-User-Id": user_b},
    )
    assert other_res.status_code == 403


def test_auth_prod_accepts_valid_hmac_init_data(
    isolated_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(config_mod, "APP_ENV", "prod")
    init_data = _make_init_data(
        {"id": 55501, "first_name": "Ada"},
        config_mod.TELEGRAM_BOT_TOKEN,
    )

    create_res = isolated_app.post(
        "/api/sessions",
        headers={"X-Telegram-Init-Data": init_data},
    )
    assert create_res.status_code == 201
    session_id = create_res.json()["id"]

    # Another authenticated user cannot access user 55501's session
    other_init_data = _make_init_data(
        {"id": 55502, "first_name": "Bola"},
        config_mod.TELEGRAM_BOT_TOKEN,
    )
    other_res = isolated_app.get(
        f"/api/sessions/{session_id}/messages",
        headers={"X-Telegram-Init-Data": other_init_data},
    )
    assert other_res.status_code == 403


def test_auth_dev_allows_anonymous_and_fallback(
    isolated_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(config_mod, "APP_ENV", "dev")

    # Anonymous header works in dev
    res_anon = isolated_app.post(
        "/api/sessions",
        headers={"X-Anonymous-User-Id": "777"},
    )
    assert res_anon.status_code == 201
    sid_777 = res_anon.json()["id"]

    # Default dev user (12345) cannot read user 777's session
    res_default_forbidden = isolated_app.get(f"/api/sessions/{sid_777}/messages")
    assert res_default_forbidden.status_code == 403

    # Default dev user (12345) can list its own sessions
    res_default_ok = isolated_app.get("/api/sessions")
    assert res_default_ok.status_code == 200
    assert res_default_ok.json() == {"sessions": []}


# ---------------------------------------------------------------------------
# Webhook & CORS tests
# ---------------------------------------------------------------------------

def test_webhook_rejects_missing_and_wrong_secret(isolated_app: TestClient) -> None:
    res_missing = isolated_app.post("/webhook", json={"update_id": 1})
    assert res_missing.status_code == 403

    res_wrong = isolated_app.post(
        "/webhook",
        json={"update_id": 1},
        headers={"X-Telegram-Bot-Api-Secret-Token": "wrong-secret"},
    )
    assert res_wrong.status_code == 403


def test_webhook_uses_constant_time_compare_and_returns_503_when_bot_uninitialized(
    isolated_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    compare_calls: list[tuple[str, str]] = []
    real_compare = hmac.compare_digest

    def _spy_compare(a: str, b: str) -> bool:
        compare_calls.append((a, b))
        return real_compare(a, b)

    monkeypatch.setattr(main_mod.hmac, "compare_digest", _spy_compare)
    main_mod.app.state.bot_app = None
    main_mod.app.state.bot = None

    res = isolated_app.post(
        "/webhook",
        json={"update_id": 1},
        headers={"X-Telegram-Bot-Api-Secret-Token": "test-webhook-secret"},
    )
    assert res.status_code == 503
    assert compare_calls == [("test-webhook-secret", "test-webhook-secret")]


def test_cors_middleware_is_explicitly_restricted() -> None:
    cors_middlewares = [
        m for m in main_mod.app.user_middleware if m.cls is CORSMiddleware
    ]
    assert len(cors_middlewares) == 1
    kwargs = cors_middlewares[0].kwargs
    assert kwargs["allow_origins"] != ["*"]
    assert set(kwargs["allow_methods"]) == {"GET", "POST", "PUT", "DELETE", "OPTIONS"}
    assert set(kwargs["allow_headers"]) == {
        "Content-Type",
        "X-Telegram-Init-Data",
        "X-Anonymous-User-Id",
    }


# ---------------------------------------------------------------------------
# Health endpoint tests
# ---------------------------------------------------------------------------

def test_health_returns_200_when_db_healthy(isolated_app: TestClient) -> None:
    res = isolated_app.get("/health")
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "ok"
    assert body["db"] == "ok"
    assert body["bot"] in ("connected", "unavailable")


def test_health_returns_503_when_db_unavailable(
    isolated_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _broken_fetch_scalar(_sql: str, _params: tuple = ()):
        raise RuntimeError("sqlite unreachable")

    if hasattr(db_mod, "check_db_health"):
        monkeypatch.setattr(db_mod, "check_db_health", AsyncMock(return_value=False))
    else:
        monkeypatch.setattr(db_mod, "fetch_scalar", _broken_fetch_scalar)

    res = isolated_app.get("/health")
    assert res.status_code == 503
    body = res.json()
    assert body["status"] == "unhealthy"
    assert body["db"] == "unavailable"


# ---------------------------------------------------------------------------
# REST & SSE message pipeline tests
# ---------------------------------------------------------------------------

def test_send_message_avoids_duplicate_user_turn_and_normalizes_list_content(
    isolated_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    recorded_calls: list[tuple[dict, dict]] = []

    class _FakeAgent:
        def invoke(self, payload: dict, **kwargs):
            recorded_calls.append((payload, kwargs))
            return {
                "messages": [
                    SimpleNamespace(
                        content=[
                            {"type": "text", "text": "Dangote Cement "},
                            {"type": "tool_use", "id": "t1"},
                            {"type": "text", "text": "grew 18% YoY."},
                        ]
                    )
                ]
            }

    monkeypatch.setattr(sys.modules["research_agent.agent"], "agent", _FakeAgent())

    session_id = isolated_app.post("/api/sessions").json()["id"]

    # Turn 1
    r1 = isolated_app.post(
        f"/api/sessions/{session_id}/messages",
        json={"content": "  How did Dangote Cement perform?  "},
    )
    assert r1.status_code == 200
    assert r1.json()["message"]["content"] == "Dangote Cement grew 18% YoY."

    # Verify Turn 1 had exactly 1 user message and no thread_id/config kwarg
    payload_1, kwargs_1 = recorded_calls[0]
    assert kwargs_1 == {}
    assert payload_1["messages"] == [
        {"role": "user", "content": "How did Dangote Cement perform?"}
    ]

    # Turn 2 — should include Turn 1 (user + assistant) + Turn 2 (user) ONCE
    r2 = isolated_app.post(
        f"/api/sessions/{session_id}/messages",
        json={"content": "What about its margins?"},
    )
    assert r2.status_code == 200
    payload_2, kwargs_2 = recorded_calls[1]
    assert kwargs_2 == {}
    assert payload_2["messages"] == [
        {"role": "user", "content": "How did Dangote Cement perform?"},
        {"role": "assistant", "content": "Dangote Cement grew 18% YoY."},
        {"role": "user", "content": "What about its margins?"},
    ]


def test_stream_message_avoids_duplicate_user_turn_and_normalizes_list_chunks(
    isolated_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    recorded_calls: list[tuple[dict, dict]] = []

    class _FakeStreamAgent:
        async def astream_events(self, payload: dict, **kwargs):
            recorded_calls.append((payload, kwargs))
            yield {"event": "on_tool_start", "name": "search_stock_price", "metadata": {}}
            yield {"event": "on_tool_end", "name": "search_stock_price", "metadata": {}}
            yield {
                "event": "on_chat_model_stream",
                "metadata": {"langgraph_node": "model"},
                "data": {"chunk": SimpleNamespace(content="GTCO ")},
            }
            yield {
                "event": "on_chat_model_stream",
                "metadata": {"langgraph_node": "model"},
                "data": {
                    "chunk": SimpleNamespace(
                        content=[
                            {"type": "text", "text": "trades at ₦50."},
                            {"type": "thinking", "thinking": "ignored"},
                        ]
                    )
                },
            }

    monkeypatch.setattr(sys.modules["research_agent.agent"], "agent", _FakeStreamAgent())

    session_id = isolated_app.post("/api/sessions").json()["id"]
    res = isolated_app.post(
        f"/api/sessions/{session_id}/messages/stream",
        json={"content": "Check GTCO price"},
    )
    assert res.status_code == 200

    # No duplicate user turn and no config/thread_id passed
    assert len(recorded_calls) == 1
    payload, kwargs = recorded_calls[0]
    assert kwargs == {"version": "v2"}
    assert payload["messages"] == [{"role": "user", "content": "Check GTCO price"}]

    events = _parse_sse(res.text)
    event_types = [e[0] for e in events]
    assert event_types == ["tool_start", "tool_end", "token", "token", "done"]
    assert events[-1] == (
        "done",
        {
            "content": "GTCO trades at ₦50.",
            "sources": [{"label": "TradingView live prices"}],
        },
    )

    # Persisted messages contain user + normalized assistant reply
    history = isolated_app.get(f"/api/sessions/{session_id}/messages").json()["messages"]
    assert [(m["role"], m["content"]) for m in history] == [
        ("user", "Check GTCO price"),
        ("assistant", "GTCO trades at ₦50."),
    ]


def test_stream_message_enforces_timeout(
    isolated_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _SlowAgent:
        async def astream_events(self, payload: dict, **kwargs):
            await asyncio.sleep(0.5)
            yield {
                "event": "on_chat_model_stream",
                "metadata": {"langgraph_node": "model"},
                "data": {"chunk": SimpleNamespace(content="too late")},
            }

    monkeypatch.setattr(sys.modules["research_agent.agent"], "agent", _SlowAgent())
    monkeypatch.setattr(api_mod, "_AGENT_TIMEOUT", 0.05)

    session_id = isolated_app.post("/api/sessions").json()["id"]
    res = isolated_app.post(
        f"/api/sessions/{session_id}/messages/stream",
        json={"content": "Slow query"},
    )
    assert res.status_code == 200
    events = _parse_sse(res.text)
    assert any(
        ev == "error" and "took too long" in data.get("message", "")
        for ev, data in events
    )
    assert events[-1][0] == "done"


def test_telegram_handle_message_normalizes_list_content_and_no_duplicate_turn(
    isolated_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    recorded_calls: list[tuple[dict, dict]] = []

    class _FakeTelegramAgent:
        def invoke(self, payload: dict, **kwargs):
            recorded_calls.append((payload, kwargs))
            return {
                "messages": [
                    SimpleNamespace(
                        content=[
                            {"type": "text", "text": "CBN held MPR at 27.5%."}
                        ]
                    )
                ]
            }

    monkeypatch.setattr(main_mod, "agent", _FakeTelegramAgent())

    replies: list[str] = []

    async def _reply_text(text: str):
        replies.append(text)

    fake_update = SimpleNamespace(
        effective_user=SimpleNamespace(id=8888),
        message=SimpleNamespace(text="What is the CBN rate?", reply_text=_reply_text),
    )

    asyncio.run(main_mod.handle_message(fake_update, None))

    assert len(recorded_calls) == 1
    payload, kwargs = recorded_calls[0]
    assert kwargs == {}
    assert payload["messages"] == [
        {"role": "user", "content": "What is the CBN rate?"}
    ]
    assert replies == ["CBN held MPR at 27.5%."]


# ---------------------------------------------------------------------------
# Input validation tests
# ---------------------------------------------------------------------------

def test_input_validation_rejects_blank_oversized_and_negative_page(
    isolated_app: TestClient,
) -> None:
    session_id = isolated_app.post("/api/sessions").json()["id"]

    # Message content validation
    assert isolated_app.post(
        f"/api/sessions/{session_id}/messages", json={"content": ""}
    ).status_code == 422
    assert isolated_app.post(
        f"/api/sessions/{session_id}/messages", json={"content": "   \t\n  "}
    ).status_code == 422
    assert isolated_app.post(
        f"/api/sessions/{session_id}/messages", json={"content": "a" * 16001}
    ).status_code == 422
    assert isolated_app.post(
        f"/api/sessions/{session_id}/messages/stream", json={"content": "   "}
    ).status_code == 422

    # Rename title validation
    assert isolated_app.put(
        f"/api/sessions/{session_id}/rename", json={"title": ""}
    ).status_code == 422
    assert isolated_app.put(
        f"/api/sessions/{session_id}/rename", json={"title": "    "}
    ).status_code == 422
    assert isolated_app.put(
        f"/api/sessions/{session_id}/rename", json={"title": "x" * 101}
    ).status_code == 422

    ok_rename = isolated_app.put(
        f"/api/sessions/{session_id}/rename", json={"title": "  Q4 Banking  "}
    )
    assert ok_rename.status_code == 200

    # Negative page rejected
    assert isolated_app.get("/api/sessions?page=-1").status_code == 422
    assert isolated_app.get("/api/sessions?page=0").status_code == 200


def test_stream_message_emits_and_persists_knowledge_base_and_web_sources(
    isolated_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _FakeSourceStreamAgent:
        async def astream_events(self, payload: dict, **kwargs):
            yield {
                "event": "on_tool_start",
                "name": "search_knowledge_base",
                "metadata": {},
                "data": {"input": {"query": "NGX banking earnings"}},
            }
            yield {
                "event": "on_tool_end",
                "name": "search_knowledge_base",
                "metadata": {},
                "data": {"output": SimpleNamespace(content="Article from Nairametrics KB")},
            }
            yield {
                "event": "on_tool_start",
                "name": "search_the_internet",
                "metadata": {},
                "data": {"input": {"query": "CBN MPR decision"}},
            }
            yield {
                "event": "on_tool_end",
                "name": "search_the_internet",
                "metadata": {},
                "data": {
                    "output": SimpleNamespace(
                        content=(
                            "[1] NGX All-Share rises 1.2%\n"
                            "URL: https://www.businessday.ng/markets/article/ngx-rises/\n"
                            "---\n"
                            "[2] CBN holds rate\n"
                            "URL: https://reuters.com/world/africa/cbn-rate\n"
                        )
                    )
                },
            }
            yield {
                "event": "on_chat_model_stream",
                "metadata": {"langgraph_node": "model"},
                "data": {"chunk": SimpleNamespace(content="Summary complete.")},
            }

    monkeypatch.setattr(sys.modules["research_agent.agent"], "agent", _FakeSourceStreamAgent())

    session_id = isolated_app.post("/api/sessions").json()["id"]
    res = isolated_app.post(
        f"/api/sessions/{session_id}/messages/stream",
        json={"content": "What is new on the NGX?"},
    )
    assert res.status_code == 200
    events = _parse_sse(res.text)

    tool_starts = [data for name, data in events if name == "tool_start"]
    assert "Nairametrics" not in tool_starts[0]["label"]
    assert tool_starts[0]["label"] in api_mod._KB_PROVERBS
    assert tool_starts[1]["label"] == 'The CBN has spoken — checking "CBN MPR decision"'
    assert (
        api_mod._describe_tool_start("search_the_internet", {"query": "USD/NGN rate today"})
        == 'The naira has many moods — checking "USD/NGN rate today"'
    )
    hist_label = api_mod._describe_tool_start("search_historic_stock_price", {"stock_name": "GTCO"})
    assert "GTCO history" in hist_label
    assert "Let me" not in hist_label and "I am" not in hist_label
    quote_label = api_mod._describe_tool_start("search_stock_price", {"ticker": "NSENG:UBA"})
    assert "watching NSENG:UBA numbers" in quote_label

    tool_ends = [data for name, data in events if name == "tool_end"]
    assert tool_ends[0]["sources"] == [{"label": "Knowledge base"}]
    assert tool_ends[1]["sources"] == [
        {
            "label": "businessday.ng",
            "url": "https://www.businessday.ng/markets/article/ngx-rises/",
            "title": "NGX All-Share rises 1.2%",
        },
        {
            "label": "reuters.com",
            "url": "https://reuters.com/world/africa/cbn-rate",
            "title": "CBN holds rate",
        },
    ]

    done_data = [data for name, data in events if name == "done"][-1]
    assert [s["label"] for s in done_data["sources"]] == [
        "Knowledge base",
        "businessday.ng",
        "reuters.com",
    ]

    # Verify sources persisted in SQLite and returned by GET /messages
    history = isolated_app.get(f"/api/sessions/{session_id}/messages").json()["messages"]
    assistant_msg = [m for m in history if m["role"] == "assistant"][-1]
    saved_sources = json.loads(assistant_msg["sources"])
    assert [s["label"] for s in saved_sources] == [
        "Knowledge base",
        "businessday.ng",
        "reuters.com",
    ]


def test_stateless_chat_stream_passes_history_skips_db_and_enforces_rate_limit(
    isolated_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    recorded_payloads: list[dict] = []

    class _FakeStatelessAgent:
        async def astream_events(self, payload: dict, **kwargs):
            recorded_payloads.append(payload)
            yield {
                "event": "on_tool_start",
                "name": "search_knowledge_base",
                "metadata": {},
                "data": {"input": {"query": "GTCO dividends"}},
            }
            yield {
                "event": "on_tool_end",
                "name": "search_knowledge_base",
                "metadata": {},
                "data": {"output": SimpleNamespace(content="GTCO declared interim dividend.")},
            }
            yield {
                "event": "on_chat_model_stream",
                "metadata": {"langgraph_node": "model"},
                "data": {"chunk": SimpleNamespace(content="GTCO declared an interim dividend.")},
            }

    monkeypatch.setattr(sys.modules["research_agent.agent"], "agent", _FakeStatelessAgent())
    monkeypatch.setattr(config_mod, "DEMO_MODE", True)
    monkeypatch.setattr(config_mod, "DEMO_RATE_LIMIT_PER_HOUR", 2)
    api_mod._rate_buckets.clear()

    headers = {"X-Anonymous-User-Id": "browser-uuid-stateless-1"}
    r1 = isolated_app.post(
        "/api/chat/stream",
        headers=headers,
        json={
            "content": "What about their dividends?",
            "history": [
                {"role": "user", "content": "Tell me about GTCO"},
                {"role": "assistant", "content": "GTCO is a Tier-1 Nigerian bank."},
            ],
        },
    )
    assert r1.status_code == 200
    events = _parse_sse(r1.text)
    assert events[-1] == (
        "done",
        {
            "content": "GTCO declared an interim dividend.",
            "sources": [{"label": "Knowledge base"}],
        },
    )
    assert recorded_payloads[0]["messages"] == [
        {"role": "user", "content": "Tell me about GTCO"},
        {"role": "assistant", "content": "GTCO is a Tier-1 Nigerian bank."},
        {"role": "user", "content": "What about their dividends?"},
    ]

    # Zero sessions/messages should be written to server DB
    assert isolated_app.get("/api/sessions", headers=headers).json()["sessions"] == []

    # 2nd request succeeds, 3rd hits 429 rate limit
    r2 = isolated_app.post("/api/chat/stream", headers=headers, json={"content": "Second query"})
    assert r2.status_code == 200
    r3 = isolated_app.post("/api/chat/stream", headers=headers, json={"content": "Third query"})
    assert r3.status_code == 429
    api_mod._rate_buckets.clear()

    # Mini App HTML must never be cached by mobile/Telegram WebViews
    html_resp = isolated_app.get("/app/")
    assert html_resp.status_code == 200
    assert "no-store" in html_resp.headers.get("cache-control", "").lower()
