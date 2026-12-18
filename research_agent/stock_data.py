"""
Nigerian Stock Data — ticker lookup, live prices, historic prices, and EMAs.

Lazy-initializes the stock catalog (PostgreSQL with connect_timeout=10 or
local SQLite files) and `nigerian_stocks.json` so importing this module never
performs network I/O or crashes when databases are unavailable.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from pathlib import Path
from typing import Any

import requests
from langchain.tools import tool

from research_agent.config import (
    NIGERIAN_STOCKS_PATH,
    SCRIPT_DIR,
    STOCK_DB_URL,
)
from research_agent.retrieval import retry

logger = logging.getLogger("research_agent")

_PG_CONNECT_TIMEOUT_SECONDS = 10
_TRADINGVIEW_SCAN_URL = "https://scanner.tradingview.com/global/scan"
_TRADINGVIEW_TIMEOUT_SECONDS = 15

# ---------------------------------------------------------------------------
# Lazy Caches
# ---------------------------------------------------------------------------

_nigerian_stocks: list[dict[str, Any]] | None = None
_stocks_json_lock = threading.Lock()

_catalog_loaded = False
_catalog_lock = threading.Lock()
_AVAILABLE_STOCKS: list[str] = []
_AVAILABLE_DBS: dict[str, Path] = {}


def _get_nigerian_stocks() -> list[dict[str, Any]]:
    """Lazily load Nigerian stock ticker metadata from JSON."""
    global _nigerian_stocks
    if _nigerian_stocks is None:
        with _stocks_json_lock:
            if _nigerian_stocks is None:
                try:
                    with open(NIGERIAN_STOCKS_PATH, "r", encoding="utf-8") as f:
                        _nigerian_stocks = json.load(f)
                    logger.info(
                        "Loaded %d Nigerian stocks from %s",
                        len(_nigerian_stocks),
                        NIGERIAN_STOCKS_PATH,
                    )
                except FileNotFoundError:
                    logger.warning(
                        "nigerian_stocks.json not found at %s — ticker lookup disabled",
                        NIGERIAN_STOCKS_PATH,
                    )
                    _nigerian_stocks = []
    return _nigerian_stocks


def _get_stock_catalog() -> tuple[list[str], dict[str, Path]]:
    """Lazily discover available historic stock names and SQLite DB paths."""
    global _catalog_loaded, _AVAILABLE_STOCKS, _AVAILABLE_DBS
    if not _catalog_loaded:
        with _catalog_lock:
            if not _catalog_loaded:
                if STOCK_DB_URL:
                    import psycopg2

                    try:
                        conn = psycopg2.connect(
                            STOCK_DB_URL,
                            connect_timeout=_PG_CONNECT_TIMEOUT_SECONDS,
                        )
                        cur = conn.cursor()
                        try:
                            cur.execute(
                                "SELECT DISTINCT stock_name FROM stock_prices "
                                "ORDER BY stock_name"
                            )
                            _AVAILABLE_STOCKS = [row[0] for row in cur.fetchall()]
                        finally:
                            cur.close()
                            conn.close()
                    except Exception as exc:
                        logger.error(
                            "Failed to connect to PostgreSQL for stock list: %s",
                            exc,
                        )
                        _AVAILABLE_STOCKS = []
                    _AVAILABLE_DBS = {}
                    logger.info(
                        "Stock prices: PostgreSQL mode (%d stocks)",
                        len(_AVAILABLE_STOCKS),
                    )
                else:
                    db_candidates = [
                        SCRIPT_DIR / "db",
                        SCRIPT_DIR.parent / "db",
                    ]
                    db_dir = next((c for c in db_candidates if c.exists()), None)
                    if db_dir is not None:
                        _AVAILABLE_DBS = {
                            f.stem: db_dir / f.name
                            for f in sorted(db_dir.glob("*.db"))
                        }
                    else:
                        logger.warning(
                            "No db/ directory found — historic stock prices unavailable"
                        )
                        _AVAILABLE_DBS = {}
                    _AVAILABLE_STOCKS = list(_AVAILABLE_DBS.keys())
                    logger.info(
                        "Stock prices: local SQLite mode (%d stocks)",
                        len(_AVAILABLE_STOCKS),
                    )
                _catalog_loaded = True
    return _AVAILABLE_STOCKS, _AVAILABLE_DBS


def _resolve_stock_name(
    stock_name: str,
    available_stocks: list[str] | None = None,
) -> tuple[str | None, str | None]:
    """Resolve *stock_name* against available stock names (exact or unique substring).

    Returns:
        `(resolved_name, None)` on success, or `(None, error_message)` if
        ambiguous or not found.
    """
    stocks = available_stocks if available_stocks is not None else _get_stock_catalog()[0]
    if stock_name in stocks:
        return stock_name, None

    term = stock_name.lower()
    matches = [name for name in stocks if term in name.lower()]
    if len(matches) == 1:
        return matches[0], None
    if len(matches) > 1:
        options = ", ".join(matches[:10])
        return None, (
            f"Multiple stocks match '{stock_name}': {options}. "
            "Please use the exact name."
        )
    return None, (
        f"No stock database found for '{stock_name}'. "
        "Please verify the company name."
    )


def _query_stock_db(
    stock_name: str,
    sql_sqlite: str,
    params_sqlite: tuple[Any, ...],
    sql_pg: str,
    params_pg: tuple[Any, ...],
) -> list[tuple[Any, ...]] | None:
    """Run a stock price query against PostgreSQL or local SQLite."""
    if STOCK_DB_URL:
        import psycopg2

        conn = psycopg2.connect(
            STOCK_DB_URL,
            connect_timeout=_PG_CONNECT_TIMEOUT_SECONDS,
        )
        cur = conn.cursor()
        try:
            cur.execute(sql_pg, params_pg)
            return cur.fetchall()
        finally:
            cur.close()
            conn.close()

    _, available_dbs = _get_stock_catalog()
    db_path = available_dbs.get(stock_name)
    if db_path is None:
        return None
    conn = sqlite3.connect(str(db_path))
    cur = conn.cursor()
    try:
        cur.execute(sql_sqlite, params_sqlite)
        return cur.fetchall()
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Stock Tools
# ---------------------------------------------------------------------------

@tool(
    "lookup_nigerian_ticker",
    description=(
        "Search for a Nigerian stock by company name or symbol. "
        "Returns the correct TradingView ticker. "
        "ALWAYS call this BEFORE search_stock_price."
    ),
)
def lookup_nigerian_ticker(search_term: str) -> str:
    """Local JSON lookup — no network needed, no retry required."""
    try:
        term = search_term.lower()
        for stock in _get_nigerian_stocks():
            if term in stock["name"].lower() or term in stock["description"].lower():
                return f"Ticker: {stock['ticker']}  |  Company: {stock['description']}"
        return f"No stock found matching '{search_term}'. Ask the user to clarify."
    except Exception as exc:
        logger.error("lookup_nigerian_ticker failed: %s", exc)
        return f"Error looking up ticker: {exc}"


@tool(
    "search_stock_price",
    description=(
        "Get the current price for an exact TradingView ticker "
        "(e.g. 'NSENG:UBA'). If you don't know the exact ticker, "
        "call lookup_nigerian_ticker first."
    ),
)
def search_stock_price(ticker: str) -> str:
    """Live Nigerian stock price via TradingView Screener."""

    @retry(
        max_retries=2,
        fallback=lambda e: f"Stock data for '{ticker}' temporarily unavailable. Error: {e}",
    )
    def _fetch(t: str) -> str:
        cols = ["name", "description", "close", "change", "high", "low", "volume"]
        payload = {
            "markets": [],
            "symbols": {"query": {"types": []}, "tickers": [t]},
            "options": {"lang": "en"},
            "columns": cols,
            "range": [0, 50],
        }
        resp = requests.post(
            _TRADINGVIEW_SCAN_URL,
            json=payload,
            headers={"User-Agent": "nairacle-research-agent/1.0"},
            timeout=_TRADINGVIEW_TIMEOUT_SECONDS,
        )
        resp.raise_for_status()
        rows = resp.json().get("data") or []
        if not rows:
            return f"No data for '{t}'. Use lookup_nigerian_ticker first."

        headers = ["ticker", *cols]
        table_rows = [
            [str(r.get("s", "")), *[str(v) for v in (r.get("d") or [])]]
            for r in rows
        ]
        widths = [
            max(len(h), *(len(row[i]) if i < len(row) else 0 for row in table_rows))
            for i, h in enumerate(headers)
        ]
        lines = [
            "  ".join(h.ljust(widths[i]) for i, h in enumerate(headers)),
            *(
                "  ".join(
                    (row[i] if i < len(row) else "").ljust(widths[i])
                    for i in range(len(headers))
                )
                for row in table_rows
            ),
        ]
        return "\n".join(lines)

    return _fetch(ticker)


_HISTORIC_TOOL_DESC = (
    "Retrieve **historic** price data for a Nigerian stock from the stock "
    "price database. Each stock stores daily rows with columns: "
    "date (YYYY-MM-DD), volume, and price.\n\n"
    "Use this tool when the user asks about past/historical prices, price "
    "on a specific date, or price changes over a date range. For *live* "
    "current-day prices, use search_stock_price instead.\n\n"
    "**Args:**\n"
    "  stock_name (required): The company name (exact or unique partial name, "
    "e.g. 'Zenith Bank', 'Dangote Cement', 'GTCO').\n"
    "  start_date (optional): Start date in YYYY-MM-DD format. If only "
    "this is provided, returns the price on that single date.\n"
    "  end_date (optional): End date in YYYY-MM-DD format. When provided "
    "together with start_date, returns all prices in that range.\n"
    "  latest_n (optional): Integer — return the N most recent trading "
    "days in chronological order. Ignored if start_date is provided. Defaults to 1."
)


@tool("search_historic_stock_price", description=_HISTORIC_TOOL_DESC)
def search_historic_stock_price(
    stock_name: str,
    start_date: str = "",
    end_date: str = "",
    latest_n: int = 1,
) -> str:
    """Query historic price data for a Nigerian stock."""

    @retry(
        max_retries=1,
        fallback=lambda e: f"Historic price lookup failed for '{stock_name}'. Error: {e}",
    )
    def _query() -> str:
        resolved, err = _resolve_stock_name(stock_name)
        if err is not None or resolved is None:
            return err or f"No stock database found for '{stock_name}'."

        if start_date and end_date:
            rows = _query_stock_db(
                resolved,
                "SELECT date, price, volume FROM prices WHERE date BETWEEN ? AND ? ORDER BY date ASC",
                (start_date, end_date),
                "SELECT date, price, volume FROM stock_prices WHERE stock_name = %s AND date BETWEEN %s AND %s ORDER BY date ASC",
                (resolved, start_date, end_date),
            )
        elif start_date:
            rows = _query_stock_db(
                resolved,
                "SELECT date, price, volume FROM prices WHERE date = ?",
                (start_date,),
                "SELECT date, price, volume FROM stock_prices WHERE stock_name = %s AND date = %s",
                (resolved, start_date),
            )
        else:
            rows = _query_stock_db(
                resolved,
                "SELECT date, price, volume FROM prices ORDER BY date DESC LIMIT ?",
                (latest_n,),
                "SELECT date, price, volume FROM stock_prices WHERE stock_name = %s ORDER BY date DESC LIMIT %s",
                (resolved, latest_n),
            )
            if rows:
                # Reverse DESC query results to chronological (ASC) order before
                # formatting and computing Start -> End price change.
                rows = list(reversed(rows))

        if rows is None:
            return f"No stock database found for '{stock_name}'."

        if not rows:
            if start_date and end_date:
                return f"No price data for '{stock_name}' between {start_date} and {end_date}."
            if start_date:
                return (
                    f"No price data for '{stock_name}' on {start_date}. "
                    "This may be a weekend or public holiday."
                )
            return f"No price data found for '{stock_name}'."

        header = f"Historic prices for {resolved}:\n"
        header += f"{'Date':<12} {'Price':>12} {'Volume':>14}\n"
        header += "-" * 40 + "\n"
        lines: list[str] = []
        for row_date, price, volume in rows:
            date_str = "" if row_date is None else str(row_date)
            price_str = "N/A" if price is None else str(price)
            vol_str = "N/A" if volume is None else str(volume)
            lines.append(f"{date_str:<12} {price_str:>12} {vol_str:>14}")

        if len(rows) > 1:
            prices: list[float] = []
            for r in rows:
                if r[1] is not None:
                    try:
                        prices.append(float(r[1]))
                    except (ValueError, TypeError):
                        continue
            if prices:
                lines.append("-" * 40)
                lines.append(
                    f"  Rows: {len(rows)}  |  "
                    f"High: {max(prices):.4f}  |  "
                    f"Low: {min(prices):.4f}  |  "
                    f"Start: {prices[0]:.4f}  |  "
                    f"End: {prices[-1]:.4f}"
                )
                change = prices[-1] - prices[0]
                pct = (change / prices[0]) * 100 if prices[0] != 0 else 0.0
                direction = "▲" if change >= 0 else "▼"
                lines.append(
                    f"  Change: {direction} {abs(change):.4f} "
                    f"({pct:+.2f}%)"
                )

        return header + "\n".join(lines)

    return _query()


_EMA_TOOL_DESC = (
    "Compute the **20-day EMA** and **50-day EMA** for a Nigerian stock, "
    "using historical daily closing prices from the stock price database. "
    "This is a single, self-contained tool call — it retrieves the data "
    "and computes the EMAs internally.\n\n"
    "Returns: the latest closing price, 20-EMA, 50-EMA, and whether the "
    "stock is trading ABOVE or BELOW each EMA (bullish/bearish signal).\n\n"
    "**Args:**\n"
    "  stock_name (required): The company name (exact or unique partial name, "
    "e.g. 'Zenith Bank', 'Dangote Cement', 'GTCO')."
)


@tool("compute_ema", description=_EMA_TOOL_DESC)
def compute_ema(stock_name: str) -> str:
    """Retrieve recent prices and compute 20-day & 50-day EMAs."""

    @retry(
        max_retries=1,
        fallback=lambda e: f"EMA computation failed for '{stock_name}'. Error: {e}",
    )
    def _compute() -> str:
        resolved, err = _resolve_stock_name(stock_name)
        if err is not None or resolved is None:
            return err or f"No stock database found for '{stock_name}'."

        rows = _query_stock_db(
            resolved,
            "SELECT date, price FROM prices ORDER BY date DESC LIMIT 200",
            (),
            "SELECT date, price FROM stock_prices WHERE stock_name = %s ORDER BY date DESC LIMIT 200",
            (resolved,),
        )

        if rows is None or not rows:
            return f"No price data found for '{stock_name}'."

        rows = list(reversed(rows))

        dated_prices: list[tuple[Any, float]] = []
        for row_date, price_val in rows:
            if price_val is None:
                continue
            try:
                dated_prices.append((row_date, float(price_val)))
            except (ValueError, TypeError):
                continue

        if len(dated_prices) < 20:
            return (
                f"Only {len(dated_prices)} valid price rows for "
                f"'{stock_name}' — need at least 20 to compute EMAs."
            )

        prices = [p for _, p in dated_prices]

        def _ema(data: list[float], period: int) -> list[float]:
            if len(data) < period:
                return []
            multiplier = 2.0 / (period + 1)
            sma = sum(data[:period]) / period
            ema_values = [sma]
            for price in data[period:]:
                ema_values.append(
                    price * multiplier + ema_values[-1] * (1 - multiplier)
                )
            return ema_values

        ema_20 = _ema(prices, 20)
        ema_50 = _ema(prices, 50)

        latest_price = prices[-1]
        latest_date = dated_prices[-1][0]

        lines = [f"EMA Analysis for {resolved} (as of {latest_date}):"]
        lines.append(f"  Data points used: {len(prices)}")
        lines.append(f"  Latest close: {latest_price:.4f}")
        lines.append("")

        if ema_20:
            ema_20_val = ema_20[-1]
            diff_20 = latest_price - ema_20_val
            pct_20 = (diff_20 / ema_20_val) * 100 if ema_20_val else 0.0
            signal_20 = "ABOVE ▲ (bullish)" if diff_20 >= 0 else "BELOW ▼ (bearish)"
            lines.append(f"  20-day EMA: {ema_20_val:.4f}")
            lines.append(
                f"    Price is {signal_20} the 20-EMA by {abs(diff_20):.4f} ({abs(pct_20):.2f}%)"
            )
        else:
            lines.append("  20-day EMA: insufficient data (need ≥20 rows)")

        lines.append("")

        if ema_50:
            ema_50_val = ema_50[-1]
            diff_50 = latest_price - ema_50_val
            pct_50 = (diff_50 / ema_50_val) * 100 if ema_50_val else 0.0
            signal_50 = "ABOVE ▲ (bullish)" if diff_50 >= 0 else "BELOW ▼ (bearish)"
            lines.append(f"  50-day EMA: {ema_50_val:.4f}")
            lines.append(
                f"    Price is {signal_50} the 50-EMA by {abs(diff_50):.4f} ({abs(pct_50):.2f}%)"
            )
        else:
            lines.append("  50-day EMA: insufficient data (need ≥50 rows)")

        if ema_20 and ema_50:
            lines.append("")
            if ema_20[-1] > ema_50[-1]:
                lines.append("  EMA Crossover: 20-EMA is ABOVE 50-EMA → bullish trend")
            elif ema_20[-1] < ema_50[-1]:
                lines.append("  EMA Crossover: 20-EMA is BELOW 50-EMA → bearish trend")
            else:
                lines.append("  EMA Crossover: 20-EMA equals 50-EMA → neutral")

            if len(ema_20) >= 4 and len(ema_50) >= 4:
                offset = len(ema_20) - len(ema_50)
                if offset >= 0:
                    for i in range(-3, 0):
                        e20_prev = ema_20[offset + len(ema_50) + i - 1]
                        e50_prev = ema_50[i - 1]
                        e20_curr = ema_20[offset + len(ema_50) + i]
                        e50_curr = ema_50[i]
                        if e20_prev <= e50_prev and e20_curr > e50_curr:
                            lines.append("  ⚡ GOLDEN CROSS detected in last 3 days!")
                            break
                        if e20_prev >= e50_prev and e20_curr < e50_curr:
                            lines.append("  ⚡ DEATH CROSS detected in last 3 days!")
                            break

        return "\n".join(lines)

    return _compute()
