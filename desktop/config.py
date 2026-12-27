"""App-wide settings. Edit this file to customise the journal."""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

import home_zone
import update_launcher

APP_NAME = "Afterbell Journal"
APP_VERSION = "1.2.0"
DISCLAIMER = "Afterbell Journal is not affiliated with or endorsed by TradingView, Tradovate, DeepCharts or any broker or prop firm."
CURRENCY = "$"
# Where new versions come from: update.json and the packages it names, on a download site (see PACKAGING.md).
# Empty = the app doesn't look for updates, and says so. It is off here: a copy built from this code must never be
# replaced by a package made from something else.
UPDATE_URL = ""
# Where "Send feedback" (bottom right of the window, and Help) addresses its email. Empty: there is no
# Send feedback at all. Use an address made for it (not a personal one): it ships inside the app.
FEEDBACK_EMAIL = ""

# Everything lives here: journal.db plus a screenshots/ folder.
# Set the AFTERBELL_JOURNAL_DIR environment variable to store it somewhere else.
# (A journal made before version 1.2.0, when the app had another name, stays in the folder it was in.)
DATA_DIR = update_launcher.data_folder()
DB_PATH = DATA_DIR / "journal.db"
SHOTS_DIR = DATA_DIR / "screenshots"

# Offered last on every trade, after your own strategies: lets you type a name for this trade only.
OTHER_STRATEGY = "Other"

# Instruments offered as quick-pick buttons. Add more here, or with the "+" next
# to the symbol buttons / Tags > Manage symbols….
DEFAULT_SYMBOLS: list[str] = []  # none: every new journal adds its own

# The account a new journal starts with (name, size; 0 = not given). Change it or add more in the app:
# Accounts > Manage accounts….
DEFAULT_ACCOUNTS = [("My account", 0)]

# Timeframe labels offered for each screenshot (edit them in the app: Tags >
# Manage timeframes…, or "Edit labels" under the screenshots). "Other" = type your own.
DEFAULT_TIMEFRAMES = ["1m", "5m", "15m", "1H", "4H", "Daily", "Weekly"]
OTHER_TIMEFRAME = "Other"

# "View on chart": the TradingView chart link the button opens (chart_link.py). TV_SYMBOLS maps each journal
# symbol to the symbol TradingView should open — add a line for any symbol you trade that isn't listed. A symbol that isn't
# listed is tried as typed (e.g. "EURUSD", or the code in brackets such as "(MES)").
TV_CHART_URL = "https://www.tradingview.com/chart/"
TV_SYMBOLS = {
    "Micro Gold (COMEX)": "COMEX_MINI:MGC1!",
    "Micro E-mini NASDAQ (MNQ)": "CME_MINI:MNQ1!",
    "MGC": "COMEX_MINI:MGC1!",
    "MNQ": "CME_MINI:MNQ1!",
    "MES": "CME_MINI:MES1!",
    "MYM": "CBOT_MINI:MYM1!",
    "M2K": "CME_MINI:M2K1!",
    "MCL": "NYMEX:MCL1!",
    "GOLD": "COMEX:GC1!",
    "BTC": "BINANCE:BTCUSDT",
    "Solana": "BINANCE:SOLUSDT",
}
# Timeframe label (as on your screenshots) -> TradingView interval. Other labels such as "30m", "2H" or
# "3D" are worked out automatically; this is just for the ones that aren't plain numbers + a unit.
TV_INTERVALS = {"daily": "D", "weekly": "W", "monthly": "M"}
TV_DEFAULT_INTERVAL = "15"  # used when the trade has no recognisable timeframe label

# Futures: "View on chart" opens the exact contract the trade was taken on (e.g. COMEX_MINI:MGCZ2026) rather than
# the continuous chart (MGC1!), whose older prices shift at every roll. Contract root -> TradingView exchange
# prefix, checked against TradingView's own symbol search on 2026-11-26 (note NQ is CME_MINI, GC is COMEX).
TV_FUTURES_EXCHANGES = {
    "MGC": "COMEX_MINI", "GC": "COMEX", "SIL": "COMEX_MINI", "SI": "COMEX",
    "MNQ": "CME_MINI", "NQ": "CME_MINI", "MES": "CME_MINI", "ES": "CME_MINI", "M2K": "CME_MINI", "RTY": "CME_MINI",
    "MYM": "CBOT_MINI", "YM": "CBOT_MINI", "MCL": "NYMEX", "CL": "NYMEX",
}
# A trade with no fills gets the front-month contract for its date (see contracts.py):
# gold (MGC / GC) moves to the next of these months this many business days before the current one's first notice
# day (the last business day of the month before it). 2 matches when most of the trading moved at the Dec 2026 roll.
GOLD_CONTRACT_MONTHS = "GJMQVZ"
GOLD_ROLL_BUSINESS_DAYS = 2
# Nasdaq (MNQ / NQ) is quarterly (H M U Z) and moves this many calendar days before expiry (the third Friday),
# which is CME's roll Thursday.
NASDAQ_ROLL_DAYS = 8

# Matching fills to trades (same symbol): a trade whose entry time is within FILL_CLEAR_MINUTES of the first fill
# is a clear match — as long as no other trade is within FILL_AMBIGUOUS_MINUTES. Anything less certain is shown for
# you to confirm; trades up to FILL_NEAR_MINUTES away are offered as choices.
FILL_CLEAR_MINUTES = 5
FILL_AMBIGUOUS_MINUTES = 15
FILL_NEAR_MINUTES = 90
# Contract specs (CME / COMEX / NYMEX): root -> (tick size, dollar value of one tick, per contract).
# The fill review uses them for the dollar risk  |entry − stop| ÷ tick size × tick value × contracts  and, for fills with
# no journal trade, the P/L (before commissions). A contract not listed here gets no risk and a $0 amount to fill in.
CONTRACT_SPECS = {
    "MGC": (0.10, 1.00), "GC": (0.10, 10.00),        # gold: micro $1 / full $10 per 0.10
    "SIL": (0.005, 5.00), "SI": (0.005, 25.00),       # silver
    "MNQ": (0.25, 0.50), "NQ": (0.25, 5.00),          # Nasdaq: micro $0.50 / full $5 per 0.25
    "MES": (0.25, 1.25), "ES": (0.25, 12.50),         # S&P 500
    "MYM": (1.0, 0.50), "YM": (1.0, 5.00),            # Dow
    "M2K": (0.10, 0.50), "RTY": (0.10, 5.00),         # Russell 2000
    "MCL": (0.01, 1.00), "CL": (0.01, 10.00),         # crude oil
}
# Dollar value of a 1.00 price move per contract, worked out from the specs above (e.g. MGC 1.00 ÷ 0.10 = $10).
FILL_POINT_VALUES = {root: round(value / tick, 6) for root, (tick, value) in CONTRACT_SPECS.items()}

# How a trade ended. Picking one works out the P/L and the win / loss result.
EXIT_OUTCOMES = {"tp": "Hit Take Profit", "sl": "Hit Stop Loss", "manual": "Closed Manually", "be": "Break-even"}

# Missed reads: setups you read but didn't take (kept apart from real trades).
MISSED_OUTCOMES = {
    "stopped": "Stopped out, no partial",
    "partial_then_tp": "Partial hit, then full TP",
    "partial_then_be": "Partial hit, then breakeven",
    "partial_then_sl": "Partial hit, then original stop",
    "full_tp": "Full TP, no partial set",
}
MISSED_PARTIAL_OUTCOMES = {"partial_then_tp", "partial_then_be", "partial_then_sl"}  # need a planned partial TP
DEFAULT_PARTIAL_PCT = 50  # % of the position closed at the partial TP unless you enter another split

# "RR at least" choices on the Stats filter.
RR_THRESHOLDS = [1.0, 1.5, 2.0, 3.0]

# Trading sessions: each starts when its market opens, in that market's own local
# time, and runs until the next one opens. Times are converted to the journal's zone
# (home_zone.py) for each trade's date, so daylight saving is handled everywhere.
SESSION_OPENS = {
    "Sydney": ("Australia/Sydney", "09:00"),
    "Asian": ("Asia/Tokyo", "09:00"),
    "London": ("Europe/London", "08:00"),
    "New York": ("America/New_York", "09:30"),
}
SESSIONS = list(SESSION_OPENS)
OUTSIDE_SESSIONS = "Outside sessions"  # kept for older data; every time now falls in a session

# Preset tags, shown as toggles on every trade: category -> group -> tag names ("" = no group label). More are added
# in the app: Tags > Manage tags….
DEFAULT_TAGS = {
    "Mistakes": {
        "": [
            "Chased market",
            "FOMO entry",
            "Revenge trade",
            "Moved stop loss",
            "Closed trade for no reason",
            "Oversized position",
            "Exited too early",
            "Held too long",
        ],
    },
}

# Tags in this category feed the "Most common mistake" stat and are shown in amber.
MISTAKE_CATEGORY = "Mistakes"


def is_mistake(tag) -> bool:
    return tag.category == MISTAKE_CATEGORY


@lru_cache(maxsize=4096)
def _session_opens(day: date, local: ZoneInfo) -> tuple[tuple[datetime, str], ...]:
    """Every session open around `day`, as naive datetimes in the `local` zone, oldest first."""
    opens = []
    for name, (tz, hhmm) in SESSION_OPENS.items():
        zone = ZoneInfo(tz)
        for offset in (-1, 0, 1):  # the market's own calendar day can differ from ours
            d = day + timedelta(days=offset)
            at = datetime(d.year, d.month, d.day, *map(int, hhmm.split(":")), tzinfo=zone)
            opens.append((at.astimezone(local).replace(tzinfo=None), name))
    return tuple(sorted(opens))


def session_for(trade_time: str, trade_date: str | None = None) -> str:
    """The session a trade's entry time falls in: whichever market opened most recently.
    `trade_time` is 'HH:MM' in the journal's zone; "" if no time is logged."""
    if not trade_time:
        return ""
    day = date.fromisoformat(trade_date) if trade_date else home_zone.today()
    at = datetime.combine(day, datetime.strptime(trade_time, "%H:%M").time())
    latest = [name for opened, name in _session_opens(day, home_zone.info()) if opened <= at]
    return latest[-1] if latest else OUTSIDE_SESSIONS


def sessions_for(trade_time: str, trade_date: str | None = None) -> list[str]:
    """[session] for a logged time, [] if none (kept as a list for filtering)."""
    session = session_for(trade_time, trade_date)
    return [session] if session else []


def session_opens_today() -> list[tuple[str, str]]:
    """[(session, '9:00 am'), …] for today, in local time — for labels and tooltips."""
    today = home_zone.today()
    seen = {}
    for opened, name in _session_opens(today, home_zone.info()):
        if opened.date() == today or name not in seen:
            seen[name] = opened
    return [(name, fmt_time(seen[name].strftime("%H:%M"))) for name in SESSIONS if name in seen]


# ---- 12-hour clock --------------------------------------------------------------
# Times are stored as 24-hour 'HH:MM' (so they sort correctly) and always shown
# and typed as 12-hour with am / pm.

def fmt_time(hhmm: str) -> str:
    """'14:30' -> '2:30 pm', '09:05' -> '9:05 am', '00:15' -> '12:15 am'."""
    if not hhmm:
        return ""
    h, m = map(int, hhmm.split(":"))
    return f"{h % 12 or 12}:{m:02d} {'am' if h < 12 else 'pm'}"


def fmt_clock(at: datetime, seconds: bool = True) -> str:
    """A datetime's time of day: '1:15:01 pm' (or '1:15 pm')."""
    return f"{at.hour % 12 or 12}:{at:%M{':%S' if seconds else ''}} {'am' if at.hour < 12 else 'pm'}"


def fmt_hour(hour: int) -> str:
    """14 -> '2 pm', 0 or 24 -> '12 am', 12 -> '12 pm'."""
    hour %= 24
    return f"{hour % 12 or 12} {'am' if hour < 12 else 'pm'}"


def short_money(value: float) -> str:
    """25000 -> '$25K', 1500000 -> '$1.5M', 2500.5 -> '$2,500.50'."""
    for div, suffix in ((1_000_000, "M"), (1_000, "K")):
        if value >= div and (value / div * 10) == int(value / div * 10):
            return f"{CURRENCY}{value / div:g}{suffix}"
    return money(value, signed=False)


def account_label(name: str, size: float | None) -> str:
    """'50K' stays '50K'; 'Apex #3' becomes 'Apex #3 · $100K' so the size is always visible."""
    if not size:
        return name
    short = short_money(size)
    return name if name.replace(" ", "").lower() in (short.lower(), short.removeprefix(CURRENCY).lower()) \
        else f"{name} · {short}"


def parse_size(text: str) -> float | None:
    """'25k', '$50K', '1.5m', '25,000', '25.000' -> a positive amount, else None."""
    t = text.strip().lower().replace(CURRENCY.lower(), "").replace(" ", "")
    if re.fullmatch(r"\d{1,3}(\.\d{3})+", t):   # dollars never have three decimals
        t = t.replace(".", "")
    mult = 1
    if t.endswith("k"):
        mult, t = 1_000, t[:-1]
    elif t.endswith("m"):
        mult, t = 1_000_000, t[:-1]
    value = parse_number(t)
    return value * mult if value and value > 0 else None


def plain_number(text: str) -> str:
    """'29,875.25', '29875,25' and '29.875,25' -> '29875.25': many countries write the decimals after a comma. With one to
    three digits before a comma and three after it, as in '1,250', it is for the thousands."""
    text = text.strip()
    m = re.fullmatch(r"(-?)(\d{1,3}(?:\.\d{3})+|\d*),(\d*)", text)
    if m and not re.fullmatch(r"-?[1-9]\d{0,2},\d{3}", text):
        return f"{m[1]}{m[2].replace('.', '')}.{m[3]}"
    return text.replace(",", "")


def parse_number(text: str) -> float | None:
    text = plain_number(text)
    try:
        return float(text) if text else None
    except ValueError:
        return None


def direction(entry: float | None, stop: float | None, opened: str = "") -> str:
    """'long' if the stop is below the entry, 'short' if above. When they don't say, the side of the fill that opened the
    trade does (`opened`: Trade.opened). '' if unknown."""
    if entry is None or stop is None or entry == stop:
        return {"buy": "long", "sell": "short"}.get(opened, "")
    return "long" if stop < entry else "short"


def outcome_pnl(outcome: str, risk: float | None, entry: float | None, stop: float | None,
                rr: float | None, exit_price: float | None) -> tuple[float | None, str]:
    """P/L in dollars from how the trade ended, or (None, what's missing).

    Hit TP          = risk × RR
    Hit SL          = −risk
    Closed manually = risk × (exit − entry) ÷ (entry − stop)   — the signs make this
                      right for longs and shorts alike
    Break-even      = 0
    """
    if outcome == "be":
        return 0.0, ""
    if not risk:
        return None, "the risk ($)"
    if outcome == "sl":
        return -risk, ""
    if outcome == "tp":
        return (risk * rr, "") if rr else (None, "the RR (entry, stop loss and take profit — or type it)")
    if outcome == "manual":
        missing = [name for name, v in (("entry price", entry), ("stop loss", stop), ("exit price", exit_price))
                   if v is None]
        if missing:
            return None, ", ".join(missing)
        if entry == stop:
            return None, "a stop loss different from the entry"
        return risk * (exit_price - entry) / (entry - stop), ""
    return None, "an outcome"


def exit_pnl(risk: float | None, entry: float | None, stop: float | None, price: float | None,
             share: float | None) -> float | None:
    """P/L of one exit (a partial or the runner): risk × share of the position ×
    (exit − entry) ÷ (entry − stop) — the Closed Manually formula, for part of the size."""
    if not risk or entry is None or stop is None or price is None or share is None or entry == stop:
        return None
    return risk * share * (price - entry) / (entry - stop)


def missed_r(outcome: str, entry: float | None, stop: float | None, target: float | None,
             partial: float | None = None, partial_pct: float | None = None) -> float | None:
    """Hypothetical result of a missed read in R. With f = share closed at the partial
    (default 50%), Rp = R at the partial TP and Rt = R at the full TP:
      Stopped out, no partial        = −1
      Full TP, no partial set        = Rt
      Partial hit, then full TP      = f·Rp + (1 − f)·Rt
      Partial hit, then breakeven    = f·Rp
      Partial hit, then original stop = f·Rp − (1 − f)
    None until an outcome is set, or if the prices needed are missing / on the wrong side."""
    if outcome == "stopped":
        return -1.0
    rt = risk_reward(entry, stop, target)[0]
    if outcome == "full_tp":
        return rt
    if outcome not in MISSED_PARTIAL_OUTCOMES:
        return None
    if partial is None or entry is None or stop is None or entry == stop:
        return None
    rp = (partial - entry) / (entry - stop)
    if rp <= 0 or (rt is not None and rp >= rt):  # the partial must sit between entry and the full TP
        return None
    f = (partial_pct if partial_pct and 0 < partial_pct < 100 else DEFAULT_PARTIAL_PCT) / 100
    if outcome == "partial_then_tp":
        return None if rt is None else f * rp + (1 - f) * rt
    if outcome == "partial_then_be":
        return f * rp
    return f * rp - (1 - f)


def quality_label(q: float) -> str:
    """3 -> 'Average', 3.5 -> 'Average–Good', 0.5 -> 'Poor'."""
    lo = int(q)
    if q == lo:
        return QUALITY_LABELS.get(lo, "")
    if lo == 0:
        return QUALITY_LABELS[1]
    return f"{QUALITY_LABELS[lo]}–{QUALITY_LABELS[lo + 1]}"


def fmt_num(v: float) -> str:
    """A price or amount for an input box, with every digit kept: 29875.25 -> '29875.25'.
    (Plain '{:g}' would round to 6 significant digits, e.g. '29875.2'.)"""
    return format(v, ".10f").rstrip("0").rstrip(".")


def fmt_quality(q: float) -> str:
    """3 -> '3', 3.5 -> '3.5'."""
    return f"{q:g}"


def risk_reward(entry: float | None, stop: float | None, target: float | None) -> tuple[float | None, str]:
    """RR from prices, plus a note: 'long' / 'short', or why it can't be worked out."""
    if entry is None or stop is None or target is None:
        return None, ""
    if stop < entry < target:
        direction = "long"
    elif target < entry < stop:
        direction = "short"
    else:
        return None, "stop and target must be on opposite sides of entry"
    return abs(target - entry) / abs(entry - stop), direction


def parse_time(text: str) -> str | None:
    """Read a typed time and return 24-hour 'HH:MM'. '' -> ''. Invalid -> None.

    Accepts 12-hour with am/pm ('9:30 am', '930pm', '9pm', '12:15 a.m.') and,
    without am/pm, 24-hour ('21:30', '0930')."""
    t = text.strip().lower().replace(".", "").replace(" ", "")
    if not t:
        return ""
    suffix = None
    for s in ("am", "pm", "a", "p"):
        if t.endswith(s):
            suffix, t = s[0], t[: -len(s)]
            break
    digits = t.replace(":", "")
    if not digits.isdigit() or not 1 <= len(digits) <= 4:
        return None
    if len(digits) <= 2:  # just an hour: '9pm'
        h, m = int(digits), 0
    else:
        h, m = int(digits[:-2]), int(digits[-2:])
    if m > 59:
        return None
    if suffix:
        if not 1 <= h <= 12:
            return None
        h = h % 12 + (12 if suffix == "p" else 0)
    elif len(digits) <= 2 or h > 23:
        return None  # a bare '9' is ambiguous — needs am/pm
    return f"{h:02d}:{m:02d}"

QUALITY_LABELS = {1: "Poor", 2: "Below average", 3: "Average", 4: "Good", 5: "A+ setup"}


def money(value: float, signed: bool = True) -> str:
    text = f"{CURRENCY}{abs(value):,.2f}"
    if not signed:
        return text
    if value > 0:
        return "+" + text
    if value < 0:
        return "−" + text
    return text
