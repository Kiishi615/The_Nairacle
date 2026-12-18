"""Unit and integration tests for Agent Core, Retrieval, Stock Data, Tavily Pool, Reranker & Reformulator."""

from __future__ import annotations

import logging
import os
import sqlite3
import threading
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

# Ensure config.py can be imported in environments without live API keys.
os.environ.setdefault("OPENAI_API_KEY", "test-openai-key")
os.environ.setdefault("PINECONE_API_KEY", "test-pinecone-key")
os.environ.setdefault("PINECONE_INDEX_NAME", "test-index")
os.environ.setdefault("TELEGRAM_API_KEY", "test-telegram-token")
os.environ.setdefault("TAVILY_API_KEY", "test-tavily-key-1")
os.environ.setdefault("GOOGLE_API_KEY", "test-google-key")
os.environ.setdefault("ANTHROPIC_API_KEY", "test-anthropic-key")

from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage

from research_agent import agent as agent_mod
from research_agent import reformulator as reformulator_mod
from research_agent import reranker as reranker_mod
from research_agent import retrieval as retrieval_mod
from research_agent import stock_data as stock_data_mod
from research_agent import tavily_pool as tavily_mod


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_match(
    title: str,
    raw_date: str = "",
    url: str = "",
    score: float = 0.8,
    summary: str = "Summary text",
) -> SimpleNamespace:
    return SimpleNamespace(
        score=score,
        metadata={
            "title": title,
            "date": raw_date,
            "url": url,
            "summary": summary,
        },
    )


def _create_sqlite_stock_db(path: Path, rows: list[tuple[str, float | None, int | None]]) -> None:
    conn = sqlite3.connect(str(path))
    try:
        conn.execute("CREATE TABLE prices (date TEXT, price REAL, volume INTEGER)")
        conn.executemany("INSERT INTO prices (date, price, volume) VALUES (?, ?, ?)", rows)
        conn.commit()
    finally:
        conn.close()


class _FakeToolCapableChatModel(GenericFakeChatModel):
    """GenericFakeChatModel subclass that accepts bind_tools() and records prompts."""

    recorded_system_prompts: list[str] = []

    def bind_tools(self, tools, *, tool_choice=None, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        for msg in messages:
            if getattr(msg, "type", None) == "system":
                self.recorded_system_prompts.append(str(msg.content))
        return super()._generate(messages, stop=stop, run_manager=run_manager, **kwargs)


# ---------------------------------------------------------------------------
# 1. Agent Safety: No send_telegram_message, No InMemorySaver, Accurate Opus Desc
# ---------------------------------------------------------------------------

def test_agent_excludes_telegram_tool_and_inmemory_checkpointer(monkeypatch: pytest.MonkeyPatch) -> None:
    tool_names = [t.name for t in agent_mod.AGENT_TOOLS]
    assert "send_telegram_message" not in tool_names
    assert not hasattr(agent_mod, "send_telegram_message")
    assert set(tool_names) == {
        "search_knowledge_base",
        "search_the_internet",
        "deep_market_research",
        "lookup_nigerian_ticker",
        "search_stock_price",
        "search_historic_stock_price",
        "compute_ema",
        "escalate_to_opus",
    }

    fake_model = _FakeToolCapableChatModel(messages=iter([AIMessage(content="ok")]))
    monkeypatch.setattr(agent_mod, "_agent_instance", None)
    monkeypatch.setattr(agent_mod, "_get_chat_model", lambda: fake_model)

    compiled = agent_mod.get_agent()
    try:
        assert compiled.checkpointer is None
    finally:
        monkeypatch.setattr(agent_mod, "_agent_instance", None)


def test_demo_mode_locks_out_expensive_tools_and_prompt_sections(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(agent_mod._config, "DEMO_MODE", True)
    demo_names = {t.name for t in agent_mod._active_tools()}
    assert "escalate_to_opus" not in demo_names
    assert "deep_market_research" not in demo_names
    assert "search_knowledge_base" in demo_names
    assert "search_the_internet" in demo_names
    demo_prompt = agent_mod._build_system_prompt()
    assert "escalate_to_opus" not in demo_prompt
    assert "deep_market_research" not in demo_prompt

    monkeypatch.setattr(agent_mod._config, "DEMO_MODE", False)
    full_names = {t.name for t in agent_mod._active_tools()}
    assert "escalate_to_opus" in full_names
    assert "deep_market_research" in full_names
    full_prompt = agent_mod._build_system_prompt()
    assert "escalate_to_opus" in full_prompt


def test_agent_enforces_per_turn_tool_call_limit_and_stop_early_prompt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prompt = agent_mod._build_system_prompt()
    assert "STOP EARLY" in prompt
    assert str(agent_mod.MAX_TOOL_CALLS_PER_TURN) in prompt

    call_count = 0
    orig_lookup = agent_mod.stock_data._get_nigerian_stocks if hasattr(agent_mod, "stock_data") else None
    from research_agent import stock_data as stock_data_mod

    def counted_stocks():
        nonlocal call_count
        call_count += 1
        return [{"name": "UBA", "ticker": "NSENG:UBA", "description": "United Bank for Africa PLC"}]

    monkeypatch.setattr(stock_data_mod, "_get_nigerian_stocks", counted_stocks)

    # Model attempts 7 sequential tool calls (exceeding MAX_TOOL_CALLS_PER_TURN=6),
    # then writes a final answer once the 7th call is blocked.
    scripted_responses = [
        AIMessage(
            content="",
            tool_calls=[
                {
                    "name": "lookup_nigerian_ticker",
                    "args": {"search_term": "UBA"},
                    "id": f"call_{i}",
                    "type": "tool_call",
                }
            ],
        )
        for i in range(agent_mod.MAX_TOOL_CALLS_PER_TURN + 1)
    ]
    scripted_responses.append(AIMessage(content="Final answer after hitting tool budget."))

    fake_model = _FakeToolCapableChatModel(messages=iter(scripted_responses))
    monkeypatch.setattr(agent_mod, "_agent_instance", None)
    monkeypatch.setattr(agent_mod, "_get_chat_model", lambda: fake_model)

    try:
        result = agent_mod.get_agent().invoke(
            {"messages": [{"role": "user", "content": "Tell me about UBA"}]}
        )
        assert call_count == agent_mod.MAX_TOOL_CALLS_PER_TURN
        assert result["messages"][-1].content == "Final answer after hitting tool budget."
    finally:
        monkeypatch.setattr(agent_mod, "_agent_instance", None)


def test_demo_mode_locks_out_expensive_tools_and_prompt_sections(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(agent_mod._config, "DEMO_MODE", True)
    demo_names = {t.name for t in agent_mod._active_tools()}
    assert "escalate_to_opus" not in demo_names
    assert "deep_market_research" not in demo_names
    assert "search_knowledge_base" in demo_names
    assert "search_the_internet" in demo_names
    demo_prompt = agent_mod._build_system_prompt()
    assert "escalate_to_opus" not in demo_prompt
    assert "deep_market_research" not in demo_prompt

    monkeypatch.setattr(agent_mod._config, "DEMO_MODE", False)
    full_names = {t.name for t in agent_mod._active_tools()}
    assert "escalate_to_opus" in full_names
    assert "deep_market_research" in full_names
    full_prompt = agent_mod._build_system_prompt()
    assert "escalate_to_opus" in full_prompt


def test_escalate_to_opus_description_matches_configured_model() -> None:
    desc = agent_mod.escalate_to_opus.description
    assert agent_mod.OPUS_MODEL in desc
    if "anthropic" not in agent_mod.OPUS_MODEL.lower():
        assert "Claude Opus 4.7" not in desc


# ---------------------------------------------------------------------------
# 2. extract_message_text & _call_opus
# ---------------------------------------------------------------------------

def test_extract_message_text_handles_none_str_and_blocks() -> None:
    assert agent_mod.extract_message_text(None) == ""
    assert agent_mod.extract_message_text("plain text") == "plain text"

    blocks = [
        {"type": "thinking", "thinking": "hidden chain of thought"},
        {"type": "text", "text": "Hello "},
        "world",
        {"type": "tool_use", "id": "1", "name": "foo"},
        {"type": "text", "text": "!"},
    ]
    assert agent_mod.extract_message_text(blocks) == "Hello world!"


def test_call_opus_uses_extract_message_text(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_opus = MagicMock()
    fake_opus.invoke.return_value = SimpleNamespace(
        content=[
            {"type": "thinking", "thinking": "internal"},
            {"type": "text", "text": "Structured verdict."},
        ]
    )
    monkeypatch.setattr(agent_mod, "_get_opus_model", lambda: fake_opus)

    assert agent_mod._call_opus("analyze Zenith") == "Structured verdict."


# ---------------------------------------------------------------------------
# 3. _parse_date, _apply_recency_boost, & search_knowledge_base
# ---------------------------------------------------------------------------

def test_parse_date_returns_date_or_none() -> None:
    assert retrieval_mod._parse_date("2026-04-15") == date(2026, 4, 15)
    assert retrieval_mod._parse_date("Published on July 30, 2026") == date(2026, 7, 30)
    assert retrieval_mod._parse_date("Sept. 5, 2025") == date(2025, 9, 5)
    assert retrieval_mod._parse_date("", "https://nairametrics.com/2025/03/12/gtco/") == date(2025, 3, 12)
    assert retrieval_mod._parse_date("") is None
    assert retrieval_mod._parse_date("not a date", "https://example.com/no-date") is None
    assert retrieval_mod._parse_date(None) is None


def test_apply_recency_boost_neutral_for_undated_articles() -> None:
    today = date(2026, 6, 1)
    fresh = _make_match("Fresh", raw_date="2026-06-01", score=0.8)
    undated = _make_match("Undated", raw_date="", score=0.8)
    old = _make_match("Old", raw_date="2020-01-01", score=0.8)

    boosted = retrieval_mod._apply_recency_boost(
        [(old, 0.8), (undated, 0.8), (fresh, 0.8)],
        half_life_days=180,
        boost_weight=0.2,
        today=today,
    )
    titles = [m.metadata["title"] for m, _ in boosted]
    scores = {m.metadata["title"]: s for m, s in boosted}

    assert titles == ["Fresh", "Undated", "Old"]
    # Undated uses neutral recency_weight = 0.5: 0.8 * (0.8 + 0.2 * 0.5) = 0.72
    assert scores["Undated"] == pytest.approx(0.72, rel=1e-6)
    assert scores["Fresh"] > scores["Undated"] > scores["Old"]


def test_search_knowledge_base_respects_use_reranker_false_and_invalid_strategy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    matches = [
        _make_match("Article A", raw_date="2026-05-01", score=0.9),
        _make_match("Article B", raw_date="2026-04-01", score=0.7),
    ]
    fake_index = MagicMock()
    fake_index.query.return_value = SimpleNamespace(matches=matches)

    rerank_called = False

    def _fail_if_called(*args, **kwargs):
        nonlocal rerank_called
        rerank_called = True
        raise AssertionError("rerank should not be called when USE_RERANKER is False")

    monkeypatch.setattr(retrieval_mod, "_embed_query", lambda q: [0.1, 0.2])
    monkeypatch.setattr(retrieval_mod, "_get_pinecone_index", lambda: fake_index)
    monkeypatch.setattr(retrieval_mod, "rerank_with_status", _fail_if_called)
    monkeypatch.setattr(retrieval_mod, "RETRIEVAL_STRATEGY", "hybrid")
    monkeypatch.setattr(retrieval_mod, "USE_RERANKER", False)

    out = retrieval_mod.search_knowledge_base.invoke({"query": "CBN rate"})
    assert not rerank_called
    assert "Article A" in out
    assert "Cosine score:" in out

    monkeypatch.setattr(retrieval_mod, "RETRIEVAL_STRATEGY", "bogus_strategy")
    with pytest.raises(ValueError, match="Invalid RETRIEVAL_STRATEGY"):
        retrieval_mod.search_knowledge_base.invoke({"query": "CBN rate"})


def test_search_knowledge_base_labels_reranker_fallback_as_cosine_score(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    match_a = _make_match("Fallback Article", raw_date="2026-05-01", score=0.88)
    fake_index = MagicMock()
    fake_index.query.return_value = SimpleNamespace(matches=[match_a])

    monkeypatch.setattr(retrieval_mod, "_embed_query", lambda q: [0.1, 0.2])
    monkeypatch.setattr(retrieval_mod, "_get_pinecone_index", lambda: fake_index)
    monkeypatch.setattr(
        retrieval_mod,
        "rerank_with_status",
        lambda q, matches, top_k: ([(match_a, 0.88)], True),
    )
    monkeypatch.setattr(retrieval_mod, "RETRIEVAL_STRATEGY", "hybrid")
    monkeypatch.setattr(retrieval_mod, "USE_RERANKER", True)

    out = retrieval_mod.search_knowledge_base.invoke({"query": "CBN rate"})
    assert "Fallback Article" in out
    assert "Cosine score:" in out
    assert "Relevance:" not in out


# ---------------------------------------------------------------------------
# 4. Historic Stock Price: Chronological Ordering, NULL & 0.0, & EMA
# ---------------------------------------------------------------------------

def test_search_historic_stock_price_latest_n_chronological_and_direction(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    rising_db = tmp_path / "Zenith Bank.db"
    _create_sqlite_stock_db(
        rising_db,
        [
            ("2026-05-01", 30.0, 1000),
            ("2026-05-02", 35.0, 1200),
            ("2026-05-03", 45.0, 1500),
        ],
    )
    falling_db = tmp_path / "GTCO.db"
    _create_sqlite_stock_db(
        falling_db,
        [
            ("2026-05-01", 50.0, 1000),
            ("2026-05-02", 40.0, 1100),
        ],
    )

    monkeypatch.setattr(stock_data_mod, "STOCK_DB_URL", "")
    monkeypatch.setattr(
        stock_data_mod,
        "_get_stock_catalog",
        lambda: (["Zenith Bank", "GTCO"], {"Zenith Bank": rising_db, "GTCO": falling_db}),
    )

    rising_out = stock_data_mod.search_historic_stock_price.invoke(
        {"stock_name": "zenith", "latest_n": 3}
    )
    assert rising_out.index("2026-05-01") < rising_out.index("2026-05-02") < rising_out.index("2026-05-03")
    assert "Start: 30.0000" in rising_out
    assert "End: 45.0000" in rising_out
    assert "Change: ▲ 15.0000 (+50.00%)" in rising_out

    falling_out = stock_data_mod.search_historic_stock_price.invoke(
        {"stock_name": "GTCO", "latest_n": 2}
    )
    assert falling_out.index("2026-05-01") < falling_out.index("2026-05-02")
    assert "Start: 50.0000" in falling_out
    assert "End: 40.0000" in falling_out
    assert "Change: ▼ 10.0000 (-20.00%)" in falling_out


def test_search_historic_stock_price_null_and_zero_values(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "ZeroCorp.db"
    _create_sqlite_stock_db(
        db_path,
        [
            ("2026-05-01", 0.0, None),
            ("2026-05-02", None, 500),
            ("2026-05-03", 10.0, 800),
        ],
    )

    monkeypatch.setattr(stock_data_mod, "STOCK_DB_URL", "")
    monkeypatch.setattr(
        stock_data_mod,
        "_get_stock_catalog",
        lambda: (["ZeroCorp"], {"ZeroCorp": db_path}),
    )

    out = stock_data_mod.search_historic_stock_price.invoke(
        {"stock_name": "ZeroCorp", "latest_n": 3}
    )
    assert "N/A" in out
    assert "Low: 0.0000" in out
    assert "Start: 0.0000" in out
    assert "End: 10.0000" in out
    assert "Change: ▲ 10.0000 (+0.00%)" in out


def test_compute_ema_happy_path_and_insufficient_data(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    full_db = tmp_path / "Dangote Cement.db"
    rows = [(f"2026-01-{i:02d}", 100.0 + i, 1000) for i in range(1, 31)] + [
        (f"2026-02-{i:02d}", 130.0 + i * 2, 1200) for i in range(1, 29)
    ]
    _create_sqlite_stock_db(full_db, rows)

    short_db = tmp_path / "ShortStock.db"
    _create_sqlite_stock_db(
        short_db,
        [(f"2026-05-{i:02d}", 10.0 + i, 100) for i in range(1, 10)],
    )

    monkeypatch.setattr(stock_data_mod, "STOCK_DB_URL", "")
    monkeypatch.setattr(
        stock_data_mod,
        "_get_stock_catalog",
        lambda: (
            ["Dangote Cement", "ShortStock"],
            {"Dangote Cement": full_db, "ShortStock": short_db},
        ),
    )

    ema_out = stock_data_mod.compute_ema.invoke({"stock_name": "dangote"})
    assert "EMA Analysis for Dangote Cement" in ema_out
    assert "20-day EMA:" in ema_out
    assert "50-day EMA:" in ema_out
    assert "ABOVE ▲ (bullish)" in ema_out
    assert "20-EMA is ABOVE 50-EMA" in ema_out

    short_out = stock_data_mod.compute_ema.invoke({"stock_name": "ShortStock"})
    assert "need at least 20 to compute EMAs" in short_out


# ---------------------------------------------------------------------------
# 5. TavilyKeyPool: Thread Safety, No Double-Rotation, Cooldown Recovery
# ---------------------------------------------------------------------------

def test_tavily_key_pool_concurrent_rotation_does_not_burn_healthy_key() -> None:
    now = [1000.0]
    pool = tavily_mod.TavilyKeyPool(
        ["key-1", "key-2", "key-3"],
        cooldown_seconds=60.0,
        clock=lambda: now[0],
    )

    # Simulate 8 threads all grabbing key #0 before a 429 happens.
    acquired_indices: list[int] = []
    barrier = threading.Barrier(8)

    def _worker():
        idx, _client = pool.get_client()
        acquired_indices.append(idx)
        barrier.wait()
        pool.rotate(idx, RuntimeError("429 Too Many Requests"))

    threads = [threading.Thread(target=_worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert all(i == 0 for i in acquired_indices)
    # Only key #0 should be on cooldown; key #1 should now be active and healthy!
    assert pool.active_key_number == 2
    assert pool.keys_remaining == 2


def test_tavily_key_pool_cooldown_expiry_recovery() -> None:
    now = [100.0]
    pool = tavily_mod.TavilyKeyPool(
        ["key-1", "key-2"],
        cooldown_seconds=30.0,
        clock=lambda: now[0],
    )

    idx0, _ = pool.get_client()
    assert idx0 == 0
    assert pool.rotate(idx0, RuntimeError("429 rate limit")) is True
    assert pool.keys_remaining == 1

    idx1, _ = pool.get_client()
    assert idx1 == 1
    assert pool.rotate(idx1, RuntimeError("429 rate limit")) is False
    assert pool.keys_remaining == 0

    with pytest.raises(RuntimeError, match="cooldown"):
        pool.get_client()

    # Advance clock past cooldown_seconds -> both keys recover!
    now[0] += 31.0
    assert pool.keys_remaining == 2
    recovered_idx, _ = pool.get_client()
    assert recovered_idx in (0, 1)


# ---------------------------------------------------------------------------
# 6. search_the_internet Structured Formatting
# ---------------------------------------------------------------------------

def test_search_the_internet_formats_results_with_title_url_and_separators(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_client = MagicMock()
    fake_client.search.return_value = {
        "results": [
            {
                "title": "CBN Holds MPR at 27.5%",
                "url": "https://nairametrics.com/cbn-mpr",
                "published_date": "2026-05-20",
                "content": "The Monetary Policy Committee held rates steady.",
            },
            {
                "title": "NGX ASI Rallies 1.8%",
                "url": "https://nairametrics.com/ngx-rally",
                "content": "Banking stocks led gains on heavy volume.",
            },
        ]
    }
    fake_pool = MagicMock()
    fake_pool.keys_remaining = 1
    fake_pool.get_client.return_value = (0, fake_client)

    monkeypatch.setattr(tavily_mod, "tavily_pool", fake_pool)

    out = tavily_mod.search_the_internet.invoke({"query": "CBN rate"})
    assert "[1] CBN Holds MPR at 27.5%" in out
    assert "URL: https://nairametrics.com/cbn-mpr" in out
    assert "Published: 2026-05-20" in out
    assert "The Monetary Policy Committee held rates steady." in out
    assert "\n\n---\n\n" in out
    assert "[2] NGX ASI Rallies 1.8%" in out
    assert "URL: https://nairametrics.com/ngx-rally" in out
    assert "Banking stocks led gains on heavy volume." in out


# ---------------------------------------------------------------------------
# 7. Dynamic UTC Date in System Prompt
# ---------------------------------------------------------------------------

def test_dynamic_system_prompt_updates_utc_date_without_reimport(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    current_dt = [datetime(2026, 5, 19, 23, 55, tzinfo=timezone.utc)]

    class _FakeDateTime:
        @classmethod
        def now(cls, tz=None):
            return current_dt[0]

    monkeypatch.setattr(agent_mod, "datetime", _FakeDateTime)

    fake_model = _FakeToolCapableChatModel(
        messages=iter([AIMessage(content="day 1"), AIMessage(content="day 2")])
    )
    fake_model.recorded_system_prompts = []

    monkeypatch.setattr(agent_mod, "_agent_instance", None)
    monkeypatch.setattr(agent_mod, "_get_chat_model", lambda: fake_model)

    try:
        compiled = agent_mod.get_agent()
        compiled.invoke({"messages": [{"role": "user", "content": "hi"}]})

        # Advance past UTC midnight without re-importing or rebuilding the agent
        current_dt[0] = datetime(2026, 5, 20, 0, 5, tzinfo=timezone.utc)
        compiled.invoke({"messages": [{"role": "user", "content": "hi again"}]})

        assert len(fake_model.recorded_system_prompts) == 2
        assert "2026-05-19" in fake_model.recorded_system_prompts[0]
        assert "2026-05-20" in fake_model.recorded_system_prompts[1]
        assert "2026-05-19" not in fake_model.recorded_system_prompts[1]
    finally:
        monkeypatch.setattr(agent_mod, "_agent_instance", None)


def test_demo_mode_locks_out_expensive_tools_and_prompt_sections(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(agent_mod._config, "DEMO_MODE", True)
    demo_names = {t.name for t in agent_mod._active_tools()}
    assert "escalate_to_opus" not in demo_names
    assert "deep_market_research" not in demo_names
    assert "search_knowledge_base" in demo_names
    assert "search_the_internet" in demo_names
    demo_prompt = agent_mod._build_system_prompt()
    assert "escalate_to_opus" not in demo_prompt
    assert "deep_market_research" not in demo_prompt

    monkeypatch.setattr(agent_mod._config, "DEMO_MODE", False)
    full_names = {t.name for t in agent_mod._active_tools()}
    assert "escalate_to_opus" in full_names
    assert "deep_market_research" in full_names
    full_prompt = agent_mod._build_system_prompt()
    assert "escalate_to_opus" in full_prompt


# ---------------------------------------------------------------------------
# 8. Reranker Fallback & Reformulator Empty-Context Bypass
# ---------------------------------------------------------------------------

def test_rerank_fallback_logs_explicit_cosine_fallback(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    fake_pc = MagicMock()
    fake_pc.inference.rerank.side_effect = RuntimeError("Pinecone 503")
    monkeypatch.setattr(reranker_mod, "_get_pinecone_client", lambda: fake_pc)

    matches = [
        _make_match("A", score=0.91),
        _make_match("B", score=0.77),
    ]

    with caplog.at_level(logging.ERROR, logger="research_agent.reranker"):
        scored, used_fallback = reranker_mod.rerank_with_status("test", matches, top_k=2)

    assert used_fallback is True
    assert [(m.metadata["title"], s) for m, s in scored] == [("A", 0.91), ("B", 0.77)]
    assert any("cosine" in rec.message.lower() for rec in caplog.records)


def test_compute_ema_handles_52_rows_without_index_error(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "Edge52.db"
    rows = [(f"2026-01-{i:02d}", 100.0 + i * 0.5, 1000) for i in range(1, 53)]
    _create_sqlite_stock_db(db_path, rows)

    monkeypatch.setattr(stock_data_mod, "STOCK_DB_URL", "")
    monkeypatch.setattr(
        stock_data_mod,
        "_get_stock_catalog",
        lambda: (["Edge52"], {"Edge52": db_path}),
    )

    out = stock_data_mod.compute_ema.invoke({"stock_name": "Edge52"})
    assert "EMA Analysis for Edge52" in out
    assert "EMA computation failed" not in out


def test_reformulate_empty_context_bypasses_llm(monkeypatch: pytest.MonkeyPatch) -> None:
    def _should_not_init():
        raise AssertionError("LLM chain must not be initialized for empty context")

    monkeypatch.setattr(reformulator_mod, "_get_reformulation_chain", _should_not_init)

    assert reformulator_mod.reformulate("What is GTCO's price?", [], "") == "What is GTCO's price?"

def test_demo_mode_locks_out_expensive_tools_and_prompt_sections(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(agent_mod._config, "DEMO_MODE", True)
    demo_names = {t.name for t in agent_mod._active_tools()}
    assert "escalate_to_opus" not in demo_names
    assert "deep_market_research" not in demo_names
    assert "search_knowledge_base" in demo_names
    assert "search_the_internet" in demo_names
    demo_prompt = agent_mod._build_system_prompt()
    assert "escalate_to_opus" not in demo_prompt
    assert "deep_market_research" not in demo_prompt

    monkeypatch.setattr(agent_mod._config, "DEMO_MODE", False)
    full_names = {t.name for t in agent_mod._active_tools()}
    assert "escalate_to_opus" in full_names
    assert "deep_market_research" in full_names
    full_prompt = agent_mod._build_system_prompt()
    assert "escalate_to_opus" in full_prompt
