"""Which futures contract a trade was taken on, so "View on chart" opens that contract (COMEX_MINI:MGCZ2026)
instead of the continuous chart (COMEX_MINI:MGC1!), whose older prices shift by the roll gap after every roll.

Where the contract comes from, in this order:
  1. the trade's fills: the entry (first) fill's symbol, e.g. "MGCZ2026" or "MGCZ6";
  2. the trade's date and symbol: the front-month contract by volume on that CME trading day
     (gold: G J M Q V Z, rolling a couple of business days before first notice day;
      Nasdaq: H M U Z, rolling 8 days before the third-Friday expiry);
  3. nothing: the chart opens the continuous symbol, with a note that its prices may be shifted.

Contracts are stored on the trade as root + month code + 4-digit year ("MGCZ2026"); a full TradingView symbol
typed by hand ("COMEX_MINI:MGCZ2026") is kept as typed.
"""
from __future__ import annotations

import calendar
import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import home_zone
from chart_link import tv_symbol
from config import (
    FILL_POINT_VALUES, GOLD_CONTRACT_MONTHS, GOLD_ROLL_BUSINESS_DAYS, NASDAQ_ROLL_DAYS,
    TV_FUTURES_EXCHANGES,
)

MONTH_CODES = "FGHJKMNQUVXZ"  # January .. December
MONTHS = {m: i + 1 for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct",
                                         "nov", "dec"))}  # a month by its first three letters: "dec" -> 12
GOLD_ROOTS = {"MGC", "GC"}
NASDAQ_ROOTS = {"MNQ", "NQ"}
CONTINUOUS_NOTE = "continuous chart, prices may be shifted"

_CONTRACT = re.compile(r"^([A-Z][A-Z0-9]*?)([FGHJKMNQUVXZ])(\d{4}|\d{1,2})$")
_CONTINUOUS = re.compile(r"^([A-Z][A-Z0-9]*?)\d!$")


def _bare(text: str) -> str:
    """'COMEX_MINI:MGCZ2026' -> 'MGCZ2026' (upper case, no spaces, no exchange prefix)."""
    t = (text or "").replace(" ", "").upper()
    return t.split(":", 1)[1] if ":" in t else t


def parse(text: str, near_year: int) -> tuple[str, str, int] | None:
    """'MGCZ6' / 'MGCZ26' / 'MGCZ2026' / 'COMEX_MINI:MGCZ2026' -> ('MGC', 'Z', 2026), or None.
    A 1- or 2-digit year is read as the year nearest `near_year` (the trade's year), so 'Z6' in 2026 is 2026
    and 'G7' is 2027."""
    m = _CONTRACT.match(_bare(text))
    if not m:
        return None
    root, month, digits = m.groups()
    if len(digits) == 4:
        year = int(digits)
    else:
        step = 10 ** len(digits)
        base = near_year - near_year % step + int(digits)
        year = min((base - step, base, base + step), key=lambda y: (abs(y - near_year), -y))
    return root, month, year


def believed(text: str, near_year: int) -> tuple[str, str, int] | None:
    """parse(), for a symbol nobody typed in as a contract (a fill's, a file's): 'HK50', 'EU50' or 'SQ3' look like
    root + month code + year but aren't. It is only believed when the journal knows the root (CONTRACT_SPECS), or
    the root has at least two characters and the year is near `near_year`."""
    p = parse(text, near_year)
    if p and (p[0] in FILL_POINT_VALUES or (len(p[0]) >= 2 and abs(p[2] - near_year) <= 3)):
        return p
    return None


def canonical(text: str, near_year: int) -> str:
    """The stored form of a contract: 'MGCZ6' -> 'MGCZ2026'. A typed full TradingView symbol ('EXCHANGE:XYZ')
    that isn't a plain contract is kept as typed. '' if it isn't a contract at all."""
    raw = (text or "").strip()
    p = parse(raw, near_year)
    if p:
        return f"{p[0]}{p[1]}{p[2]}"
    return raw.replace(" ", "") if ":" in raw else ""


def tv_contract(contract: str) -> str:
    """'MGCZ2026' -> 'COMEX_MINI:MGCZ2026' (TradingView's exchange prefix + contract), '' when the exchange isn't
    known. A full TradingView symbol typed by hand is used as it is."""
    raw = (contract or "").strip().replace(" ", "")
    if ":" in raw:
        return raw.upper()
    p = parse(raw, date.today().year)
    if not p or p[0] not in TV_FUTURES_EXCHANGES:
        return ""
    return f"{TV_FUTURES_EXCHANGES[p[0]]}:{p[0]}{p[1]}{p[2]}"


def root_of(symbol: str) -> str:
    """The futures root of a journal symbol: 'Micro Gold (COMEX)' -> 'MGC', 'MNQ' -> 'MNQ', 'GOLD' -> 'GC'.
    '' for anything that isn't a futures contract we know (crypto, forex...). Not the same as journal_root, which
    gives every symbol a root."""
    bare = _bare(tv_symbol(symbol))
    m = _CONTINUOUS.match(bare)
    root = m.group(1) if m else bare
    if root in TV_FUTURES_EXCHANGES:
        return root
    p = parse(bare, date.today().year)  # a contract typed as the symbol, e.g. "MGCZ2026"
    return p[0] if p and p[0] in TV_FUTURES_EXCHANGES else ""


def symbol_root(text: str, near_year: int | None = None) -> str:
    """'CME_MINI:MNQZ2026' / 'MNQZ6' / 'MNQ1!' / 'Micro E-mini NASDAQ (MNQ)' -> 'MNQ'. Unknown shapes come back
    upper-cased without spaces, e.g. 'BINANCE:BTCUSDT' -> 'BTCUSDT'. So does a symbol that only looks like a root, a
    month and a year: 'HK50' (believed(), with `near_year` the year it was traded in, default this one), and
    'UK100' (no contract year has three digits)."""
    s = re.sub(r"\s+", "", str(text or "")).upper().split(":")[-1]
    s = re.sub(r"\d+!$", "", s)  # continuous contract: MNQ1! -> MNQ
    m = re.match(r"^([A-Z0-9]{1,6}?)[FGHJKMNQUVXZ](\d{1,2}|\d{4})$", s)
    year = near_year or date.today().year
    return m.group(1) if m and (believed(s, year) or not parse(s, year)) else s


def symbol_contract(symbol: str, root: str, near_year: int) -> str:
    """'COMEX_MINI:MGCZ6' / 'MGCZ2026' -> 'MGCZ2026' (parse reads a short year as the one nearest
    `near_year`). A symbol with no month, or one whose root isn't `root`, gives `root` alone."""
    p = parse(symbol, near_year)
    return f"{p[0]}{p[1]}{p[2]}" if p and p[0] == root else root


# Micro and full-size contracts of the same market. A journal trade in the other size is offered as a possible match
# (never a clear one), so fills are never turned into a second trade just because the trade was saved as "GOLD" (GC).
FAMILIES = [{"MGC", "GC"}, {"SIL", "SI"}, {"MNQ", "NQ"}, {"MES", "ES"}, {"MYM", "YM"}, {"M2K", "RTY"}, {"MCL", "CL"}]


def same_market(a: str, b: str) -> bool:
    return a == b or any(a in fam and b in fam for fam in FAMILIES)


def journal_root(symbol: str) -> str:
    """A journal symbol's contract root, through the same TradingView mapping "View on chart" uses (TV_SYMBOLS).
    Unlike root_of, a symbol that isn't a known future still gives something: 'BINANCE:BTCUSDT' -> 'BTCUSDT'."""
    return symbol_root(tv_symbol(symbol)) if symbol else ""


def chart_symbol(symbol: str, contract: str) -> tuple[str, str]:
    """(TradingView symbol to open, note) for "View on chart". With a usable contract: ('COMEX_MINI:MGCZ2026', '').
    A futures symbol without one: (its continuous chart, CONTINUOUS_NOTE). Anything else (crypto...): (its
    TradingView symbol, '')."""
    exact = tv_contract(contract)
    if exact:
        return exact, ""
    return tv_symbol(symbol), (CONTINUOUS_NOTE if root_of(symbol) else "")


# ---- 1. from the fills --------------------------------------------------------------------------------

def from_fills(fills, near_year: int) -> str:
    """The entry fill's contract ('MGCZ2026'), or ''. `fills` are trade_fills rows (or dicts) with 'symbol' and
    'filled_at'; the entry is the earliest fill."""
    rows = sorted(fills or [], key=lambda f: (f["filled_at"] or ""))
    for f in rows:
        p = believed(f["symbol"], near_year)
        if p:
            return f"{p[0]}{p[1]}{p[2]}"
    return ""


# ---- 2. from the date ---------------------------------------------------------------------------------

def cme_trade_date(trade_date: str, trade_time: str = "") -> date | None:
    """The CME trading day a trade belongs to. CME's day starts at 17:00 Chicago
    time, so e.g. 26 Nov 14:40 in Sydney (Wed 25 Nov 21:40 in Chicago, the evening session) is Thursday 26 Nov's session.
    Without a time the date itself is used."""
    try:
        d = datetime.strptime(trade_date, "%Y-%m-%d")
    except (TypeError, ValueError):
        return None
    try:
        hh, mm = (int(x) for x in (trade_time or "").split(":"))
        local = d.replace(hour=hh, minute=mm, tzinfo=home_zone.info())
        chicago = local.astimezone(ZoneInfo("America/Chicago"))
    except (ValueError, ZoneInfoNotFoundError):
        return d.date()
    day = chicago.date() + (timedelta(days=1) if chicago.hour >= 17 else timedelta())
    while day.weekday() >= 5:  # a Friday-evening or weekend time belongs to Monday's session
        day += timedelta(days=1)
    return day


def _last_business_day(year: int, month: int) -> date:
    d = date(year, month, calendar.monthrange(year, month)[1])
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def _business_days_before(d: date, n: int) -> date:
    while n > 0:
        d -= timedelta(days=1)
        if d.weekday() < 5:
            n -= 1
    return d


def _third_friday(year: int, month: int) -> date:
    first = date(year, month, 1)
    return first + timedelta(days=(4 - first.weekday()) % 7 + 14)


def _code(root: str, year: int, month: int) -> str:
    return f"{root}{MONTH_CODES[month - 1]}{year}"


def gold_roll_date(year: int, month: int) -> date:
    """First day the next gold contract is used instead of (year, month): GOLD_ROLL_BUSINESS_DAYS business days
    before first notice day, which is the last business day of the month before the contract month."""
    prev_y, prev_m = (year - 1, 12) if month == 1 else (year, month - 1)
    return _business_days_before(_last_business_day(prev_y, prev_m), GOLD_ROLL_BUSINESS_DAYS)


def nasdaq_roll_date(year: int, month: int) -> date:
    """First day the next Nasdaq contract is used: NASDAQ_ROLL_DAYS before the third-Friday expiry."""
    return _third_friday(year, month) - timedelta(days=NASDAQ_ROLL_DAYS)


def front_month(root: str, day: date) -> str:
    """The front-month contract by volume for `root` on CME trading day `day`, e.g. ('MGC', 26 Nov 2026) ->
    'MGCG2027'. '' for roots without a roll rule."""
    if root in GOLD_ROOTS:
        months, roll = [MONTH_CODES.index(c) + 1 for c in GOLD_CONTRACT_MONTHS], gold_roll_date
    elif root in NASDAQ_ROOTS:
        months, roll = [3, 6, 9, 12], nasdaq_roll_date
    else:
        return ""
    for year in (day.year, day.year + 1, day.year + 2):
        for month in sorted(months):
            if day < roll(year, month):
                return _code(root, year, month)
    return ""


def from_date(symbol: str, trade_date: str, trade_time: str = "") -> str:
    """The contract worked out from the trade's symbol and date ('MGCZ2026'), or ''."""
    root = root_of(symbol)
    day = cme_trade_date(trade_date, trade_time)
    return front_month(root, day) if root and day else ""


# ---- all together ----------------------------------------------------------------------------------------

def resolve(symbol: str, trade_date: str, trade_time: str = "", fills=()) -> tuple[str, str]:
    """(contract, where it came from): ('MGCG2027', 'fills'), ('MGCZ2026', 'date') or ('', '') when it can't be
    worked out (not a futures symbol, no roll rule, no date)."""
    try:
        year = int((trade_date or "")[:4])
    except ValueError:
        year = date.today().year
    c = from_fills(fills, year)
    if c:
        return c, "fills"
    c = from_date(symbol, trade_date, trade_time)
    return (c, "date") if c else ("", "")
