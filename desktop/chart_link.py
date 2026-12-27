"""'View on chart': builds the TradingView link for a trade and opens it in the default browser.

The link is the normal chart address with the trade's symbol and timeframe, nothing else, e.g.

    https://www.tradingview.com/chart/?symbol=CME_MINI%3AMNQ1%21&interval=15
"""
from __future__ import annotations

import re
from urllib.parse import quote

from config import TV_CHART_URL, TV_DEFAULT_INTERVAL, TV_INTERVALS, TV_SYMBOLS

_UNIT = re.compile(r"^(\d+)\s*(m|min|mins|minute|minutes|h|hr|hrs|hour|hours|d|day|days|w|wk|wks|week|weeks)$", re.I)
_PAREN = re.compile(r"\(([^()]+)\)\s*$")


def tv_symbol(symbol: str) -> str:
    """The TradingView symbol for a journal symbol: from TV_SYMBOLS, else the text as typed."""
    text = (symbol or "").strip()
    if not text:
        return ""
    known = {k.lower(): v for k, v in TV_SYMBOLS.items()}
    if text.lower() in known:
        return known[text.lower()]
    if ":" in text:  # already a TradingView symbol, e.g. "BINANCE:ETHUSDT"
        return text.replace(" ", "")
    m = _PAREN.search(text)  # "Micro E-mini S&P (MES)" -> MES
    return (m.group(1) if m else text).replace(" ", "").upper()


def tv_interval(label: str) -> str | None:
    """A timeframe label ('15m', '4H', 'Daily', '2h') as a TradingView interval ('15', '240', 'D', '120'), or None."""
    text = (label or "").strip()
    if not text:
        return None
    if text.lower() in TV_INTERVALS:
        return TV_INTERVALS[text.lower()]
    m = _UNIT.match(text)
    if not m:
        return None
    n, unit = int(m.group(1)), m.group(2).lower()
    if n <= 0:
        return None
    if unit.startswith("m"):
        return str(n)
    if unit.startswith("h"):
        return str(n * 60)
    if unit.startswith("d"):
        return "D" if n == 1 else f"{n}D"
    return "W" if n == 1 else f"{n}W"


def pick_interval(labels) -> str:
    """The first timeframe in `labels` TradingView understands (put the selected screenshot's first)."""
    for label in labels:
        interval = tv_interval(label)
        if interval:
            return interval
    return TV_DEFAULT_INTERVAL


def chart_problem(symbol: str) -> str:
    """Why the button can't work yet ('add symbol first'), or '' when it can."""
    return "" if tv_symbol(symbol) else "add symbol first"


def chart_url(symbol: str, timeframe_labels=(), tv_override: str = "") -> str | None:
    """The TradingView link for a trade, or None while the symbol is missing. `tv_override` is the exact futures contract
    to open (e.g. 'COMEX_MINI:MGCZ2026', from contracts.chart_symbol) instead of the symbol's continuous chart."""
    if chart_problem(symbol):
        return None
    return (f"{TV_CHART_URL}?symbol={quote(tv_override or tv_symbol(symbol), safe='')}"
            f"&interval={pick_interval(timeframe_labels)}")


def open_chart(url: str) -> None:
    """Opens a chart link in the default browser."""
    from PySide6.QtCore import QUrl
    from PySide6.QtGui import QDesktopServices
    QDesktopServices.openUrl(QUrl(url))
