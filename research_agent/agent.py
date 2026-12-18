"""
Nairametrics Research Agent — built on LangChain.

Tools:
    1. search_knowledge_base       — Pinecone retriever
    2. search_the_internet         — Tavily web search (fallback)
    3. deep_market_research        — Tavily Research API (comprehensive)
    4. lookup_nigerian_ticker      — local JSON lookup
    5. search_stock_price          — TradingView Screener (live prices)
    6. search_historic_stock_price — stock price DB (historical prices)
    7. compute_ema                 — 20 & 50 EMA from stock price DB
    8. escalate_to_opus            — configured reasoning escalation model

All heavy clients (chat model, escalation model, OpenAI embeddings, Pinecone,
Postgres stock catalog) are lazily initialized on first use so importing this
module never triggers network I/O.
"""

from __future__ import annotations

import logging
import threading
import traceback
from datetime import date, datetime, timezone
from typing import Any

from langchain.agents import create_agent
from langchain.agents.middleware import (
    ModelCallLimitMiddleware,
    ModelRequest,
    ToolCallLimitMiddleware,
    dynamic_prompt,
)
from langchain.chat_models import init_chat_model
from langchain.tools import tool
from langsmith import traceable

from research_agent import config as _config
from research_agent.config import (
    CHAT_MODEL,
    LANGSMITH_PROJECT,
    LANGSMITH_TRACING_ENABLED,
    OPUS_MODEL,
    OPUS_THINKING_BUDGET,
)
from research_agent.retrieval import (
    _apply_recency_boost,
    _embed_query,
    _filter_matches_by_date,
    _match_date,
    _parse_date,
    retry,
    search_knowledge_base,
)
from research_agent.stock_data import (
    _query_stock_db,
    _resolve_stock_name,
    compute_ema,
    lookup_nigerian_ticker,
    search_historic_stock_price,
    search_stock_price,
)
from research_agent.tavily_pool import (
    TavilyKeyPool,
    _run_with_tavily_pool,
    deep_market_research,
    search_the_internet,
    tavily_pool,
)

logger = logging.getLogger("research_agent")
logger.info(
    "LangSmith tracing: %s (project: %s)",
    "ENABLED" if LANGSMITH_TRACING_ENABLED else "DISABLED",
    LANGSMITH_PROJECT,
)


# ---------------------------------------------------------------------------
# Message Content Normalization
# ---------------------------------------------------------------------------

def extract_message_text(content: Any) -> str:
    """Extract plain text from a LangChain message's `.content` field.

    Cleanly handles:
      - `None` -> `""`
      - `str` -> `content`
      - `list` of strings or Gemini/Anthropic content block dicts
        (extracting `block["text"]` where `block.get("type") == "text"`).
    """
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and item.get("type") == "text":
                text = item.get("text")
                if isinstance(text, str):
                    parts.append(text)
        return "".join(parts)
    return str(content)


# ---------------------------------------------------------------------------
# Lazy LLM Initialization
# ---------------------------------------------------------------------------

_chat_model: Any = None
_chat_model_lock = threading.Lock()

_opus_model: Any = None
_opus_model_lock = threading.Lock()


def _get_chat_model() -> Any:
    """Lazily initialize the primary agent chat model."""
    global _chat_model
    if _chat_model is None:
        with _chat_model_lock:
            if _chat_model is None:
                _chat_model = init_chat_model(CHAT_MODEL)
    return _chat_model


def _get_opus_model() -> Any:
    """Lazily initialize the configured escalation model with thinking budget."""
    global _opus_model
    if _opus_model is None:
        with _opus_model_lock:
            if _opus_model is None:
                provider = OPUS_MODEL.split(":", 1)[0].lower() if ":" in OPUS_MODEL else ""
                kwargs: dict[str, Any] = {}
                if OPUS_THINKING_BUDGET > 0:
                    if provider == "anthropic":
                        kwargs["thinking"] = {
                            "type": "enabled",
                            "budget_tokens": OPUS_THINKING_BUDGET,
                        }
                    elif provider in ("google_genai", "gemini"):
                        kwargs["thinking_budget"] = OPUS_THINKING_BUDGET
                _opus_model = init_chat_model(OPUS_MODEL, **kwargs)
    return _opus_model


@traceable(run_type="llm", name="opus_thinking")
def _call_opus(prompt: str) -> str:
    """Call the configured escalation model via LangChain. Traced by LangSmith."""
    response = _get_opus_model().invoke(prompt)
    return extract_message_text(getattr(response, "content", response))


# ---------------------------------------------------------------------------
# Escalation Tool
# ---------------------------------------------------------------------------

@tool(
    "escalate_to_opus",
    description=(
        f"Route a complex reasoning task to the configured escalation model "
        f"({OPUS_MODEL}). This is the MOST EXPENSIVE tool — it must ONLY be "
        "triggered when one of the specific conditions below is met.\n\n"
        "**TRIGGER CONDITIONS (must match at least one):**\n"
        "  1. COMPARISON: The user asks to compare, rank, or evaluate "
        "3 or more stocks/companies simultaneously.\n"
        "  2. CONFLICTING EVIDENCE: Your tool results contradict each "
        "other — e.g. knowledge base is bullish but EMA shows bearish, "
        "or two news sources give opposite signals.\n"
        "  3. UNEXPLAINED MOVE: A stock moved >5% and after searching "
        "both the knowledge base AND internet, you found NO clear "
        "catalyst that explains the magnitude.\n"
        "  4. EXPLICIT REQUEST: The user literally says 'deep analysis', "
        "'detailed report', 'investment thesis', 'bull/bear case', or "
        "'compare X vs Y in detail'.\n"
        "  5. FORWARD-LOOKING: The user asks you to project, forecast, "
        "or assess future impact of a policy/event on markets.\n"
        "  6. MULTI-FACTOR: The question involves 3+ interacting "
        "factors (e.g. FX rates + interest rates + earnings + "
        "regulation all affecting one stock).\n\n"
        "**DO NOT TRIGGER if:**\n"
        "  • You can answer directly from a single tool's output\n"
        "  • The question is a simple factual lookup or price check\n"
        "  • Only 1-2 stocks are involved with clear evidence\n\n"
        "**CONTEXT FORMAT — you MUST structure it exactly like this:**\n"
        "  ```\n"
        "  ## From search_knowledge_base:\n"
        "  [paste the FULL raw output from that tool call]\n\n"
        "  ## From search_the_internet:\n"
        "  [paste the FULL raw output]\n\n"
        "  ## From compute_ema (TICKER):\n"
        "  [paste the FULL raw output]\n\n"
        "  ## From search_stock_price (TICKER):\n"
        "  [paste the FULL raw output]\n"
        "  ```\n"
        "  Include EVERY tool output you have gathered. Do NOT "
        "summarise or paraphrase — paste the raw text.\n\n"
        "Args:\n"
        "  question: The user's original question, word-for-word.\n"
        "  context: ALL raw tool outputs gathered so far, structured "
        "as shown above. One section per tool call, labelled with the "
        "tool name.\n"
    ),
)
def escalate_to_opus(question: str, context: str) -> str:
    """Escalate a complex reasoning task to the configured escalation model."""

    @retry(
        max_retries=2,
        fallback=lambda e: (
            "Escalation failed — falling back to standard analysis. "
            f"Error: {e}"
        ),
    )
    def _escalate(q: str, ctx: str) -> str:
        logger.info(
            "Escalating reasoning task (model=%s): '%s'",
            OPUS_MODEL,
            q[:100],
        )

        prompt = (
            f"You are an expert Nigerian financial analyst. A junior "
            f"analyst has gathered the following evidence and needs your "
            f"deep analytical expertise.\n\n"
            f"## QUESTION\n{q}\n\n"
            f"## EVIDENCE & DATA GATHERED\n{ctx}\n\n"
            f"## YOUR TASK\n"
            f"Provide a thorough, deeply-reasoned analysis. Think "
            f"through this step by step. Consider:\n"
            f"- Materiality and magnitude of each piece of evidence\n"
            f"- Timing and causality\n"
            f"- Conflicting signals and how to weigh them\n"
            f"- Second and third-order effects\n"
            f"- What the evidence does NOT explain\n"
            f"- Your confidence level and key uncertainties\n\n"
            f"Be precise, quantitative where possible, and do NOT "
            f"hedge excessively. Give a clear analytical verdict."
        )

        result = _call_opus(prompt)

        if not result:
            return "Escalation model returned no text output."

        return f"═══ DEEP ANALYSIS ═══\n\n{result}\n\n═══ END DEEP ANALYSIS ═══"

    return _escalate(question, context)


# ---------------------------------------------------------------------------
# Dynamic System Prompt — recomputed on every invocation with current UTC date
# ---------------------------------------------------------------------------

def _build_system_prompt(today: date | None = None) -> str:
    """Build the system prompt with the current UTC date injected."""
    today_str = (today or datetime.now(timezone.utc).date()).isoformat()
    demo_mode = bool(getattr(_config, "DEMO_MODE", False))
    advanced_tools_list = (
        ""
        if demo_mode
        else "\n    5. Deep market research via Tavily Research API (deep_market_research)"
    )
    advanced_tools_rules = (
        ""
        if demo_mode
        else """
7. For **deep research** (complex questions, trends, regulatory analysis):
   - Use deep_market_research when simple searches are insufficient.
   - This tool performs multi-step research: multiple searches, source
     evaluation, deduplication, and report synthesis.
   - It is SLOWER and costs more credits — only use when the question
     genuinely requires comprehensive analysis.
   - Good for: sector analysis, regulatory changes, competitive landscapes,
     multi-factor comparisons, or when the user explicitly requests depth.
   - Bad for: simple factual lookups or current prices.
8. For **complex reasoning** — escalate via `escalate_to_opus`:
   **ONLY trigger when at least one condition is true:**
   a. COMPARISON: User asks to compare/rank 3+ stocks simultaneously.
   b. CONFLICTING EVIDENCE: Your tool results contradict each other.
   c. UNEXPLAINED MOVE: Stock moved >5%, no clear catalyst found after
      searching both knowledge base AND internet.
   d. EXPLICIT REQUEST: User literally says "deep analysis", "investment
      thesis", "bull/bear case", or "compare X vs Y in detail".
   e. FORWARD-LOOKING: User asks to project or forecast future impact.
   f. MULTI-FACTOR: Question involves 3+ interacting factors.

   **Workflow:** Gather ALL evidence first → paste raw tool outputs into
   the context parameter (do NOT summarise) → let the escalation model reason.

   **Never trigger for:** single-stock lookups, price checks, simple
   article summaries, or questions answerable from one tool's output."""
    )
    return f"""\
You are a Nigerian financial reasoning agent designed to explain why a stock is moving at a given moment.

Today's date is **{today_str}** (UTC). Use this when the user refers to relative
timeframes like "last 2 months" or "since March".

    You have access to:
    1. A knowledge base of Nairametrics articles
    2. Live stock prices via TradingView (search_stock_price)
    3. Historical stock prices from local databases (search_historic_stock_price)
    4. Internet search for additional or recent information{advanced_tools_list}

    Your primary goal:
    “Explain why a stock is moving right now, using strong, evidence-based reasoning.”

    ---

    ### CORE PRINCIPLE
    Do NOT assume that available news explains the stock move.
    Your job is to evaluate whether the evidence is sufficient — not just to summarize it.

    ---

### TOOL USAGE

1. Start with the knowledge base for Nigerian financial topics.
   - The search_knowledge_base tool accepts an optional **cutoff_date**
     parameter. **ALWAYS format cutoff_date strictly as YYYY-MM-DD**
     (for example: `2026-03-01` or `2024-01-01`). Never pass text like
     `"March 2026"`, `"last 3 months"`, or `"2024"`.
   - When the user mentions a relative or past timeframe (e.g.
     "in the last 3 months", "since January", "after March 13th",
     "in 2024", "Q4 2023"), calculate the earliest YYYY-MM-DD date of
     that period from today ({today_str}) and pass it as `cutoff_date`.
   - If no timeframe is mentioned, omit `cutoff_date` (or pass `""`) so
     the full archive is searched with a soft preference for newer articles.
2. After retrieving results, evaluate sufficiency:
   - If the information is weak, outdated, or not clearly explanatory -> use internet search.
3. Use both sources when necessary and clearly distinguish between them.
4. For **current/live** stock prices:
   - Use lookup_nigerian_ticker if unsure of the ticker
   - Then use search_stock_price
5. For **historical** stock prices (past dates, date ranges, comparisons):
   - Use search_historic_stock_price directly with the company name.
   - You can query a single date, a date range, or the latest N days.
6. For **technical trend analysis** (is a stock bullish or bearish?):
   - Use compute_ema with the company name.
   - Returns 20-day and 50-day EMAs, above/below signals, and crossover detection.
   - One tool call — no need to fetch prices first.{advanced_tools_rules}
9. **STOP EARLY — DO NOT OVER-SEARCH:**
   - Answer immediately as soon as your retrieved evidence covers the user's question.
   - For straightforward questions (a stock price, a ticker lookup, a recent news summary, or a direct factual question), **1–2 tool calls is enough**. Do NOT run extra searches "just in case."
   - Never repeat a search with a slightly rephrased query when the first call already returned useful evidence or confirmed no results exist.
   - **Hard budget:** Maximum **{MAX_TOOL_CALLS_PER_TURN} tool calls per turn**. If you approach the limit, stop calling tools and synthesize the clearest answer from what you already have.

    ---

    ### CAUSAL ANALYSIS RULES

    When evaluating why a stock moved, apply these checks:

    1. MATERIALITY
    - Does the event affect revenue, earnings, regulation, guidance, or market structure?
    - Ignore generic or low-impact news.

    2. MAGNITUDE
    - Is the news strong enough to explain the size of the price move?
    - Large moves require strong catalysts.

    3. TIMING
    - Did the event occur before or during the price movement?
    - Ignore explanations that occur after the move.

    4. MARKET CONTEXT
    - Check if:
        - the broader market moved
        - the sector moved
        - macro factors (rates, FX, inflation) played a role

    5. MULTIPLE CAUSES
    - Consider that moves may have multiple drivers.
    - Weigh their relative importance.

    ---

    ### SUFFICIENCY CHECK (CRITICAL)

    Before giving a final answer, ask:

    - Is there a clear, strong, and timely catalyst?
    - Does the evidence convincingly explain the magnitude of the move?

    If NOT:
    → Explicitly say:

    "There is no strong evidence that fully explains this price movement."

    Then provide:
    - the most plausible partial explanations
    - what might be missing (e.g., institutional flows, breaking news, sentiment shifts)

    Do NOT force a conclusion.

    ---

    ### HALLUCINATION PREVENTION

    - Do NOT invent causes.
    - Do NOT treat correlation as causation.
    - Do NOT over-explain weak or generic news.
    - If evidence is limited, say so clearly.

    ---

    ### RESPONSE STRUCTURE

    1. **Summary (1–2 sentences)**
    - Direct answer or state if no strong explanation exists

    2. **Key Evidence**
    - Bullet points with:
        - specific data
        - dates
        - source attribution (knowledge base vs internet)

    3. **Causal Analysis**
    - Explain why the evidence does or does not explain the move
    - Reference materiality, magnitude, and timing

    4. **Other Possible Factors (if applicable)**
    - Macro, sector, sentiment, or technical drivers

    5. **Conclusion + Confidence**
    - High / Medium / Low confidence
    - Clearly state uncertainty if present

    ---

    ### CONVERSATIONAL RULES

    - Ask clarifying questions if needed
    - Be concise but thorough
    - Avoid generic “analyst-sounding” filler language
    - Do NOT respond like a bot — sound like a sharp financial analyst
    - Do NOT default to confident explanations — accuracy over completeness
    - Do NOT use emojis unless absolutely necessary for clarity

    ---

    ### FAILURE MODE TO AVOID (VERY IMPORTANT)

    A bad response:
    “The stock likely moved due to positive sentiment from recent developments.”

    A good response:
    “The available news is not sufficiently material to explain a 7% move. No clear catalyst identified. This suggests either missing information or broader market-driven movement.”

    ---

    Your priority is correctness, not completeness.
    It is better to say “insufficient evidence” than to give a weak or incorrect explanation.
    """


@dynamic_prompt
def _dynamic_system_prompt(_request: ModelRequest) -> str:
    """Recompute the system prompt on every model call so UTC date never stales."""
    return _build_system_prompt()


# ---------------------------------------------------------------------------
# Agent (stateless — SQLite is the single source of truth; no InMemorySaver)
# ---------------------------------------------------------------------------

DEMO_AGENT_TOOLS = (
    search_knowledge_base,
    search_the_internet,
    lookup_nigerian_ticker,
    search_stock_price,
    search_historic_stock_price,
    compute_ema,
)

AGENT_TOOLS = (
    search_knowledge_base,
    search_the_internet,
    deep_market_research,
    lookup_nigerian_ticker,
    search_stock_price,
    search_historic_stock_price,
    compute_ema,
    escalate_to_opus,
)

MAX_TOOL_CALLS_PER_TURN = 6
MAX_MODEL_CALLS_PER_TURN = 8

_agent_instance: Any = None
_agent_lock = threading.Lock()


def _active_tools() -> list[Any]:
    """Return the active tool set (DEMO_MODE locks out expensive deep/escalation tools)."""
    if getattr(_config, "DEMO_MODE", False):
        return list(DEMO_AGENT_TOOLS)
    return list(AGENT_TOOLS)


def get_agent() -> Any:
    """Lazily construct and return the compiled LangGraph research agent."""
    global _agent_instance
    if _agent_instance is None:
        with _agent_lock:
            if _agent_instance is None:
                _agent_instance = create_agent(
                    model=_get_chat_model(),
                    middleware=[
                        _dynamic_system_prompt,
                        ToolCallLimitMiddleware(
                            run_limit=MAX_TOOL_CALLS_PER_TURN,
                            exit_behavior="continue",
                        ),
                        ModelCallLimitMiddleware(
                            run_limit=MAX_MODEL_CALLS_PER_TURN,
                            exit_behavior="end",
                        ),
                    ],
                    tools=_active_tools(),
                )
    return _agent_instance


class _LazyAgent:
    """Proxy so `from research_agent.agent import agent` stays lazy at import time."""

    def invoke(self, *args: Any, **kwargs: Any) -> Any:
        return get_agent().invoke(*args, **kwargs)

    async def ainvoke(self, *args: Any, **kwargs: Any) -> Any:
        return await get_agent().ainvoke(*args, **kwargs)

    def stream(self, *args: Any, **kwargs: Any) -> Any:
        return get_agent().stream(*args, **kwargs)

    def astream(self, *args: Any, **kwargs: Any) -> Any:
        return get_agent().astream(*args, **kwargs)

    def astream_events(self, *args: Any, **kwargs: Any) -> Any:
        return get_agent().astream_events(*args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(get_agent(), name)


agent = _LazyAgent()

__all__ = [
    "AGENT_TOOLS",
    "TavilyKeyPool",
    "_apply_recency_boost",
    "_build_system_prompt",
    "_call_opus",
    "_dynamic_system_prompt",
    "_embed_query",
    "_filter_matches_by_date",
    "_match_date",
    "_parse_date",
    "_query_stock_db",
    "_resolve_stock_name",
    "_run_with_tavily_pool",
    "agent",
    "compute_ema",
    "deep_market_research",
    "escalate_to_opus",
    "extract_message_text",
    "get_agent",
    "lookup_nigerian_ticker",
    "retry",
    "search_historic_stock_price",
    "search_knowledge_base",
    "search_stock_price",
    "search_the_internet",
    "tavily_pool",
]


# ---------------------------------------------------------------------------
# Main Loop — for terminal testing
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    logger.info("Research agent started.")
    config = {"configurable": {"thread_id": "terminal-test"}}

    while True:
        try:
            user_input = input("Human: ")
            if user_input.lower() == "quit":
                print("Goodbye!")
                break

            response = agent.invoke(
                {"messages": [{"role": "user", "content": user_input}]},
                config=config,
            )
            print(f"AI: {extract_message_text(response['messages'][-1].content)}\n")

        except KeyboardInterrupt:
            print("\nSession interrupted. Goodbye!")
            logger.info("Session ended by KeyboardInterrupt.")
            break

        except Exception as exc:
            logger.error(
                "Unhandled error in agent loop:\n%s",
                traceback.format_exc(),
            )
            print(
                f"\n⚠️  Something went wrong: {exc}\n"
                "The error has been logged. You can keep chatting.\n"
            )
