"""The fill review's engine: turns the filled orders read from your Orders screenshots into trade details.

orders_shot.py reads TradingView's Orders panel from a picture and gives the cells exactly as they show,
e.g.  {"symbol": "MNQZ2026", "side": "Buy", "qty": "2",
"price": "29,875.25", "time": "2026-11-12 09:31:05"}. Everything from there happens here, with no UI:

  1. parse_payload   cells -> Fill objects (numbers, buy/sell, and the time converted to the journal's time zone)
  2. round_trips     fills -> positions per exact contract: from flat, to flat again (a reversal is split into
                     two); a position the fills shown can't prove whole says why
  3. propose         each position -> the journal trade it belongs to, or "please confirm" when that's unclear
     validate        why a position must not become a NEW trade (unknown time zone, unreadable rows, cut-off table)
     latest_position the one position that is set to "Create a new trade" by itself: the latest, when it is whole (as an
                     open trade while you are still in it)
  4. recover         looks further for a stop loss or take profit the orders don't give, and cross-checks it
     field_changes   what it would fill in on that trade, and what you've already typed that differs
  5. apply           writes the chosen fields (and works out RR / P&L the way the trade editor does)

Rules it keeps: it never picks between two possible trades for you, and it never replaces something you typed
unless you tick it (fill_review_view.FillReviewDialog shows all of this before anything is written).
"""
from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Callable
from copy import copy
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from itertools import accumulate, combinations, groupby
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import closing
import contracts
import home_zone
import recovery
import tracking
import trade_exits
from config import (
    CONTRACT_SPECS, EXIT_OUTCOMES, FILL_AMBIGUOUS_MINUTES, FILL_CLEAR_MINUTES, FILL_NEAR_MINUTES, FILL_POINT_VALUES,
    direction, fmt_clock, fmt_num, money, outcome_pnl, risk_reward,
)
from contracts import journal_root, same_market, symbol_contract, symbol_root
from positions import EPS, Position, average, walk

MAX_FILLS = 2000  # more than any panel shows; rows past this aren't read, and nothing is created from that screenshot
# A fill this far past the moment of the screenshot is "in the future". The fill times are the broker's and the moment of
# the screenshot is this PC's clock, which can be minutes out; a wrong chart time zone is out by half an hour or more.
FUTURE_SLACK = timedelta(minutes=20)


# ---- 1. reading the message -----------------------------------------------------------------------------

def order_number(order_id: str) -> int | None:
    """An order number as a number. They rise in the order the orders were PLACED, which says nothing about the order
    they filled in."""
    return int(order_id) if order_id.isascii() and order_id.isdigit() else None


@dataclass
class Fill:
    symbol: str  # as TradingView shows it, e.g. "MNQZ2026"
    root: str  # the contract without month/year/exchange, e.g. "MNQ" — what's matched against the journal
    side: str  # "buy" / "sell"
    qty: float
    price: float
    at: datetime  # the journal's wall-clock time, to the second (naive)
    order_id: str = ""
    raw_time: str = ""  # the time text exactly as TradingView showed it
    key: str = ""  # unique per fill, so the same fill is never read twice (set by parse_payload)
    table: str = ""  # which of the panel's tables the row was in
    # The row's place in time order within its table (set by parse_payload, see _time_ranks); None when that can't be
    # told. Only used to put two fills that show the same time in order.
    rank: int | None = None
    # `at` is when the order was last changed, not when it filled: it filled in part, then was cancelled or is still
    # working. It filled then or earlier.
    part_filled: bool = False
    # `at` may be when the LAST of several pieces filled (set by round_trips, see _filled_in_pieces): a limit order for
    # more than one contract, and something placed after it filled before that time, so its first pieces can have
    # filled before that.
    pieces: bool = field(default=False, compare=False)
    # The quantity of the row it was read from, which both halves of a reversal keep (see whole_owner).
    row_qty: float = field(default=0.0, compare=False)
    # Whether it opens its position (True) or closes it (False); set by round_trips, None before that.
    opens: bool | None = field(default=None, compare=False)

    @property
    def signed_qty(self) -> float:
        return self.qty if self.side == "buy" else -self.qty

    @property
    def time_unsure(self) -> bool:
        """It filled at `at` or earlier: `at` is when its order last changed (part_filled), or when its last piece
        filled (pieces)."""
        return self.part_filled or self.pieces

    @property
    def contract(self) -> str:
        """The exact contract, month included, written one way ('MGCZ6' -> 'MGCZ2026'): what fills are grouped
        into positions by. A symbol with no month ('MGC', 'MGC1!') gives just the root."""
        return symbol_contract(self.symbol, self.root, self.at.year)

    @property
    def order_number(self) -> int | None:
        return order_number(self.order_id)

    def describe(self) -> str:
        return f"{self.side.title()} {fmt_num(self.qty)} @ {fmt_num(self.price)}  {fmt_clock(self.at)}"


def moment(at: datetime, seconds: bool = True, year: bool = False) -> str:
    """'3 Dec 10:00:05 am': a date and time the way it is shown to you."""
    return f"{at.day} {at:%b{' %Y,' if year else ''}} {fmt_clock(at, seconds)}"


_TIME = r"(\d{1,2}):(\d{2})(?::(\d{2}))?(?:[.,]\d+)?\s*([ap]\.?m\.?)?"
_DATE_FORMATS = [  # (regex, how its groups map to year / month / day)
    (re.compile(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})"), "ymd"),
    (re.compile(r"(\d{1,2})[/.](\d{1,2})[/.](\d{2,4})"), "slash"),
    (re.compile(r"([A-Za-z]{3,9})\.?\s+(\d{1,2}),?\s+(\d{4})"), "mdy-name"),
    (re.compile(r"(\d{1,2})\s+([A-Za-z]{3,9})\.?,?\s+(\d{4})"), "dmy-name"),
]
_YEARLESS = [  # a day and a month with no year: "2 Dec", "Dec 2"
    (re.compile(r"(\d{1,2})\s+([A-Za-z]{3,9})\.?"), "dm"),
    (re.compile(r"([A-Za-z]{3,9})\.?\s+(\d{1,2})"), "md"),
]
NO_DATE, NO_YEAR = "no date", "no year"  # what parse_time_text had to assume


# The shapes TradingView shows a number in: 4100.5, 29,875.25 or 29 875.25 (thousands in groups of three), with a
# leading + or - (or the typographic minus). The whole cell has to be the number.
_GROUP_GAPS = " \u00a0\u202f\u2009"
_NUMBER = re.compile(rf"[+-]?(?:\d{{1,3}}(?:,\d{{3}})+|\d{{1,3}}(?:[{_GROUP_GAPS}]\d{{3}})+|\d+)(?:\.\d+)?")


def parse_number(text) -> float | None:
    """'29,875.25' / '4100.5' / '2' / '−1' -> float. Anything else is None, never the first number found in it:
    '29.875,25' (comma as the decimal point) must not become 29.87525, nor '4,100.5 USD' 4100.5."""
    if isinstance(text, bool):
        return None
    if isinstance(text, (int, float)):
        return float(text) if math.isfinite(text) else None
    t = str(text or "").strip().replace("−", "-")
    if not _NUMBER.fullmatch(t):
        return None
    return float(re.sub(rf"[,{_GROUP_GAPS}]", "", t))


def parse_quantity(text) -> float | None:
    """A quantity cell: a plain number, or 'filled/total' such as '2/2' (the filled part: the first number)."""
    if isinstance(text, str) and text.count("/") == 1:
        filled, total = (parse_number(part) for part in text.split("/"))
        return filled if total is not None else None
    return parse_number(text)


def parse_side(text) -> str | None:
    t = str(text or "").strip().lower()
    if re.search(r"\bbuy\b|\blong\b|^b$|bought", t):
        return "buy"
    if re.search(r"\bsell\b|\bshort\b|^s$|sold", t):
        return "sell"
    return None


def _beside_time(text) -> tuple[str, re.Match | None]:
    """(the cell on one line, where its time of day is)."""
    t = " ".join(str(text or "").split())
    return t, re.search(_TIME, t, re.I)


def slash_date(text) -> tuple[int, int, int] | None:
    """The two numbers and the year of a date written like 03/12/2026, in the order shown, or None for a cell
    whose date is written any other way."""
    t, tm = _beside_time(text)
    if not tm:
        return None
    rest = t[:tm.start()] + " " + t[tm.end():]
    for rx, kind in _DATE_FORMATS:
        m = rx.search(rest)
        if m:
            if kind != "slash":
                return None
            year = int(m.group(3))
            return int(m.group(1)), int(m.group(2)), year + (2000 if year < 100 else 0)
    return None


def _slash_day(parts: tuple[int, int, int], month_first: bool) -> date | None:
    x, y, year = parts
    try:
        return date(year, x, y) if month_first else date(year, y, x)
    except ValueError:
        return None


def slash_order(texts: list, today: date, month_first: bool) -> tuple[bool, str]:
    """Whether the dates of one screenshot written like 03/12/2026 have the month first -> (month first, why that isn't
    settled, or ""). `month_first` is what the browser's language says, which TradingView's own date setting
    needn't follow, so the dates themselves are asked first: a number above 12 can only be the day, and a reading
    that puts a fill after `today` is out. When both readings are possible, the browser's language is taken if it
    also gives the more recent dates (the table is of your latest orders); when it gives older ones the order
    isn't settled: the more recent reading is used to match trades you already have, and the caller creates no
    new trade from such a date."""
    dates = [p for p in (slash_date(t) for t in texts) if p]
    day_first, month_1st = any(x > 12 for x, _y, _ in dates), any(y > 12 for _x, y, _ in dates)
    if day_first != month_1st:
        return month_1st, ""
    two_ways = [p for p in dates if p[0] != p[1] and p[0] <= 12 and p[1] <= 12]
    if not two_ways:
        return month_first, ""
    shown = f"{two_ways[0][0]:02d}/{two_ways[0][1]:02d}/{two_ways[0][2]}"
    if day_first:  # both: the rows don't agree with each other
        return month_first, (f"The dates in the Orders table are written in two different orders, so a date like "
                             f"{shown} can be read two ways")
    newest = {}
    for way in (True, False):
        days = [_slash_day(p, way) for p in two_ways]
        if all(d is not None and d <= today + timedelta(days=1) for d in days):
            newest[way] = max(days)
    if len(newest) == 1:
        return next(iter(newest)), ""
    if not newest or newest[month_first] >= newest[not month_first]:
        return month_first, ""
    a, b = (_slash_day(two_ways[0], way) for way in (False, True))
    return not month_first, (f"The date {shown} can be read two ways ({a:%d %b %Y} or {b:%d %b %Y}) and nothing in "
                             "the table settles which. Set TradingView's date format to one that names the month "
                             "or starts with the year, then take the screenshot again")


def parse_time_text(text: str, today: date, month_first: bool) -> tuple[datetime, bool, str] | None:
    """A TradingView date/time cell -> (naive datetime, had seconds, what was assumed), or None if it can't be read.
    Assumed is "" for a full date; NO_DATE when the cell is a time alone (taken as `today`); NO_YEAR for a day and
    month alone (taken as the latest such day up to `today`). The caller says so and creates no trade from either.
    Any other text beside the time is not a date this can read: None, never "today".
    Day/month order for 01/02/2026 is `month_first` (see slash_order)."""
    t, tm = _beside_time(text)
    if not tm:
        return None
    h, mi = int(tm.group(1)), int(tm.group(2))
    s = int(tm.group(3)) if tm.group(3) else 0
    ampm = (tm.group(4) or "").replace(".", "").lower()
    if ampm:
        if not 1 <= h <= 12:
            return None
        h = h % 12 + (12 if ampm == "pm" else 0)
    day, assumed = None, ""
    rest = t[:tm.start()] + " " + t[tm.end():]
    for rx, kind in _DATE_FORMATS:
        m = rx.search(rest)
        if not m:
            continue
        a, b, c = m.groups()
        try:
            if kind == "ymd":
                day = date(int(a), int(b), int(c))
            elif kind == "slash":
                x, y, year = int(a), int(b), int(c)
                year += 2000 if year < 100 else 0
                if x > 12 or (not month_first and y <= 12):
                    day = date(year, y, x)  # day first
                else:
                    day = date(year, x, y)
            elif kind == "mdy-name":
                day = date(int(c), contracts.MONTHS[a[:3].lower()], int(b))
            else:
                day = date(int(c), contracts.MONTHS[b[:3].lower()], int(a))
        except (ValueError, KeyError):
            continue
        break
    if day is None:
        left = rest.strip(" ,.-")
        if not left:
            day, assumed = today, NO_DATE
        else:
            day, assumed = _yearless_day(left, today), NO_YEAR
            if day is None:
                return None
    try:
        return (datetime.combine(day, datetime.min.time()).replace(hour=h, minute=mi, second=s), bool(tm.group(3)),
                assumed)
    except ValueError:
        return None


def _yearless_day(text: str, today: date) -> date | None:
    """'2 Dec' / 'Dec 2' -> that day in the latest year that doesn't put it after `today`; None for anything else."""
    for rx, kind in _YEARLESS:
        m = rx.fullmatch(text)
        if not m:
            continue
        d, name = (m.group(1), m.group(2)) if kind == "dm" else (m.group(2), m.group(1))
        month = contracts.MONTHS.get(name[:3].lower())
        if month is None:
            continue
        for year in (today.year, today.year - 1):
            try:
                day = date(year, month, int(d))
            except ValueError:
                continue
            if day <= today:
                return day
    return None


@dataclass
class Order:
    """One row of the Orders table, any status (a cancelled stop still shows where the stop loss was)."""
    symbol: str
    root: str
    side: str  # "buy" / "sell"
    type_text: str  # as TradingView shows it, e.g. "Stop Loss", "Take Profit", "Limit", "Market"
    kind: str  # "stop" / "limit" / "market" / "" (unknown)
    limit: float | None
    stop: float | None
    take_profit: float | None  # the Take Profit column of a bracket order
    stop_loss: float | None  # the Stop Loss column of a bracket order
    status: str
    at: datetime | None  # its Update Time, the journal's time (naive); None if it couldn't be read
    order_id: str = ""
    contract: str = ""  # the exact contract, as Fill.contract (set by parse_payload)
    # Price cells that show something that isn't a plain number: column ("stopPrice", "limitPrice", "takeProfit",
    # "stopLoss") -> the text as shown. Such a price is None above; this is how that is told from "no price".
    unread: dict = field(default_factory=dict)
    qty: float | None = None  # how many contracts it was for, filled or not; None when the table doesn't say
    filled: float | None = None  # how many of them filled (its Filled Qty column); None when the table doesn't say
    listed: bool = True  # False: not in the table any more, this is how an earlier screenshot last saw it

    @property
    def price(self) -> float | None:
        """The price it protects at: a stop order's stop price, a limit / take profit order's limit price."""
        return self.stop if self.kind == "stop" else self.limit if self.kind == "limit" else None

    @property
    def exit_only(self) -> bool:
        """A bracket's Take Profit or Stop Loss order: it only ever closes a position, it never opens one."""
        return bool(re.search(r"take\s*profit|stop\s*loss", self.type_text, re.I))

    @property
    def working(self) -> bool:
        """Still waiting to be filled when the table was read."""
        return bool(re.search(r"working|pending", self.status, re.I))

    @property
    def cancelled(self) -> bool:
        return bool(re.search(r"cancel|expired", self.status, re.I))

    @property
    def rejected(self) -> bool:
        """It never worked, so it protected nothing. Kept because the bracket it came with can still be listed."""
        return bool(re.search(r"reject", self.status, re.I))

    def describe(self) -> str:
        when = f" at {self.at:%H:%M:%S}" if self.at else ""
        return (f"{self.side.title()} {self.type_text or self.kind} {fmt_num(self.price) if self.price else ''} "
                f"({self.status or 'no status'}{when})").replace("  ", " ")


ORDER_PRICE_CELLS = ("limitPrice", "stopPrice", "takeProfit", "stopLoss")


def _unread_prices(row: dict) -> dict:
    """The order price cells of a row that show a figure which isn't a plain number ('4,090.0 USD', '4.090,0').
    A cell with no digit in it (empty, a dash) is simply an order without that price."""
    return {name: " ".join(str(row.get(name)).split()) for name in ORDER_PRICE_CELLS
            if re.search(r"\d", str(row.get(name) or "")) and parse_number(row.get(name)) is None}


def _order_kind(type_text: str, limit, stop) -> str:
    t = type_text.lower()
    if "take profit" in t or t == "tp":
        return "limit"
    if "stop" in t or "trail" in t or t == "sl":  # Stop, Stop Loss, Stop Limit, Trailing Stop
        return "stop"
    if "limit" in t:
        return "limit"
    if "market" in t:
        return "market"
    if not t:  # no Type column: go by which price it has
        return "stop" if stop else "limit" if limit else ""
    return ""


@dataclass
class Payload:
    fills: list[Fill]
    problems: list[str]  # rows that couldn't be read, and why
    zone_note: str  # how the times were converted, for the dialog
    orders: list[Order] | None = None  # None: the message had no Orders table
    # Why no NEW trade may be created from a contract's fills (matching a trade you already have is still fine):
    # contract -> reasons in plain words; the reasons under "" hold for every contract. See validate().
    blocks: dict[str, list[str]] = field(default_factory=dict)
    # Things about the table as a whole that stop nothing but are said (see table_facts), e.g. that it wasn't said
    # whether the table had finished loading.
    warnings: list[str] = field(default_factory=list)
    read_at: datetime | None = None  # when the screenshot was made (the journal's time)
    # Whether the table listed every order, whatever its status: False when its view left some out,
    # or that it hadn't finished loading. Only then does an order that isn't there tell anything.
    every_order: bool = True


TAKE_AGAIN = "take the screenshot again with the whole Orders table showing, its column names included"


ZONE_UNKNOWN = ("The chart's time zone couldn't be read, so the fill times may be wrong. Check the journal's time "
                "zone, then take the screenshot again")


def _offset_label(minutes) -> str:
    sign = "+" if minutes >= 0 else "-"
    return f"UTC{sign}{int(abs(minutes)) // 60}" + (f":{int(abs(minutes)) % 60:02d}" if minutes % 60 else "")


def _zone_clash(payload: dict, read_at: datetime) -> str:
    """Why the fill times can't be trusted when the chart's time zone isn't this PC's, or "". The times are converted
    from the chart's zone, but the panel doesn't always use it: a chart clock has been seen reading UTC while the
    fills were listed in the PC's own time zone, and a trade was dated 11 hours out. Which of the two a panel uses
    can't be told from its text, so with the two apart no new trade is made. The PC's zone is given beside the chart's
    offset (timeZone.browser); when it isn't, a chart that isn't on the journal's time zone is reason enough, as the
    PC's zone can't be checked."""
    tz = payload.get("timeZone")
    tz = tz if isinstance(tz, dict) else {}
    minutes = tz.get("minutes")
    if tz.get("kind") != "offset" or isinstance(minutes, bool) or not isinstance(minutes, (int, float)):
        return ""
    if "browser" not in tz:
        if read_at.astimezone(home_zone.info()).utcoffset() == timedelta(minutes=minutes):
            return ""
        return (f"TradingView's chart time zone ({_offset_label(minutes)}) isn't {home_zone.label()}, and this PC's "
                "time zone isn't known, so the fill times may be hours out. Set the chart's time zone to "
                f"{home_zone.label()}, then take the screenshot again")
    try:
        pc = ZoneInfo(str(tz.get("browser") or ""))
    except (ZoneInfoNotFoundError, ValueError):
        return ""
    if read_at.astimezone(pc).utcoffset() == timedelta(minutes=minutes):
        return ""
    return (f"TradingView's chart time zone ({_offset_label(minutes)}) isn't this PC's ({tz.get('browser')}), and "
            "the Orders panel can list its times in either, so the fill times may be hours out. Set the chart's time "
            f"zone to {tz.get('browser')} (click the clock at the bottom right of the chart), then take the screenshot "
            "again")


def _zone(payload: dict, read_at: datetime) -> tuple[ZoneInfo | timezone, str, bool]:
    """The zone TradingView showed the times in -> (tzinfo, a note, whether it is known): a named zone, or the
    chart's offset from the clock at the bottom of the chart. Unknown: the times are
    taken as the journal's time so trades you already have can still be matched, but no new trade is created from them."""
    local = home_zone.info()
    tz = payload.get("timeZone")
    tz = tz if isinstance(tz, dict) else {}
    if tz.get("kind") == "iana":
        try:
            return ZoneInfo(str(tz.get("name"))), f"Times read as {tz.get('name')} time.", True
        except (ZoneInfoNotFoundError, ValueError):
            pass
    minutes = tz.get("minutes") if tz.get("kind") == "offset" else None
    if isinstance(minutes, bool) or not isinstance(minutes, (int, float)) or not abs(minutes) <= 18 * 60:
        return local, (f"Couldn't read the chart's time zone, so the times were taken as {home_zone.label()} — "
                       "check one against TradingView."), False
    local_now = read_at.astimezone(local).utcoffset()
    if local_now is not None and local_now == timedelta(minutes=minutes):
        return local, f"Chart time zone matches {home_zone.label()}: times used as shown.", True
    return timezone(timedelta(minutes=minutes)), (
        f"Chart time zone is {_offset_label(minutes)}; times converted to {home_zone.label()} with that offset (fills from before a "
        f"daylight-saving change can be an hour out — set the chart to {home_zone.label()} for exact times)."), True


def _table_order(times: list[datetime]) -> int:
    """How a table's rows are sorted, from their times top to bottom: 1 oldest first, -1 newest first, 0 when it
    can't be told (every row shows the same time, or the table isn't sorted by time)."""
    later = any(b > a for a, b in zip(times, times[1:]))
    earlier = any(b < a for a, b in zip(times, times[1:]))
    return 1 if later and not earlier else -1 if earlier and not later else 0


def _time_ranks(rows: list[tuple[int, datetime, int | None]]) -> dict[int, int]:
    """Each row's place in time order: its place in the table -> its rank, from (place, time, order number) of the
    rows. Empty when the table's order can't be relied on: it isn't sorted by time, or the rows that share a time are
    simply laid out by order number, which is the order they were placed in and not the order they filled in."""
    rows = sorted(rows, key=lambda r: r[0])
    way = _table_order([at for _place, at, _number in rows])
    steps = {b[2] > a[2] for a, b in zip(rows, rows[1:])
             if a[1] == b[1] and a[2] is not None and b[2] is not None and a[2] != b[2]}
    return {} if not way or len(steps) == 1 else {place: n * way for n, (place, _at, _number) in enumerate(rows)}


def _count(n: int, what: str) -> str:
    return f"{n:,} {what}{'s' * (n != 1)}"


# ---- 1a. what was seen of each table ---------------------------------------------------------------------------
# The message has, beside the rows: "tables" (per table its headers, which column is which, how many
# rows were rendered and every row it had to skip, with the reason), "settled" (whether rows had stopped arriving
# when the table was read) and "ordersFilter" (the Orders view that was showing, "" when the page doesn't say).
# A table that hadn't settled, or that had rows skipped, can't be taken as whole: no new trade is created from it (from
# that one contract, when the skipped row shows which it is).

TABLE_UNSETTLED = ("The Orders table was still loading when it was read (rows were still arriving), so fills may be "
                   "missing. Wait a moment, then take the screenshot again")
FACTS_UNKNOWN = ("Whether the Orders table had finished loading, or whether a row was skipped, wasn't said, so that "
                 f"couldn't be checked. To have it checked, {TAKE_AGAIN}")
SKIPS_LISTED = 3  # skipped rows whose reason is spelled out; the rest are counted


def _skipped_rows(payload: dict) -> dict[str, list[str]]:
    """Every row that was skipped, as 'row 4: why', by the symbol it shows ("" when that couldn't be read)."""
    tables = payload.get("tables")
    out: dict[str, list[str]] = {}
    for t in tables if isinstance(tables, list) else []:
        skipped = t.get("skipped") if isinstance(t, dict) else None
        for s in skipped if isinstance(skipped, list) else []:
            row, why, symbol = ((s.get("row"), s.get("why"), s.get("symbol")) if isinstance(s, dict)
                                else (None, None, None))
            where = f"row {row + 1}" if isinstance(row, int) and not isinstance(row, bool) else "a row"
            out.setdefault(symbol.strip() if isinstance(symbol, str) else "", []).append(
                f"{where}: {' '.join(str(why).split())}" if why else where)
    return out


def _left_out(skipped: list[str]) -> str:
    more = len(skipped) - SKIPS_LISTED
    return (f"{_count(len(skipped), 'row')} of the Orders table couldn't be read and "
            f"{'was' if len(skipped) == 1 else 'were'} left out, so a fill may be missing — "
            + "; ".join(skipped[:SKIPS_LISTED]) + (f"; and {more} more" if more > 0 else ""))


def _orders_view(payload: dict) -> str:
    """The view the Orders tab was on ("All", "Filled"...), "" when it isn't known."""
    shown = payload.get("ordersFilter")
    return " ".join(shown.split()) if isinstance(shown, str) else ""


def table_facts(payload: dict) -> tuple[list[str], list[str]]:
    """(why no new trade may be created from these fills, things to say that stop nothing), from what was seen of
    the tables. A message without any of it: that is said, and stops nothing."""
    tables = payload.get("tables")
    if not isinstance(tables, list) or not all(isinstance(t, dict) for t in tables):
        return [], [FACTS_UNKNOWN]
    blocking, warnings = [], []
    settled = payload.get("settled")
    if settled is False:
        blocking.append(TABLE_UNSETTLED)
    elif settled is not True:
        warnings.append(FACTS_UNKNOWN)
    skipped = _skipped_rows(payload).get("")   # one that shows its symbol only stops its own contract (parse_payload)
    if skipped:
        blocking.append(_left_out(skipped))
    shown = _orders_view(payload)
    if shown and shown.lower() != "all":
        warnings.append(f"The Orders tab was on its “{shown}” view, so orders with any other status (a cancelled "
                        "stop loss, say) weren't listed. Choose All there for the stop loss and take profit to be "
                        "read from your orders")
    columns = [t.get("columns") for t in tables]
    if any(t.get("used") is True and isinstance(c, dict) and "status" not in c for t, c in zip(tables, columns)):
        warnings.append("The Orders table shows no Status column, so a filled order was told from the others by "
                        "its fill price alone: check each position's fills below, and turn the Status column on "
                        "in TradingView's Orders table if you can")
    if tables and all(isinstance(c, dict) for c in columns) and not any("stopPrice" in c or "stopLoss" in c
                                                                        for c in columns):
        warnings.append("The Orders table shows no Stop Price or Stop Loss column, so the stop loss can't be read "
                        "from your orders")
    return blocking, warnings


def describe_tables(payload: dict) -> str:
    """One line for the log: what was seen of each table."""
    tables = payload.get("tables")
    if not isinstance(tables, list):
        return "table facts: not sent"
    said = []
    for t in tables:
        if not isinstance(t, dict):
            said.append("(not readable)")
            continue
        said.append(f"{t.get('table')}: {t.get('rows')} row(s), {t.get('fills')} fill(s), {t.get('orders')} order(s), "
                    f"{t.get('empty')} empty, cells per row {t.get('cellCounts')}, "
                    f"{'used' if t.get('used') else 'not used (' + str(t.get('note')) + ')'}, "
                    f"headers {t.get('headers')}, skipped {t.get('skipped')}")
    return (f"table facts: settled {payload.get('settled')}; Orders view {payload.get('ordersFilter') or 'not known'!r}; "
            + " | ".join(said or ["no tables"]))


# A fill whose order has one of these as its Status is the part of it that had filled.
PART_FILLED = re.compile(r"cancel|expired|working|pending|inactive", re.I)


def parse_payload(payload: dict) -> Payload:
    """The message (orders_shot.payload) -> fills in the journal's time zone. Rows that can't be read are listed in problems, and whatever
    makes a contract's fills unsafe to build a NEW trade from is in blocks: nothing is dropped without a word."""
    if not isinstance(payload, dict) or not isinstance(payload.get("fills"), list):
        raise ValueError("not a message of fills")
    rows = payload["fills"][:MAX_FILLS]
    try:
        read_at = datetime.fromisoformat(str(payload.get("readAt", "")).replace("Z", "+00:00"))
        if read_at.tzinfo is None:
            raise ValueError
    except ValueError:
        read_at = datetime.now(timezone.utc)
    shown_zone, note, zone_known = _zone(payload, read_at)
    local = home_zone.info()
    today = read_at.astimezone(shown_zone).date()
    raw_orders = payload.get("orders")
    month_first, date_doubt = slash_order(
        [r.get("time") for r in rows + (raw_orders[:MAX_FILLS] if isinstance(raw_orders, list) else [])
         if isinstance(r, dict)], today, str(payload.get("locale", "")).lower() in ("en-us", "en_us", "en"))
    latest_possible = read_at.astimezone(local).replace(tzinfo=None) + FUTURE_SLACK

    def in_journal_time(at: datetime) -> datetime:
        return at if shown_zone is local else at.replace(tzinfo=shown_zone).astimezone(local).replace(tzinfo=None)

    fills, problems, seen = [], [], {}
    blocks: dict[str, list[str]] = {}

    def block(contract: str, why: str):
        if why not in blocks.setdefault(contract, []):
            blocks[contract].append(why)

    clash = ""
    if not zone_known:
        block("", ZONE_UNKNOWN)
    elif clash := _zone_clash(payload, read_at):
        block("", clash)
    table_blocks, warnings = table_facts(payload)
    for why in table_blocks:
        block("", why)
    for symbol, skipped in _skipped_rows(payload).items():
        if symbol:
            block(symbol_contract(symbol, symbol_root(symbol, today.year), today.year), _left_out(skipped))
    extra = len(payload["fills"]) - len(rows)
    if extra > 0:
        why = (f"There were {len(payload['fills']):,} rows; only the first {MAX_FILLS:,} were read, so fills "
               "may be missing")
        problems.append(why)
        block("", why)
    seen_in: dict[str, set[str]] = {}  # fill -> the panel tables it has been seen in
    by_table: dict[str, list[tuple[Fill, object]]] = {}  # every readable row of each table, with its "row" as sent
    not_rows = 0
    for i, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            not_rows += 1
            continue
        what = f"Row {i} ({' · '.join(str(row.get(k, '')) for k in ('symbol', 'side', 'qty', 'price', 'time'))})"
        side, qty, price = parse_side(row.get("side")), parse_quantity(row.get("qty")), parse_number(row.get("price"))
        when = parse_time_text(row.get("time", ""), today, month_first)
        symbol = str(row.get("symbol", "") or "").strip()
        year = when[0].year if when else today.year
        root = symbol_root(symbol, year)
        contract = symbol_contract(symbol, root, year) if symbol else ""
        unread = (f"A {contract} row couldn't be read, so a fill may be missing from these trades" if contract else
                  "A row with no symbol couldn't be read, so a fill may be missing from any of these trades")
        missing = [name for name, v in (("symbol", symbol or None), ("buy/sell", side), ("quantity", qty),
                                        ("price", price), ("time", when)) if v is None]
        if missing:
            problems.append(f"{what}: couldn't read the {', '.join(missing)}")
            block(contract, unread)
            continue
        if qty <= 0 or price <= 0:
            not_positive = " and ".join(name for name, v in (("quantity", qty), ("price", price)) if v <= 0)
            problems.append(f"{what}: the {not_positive} must be above zero")
            block(contract, unread)
            continue
        at, had_seconds, assumed = when
        at = in_journal_time(at)
        if not had_seconds:
            problems.append(f"{what}: TradingView showed no seconds for this fill (used :00)")
        if assumed == NO_DATE:
            problems.append(f"{what}: TradingView showed a time with no date (today's date was assumed)")
            block(contract, f"A {contract} fill shows a time with no date, so its day isn't known")
        elif assumed == NO_YEAR:
            problems.append(f"{what}: TradingView showed a date with no year ({at.year} was assumed)")
            block(contract, f"A {contract} fill shows a date with no year, so its day isn't known")
        shown_date = slash_date(row.get("time", "")) if date_doubt else None
        if shown_date and shown_date[0] != shown_date[1] and max(shown_date[:2]) <= 12:
            problems.append(f"{what}: {date_doubt[0].lower()}{date_doubt[1:]}")
            block(contract, date_doubt)
        if at > latest_possible:
            problems.append(f"{what}: this fill is dated in the future ({moment(at, False, True)})")
        if at > latest_possible and not clash:   # a clash of time zones already says why, once
            block(contract, f"A {contract} fill is dated in the future ({moment(at, False, True)}): check the "
                            "chart's time zone is this PC's, and this PC's clock")
        table = str(row.get("table", "") or "")
        f = Fill(symbol=symbol, root=root, side=side, qty=qty, price=price, at=at,
                 order_id=str(row.get("orderId", "") or "").strip(), raw_time=str(row.get("time", "")), table=table,
                 part_filled=bool(PART_FILLED.search(str(row.get("status", "") or ""))), row_qty=qty)
        if f.part_filled:
            problems.append(f"{what}: only part of this order filled, and TradingView shows when the order was last "
                            "changed or cancelled, so it may have filled earlier than the time used")
        by_table.setdefault(table, []).append((f, row.get("row")))
        base = "|".join((f.root, f.side, fmt_num(f.qty), fmt_num(f.price), f.at.isoformat(), f.order_id))
        if f.order_id and base in seen_in and table not in seen_in[base]:
            continue  # the same order shown again in another table (e.g. on the Orders and History tabs)
        # The same row twice in ONE table is two real fills (an order filled in two identical pieces): keep both.
        seen_in.setdefault(base, set()).add(table)
        # The order number identifies the fill whatever time zone the chart shows it in. Two identical fills stay two.
        name = "|".join((f.root, f.side, fmt_num(f.qty), fmt_num(f.price), "order:" + f.order_id)) if f.order_id else base
        seen[name] = seen.get(name, 0) + 1
        f.key = f"{name}#{seen[name]}"
        fills.append(f)
    if not_rows:
        why = f"{_count(not_rows, 'row')} didn't arrive as table rows and couldn't be read, so fills may be missing"
        problems.append(why)
        block("", why)
    is_place = lambda i: isinstance(i, int) and not isinstance(i, bool)
    others: dict[str, dict[int, tuple[datetime, int | None]]] = {}  # the same tables' other rows, whatever their status
    for row in raw_orders[:MAX_FILLS] if isinstance(raw_orders, list) else []:
        when = parse_time_text(row.get("time", ""), today, month_first) if isinstance(row, dict) else None
        if when and is_place(row.get("row")):
            others.setdefault(str(row.get("table", "") or ""), {})[row["row"]] = (
                in_journal_time(when[0]), order_number(str(row.get("orderId", "") or "").strip()))
    for table, table_rows in by_table.items():
        # Where each row sits in its table: the index it was read at, else the order
        # the rows were sent in, which is top to bottom (and then the table's other rows can't be placed among them).
        places = [place for _f, place in table_rows]
        known = len(set(places)) == len(places) and all(is_place(i) for i in places)
        if not known:
            table_rows = [(f, n) for n, (f, _place) in enumerate(table_rows)]
        rows_at = dict(others.get(table, {})) if known else {}
        rows_at.update({place: (f.at, f.order_number) for f, place in table_rows})
        ranks = _time_ranks([(place, at, number) for place, (at, number) in rows_at.items()])
        for f, place in table_rows:
            f.rank = ranks.get(place)
    fills = _drop_cross_tab_duplicates(fills)
    fills.sort(key=lambda f: f.at)

    orders = None
    if isinstance(raw_orders, list):
        orders = []
        unreadable = untimed = undated = 0
        bad_prices: list[str] = []  # one per order row with a price that couldn't be read: the text as shown
        for row in raw_orders[:MAX_FILLS]:
            if not isinstance(row, dict):
                unreadable += 1
                continue
            side, symbol = parse_side(row.get("side")), str(row.get("symbol", "") or "").strip()
            status = str(row.get("status", "") or "").strip()
            rejected = bool(re.search(r"reject", status, re.I))  # it never protected anything: nothing to say of it
            if not side or not symbol:
                unreadable += not rejected
                continue
            when = parse_time_text(row.get("time", ""), today, month_first) if row.get("time") else None
            at = when[0] if when else None
            if at is None:
                untimed += not rejected
            else:
                at = in_journal_time(at)
            undated += bool(when and when[2] and not rejected)
            positive = lambda v: v if v and v > 0 else None
            limit, stop = positive(parse_number(row.get("limitPrice"))), positive(parse_number(row.get("stopPrice")))
            type_text = str(row.get("type", "") or "").strip()
            year = at.year if at else today.year
            root = symbol_root(symbol, year)
            unread = _unread_prices(row)
            bad_prices += [] if rejected else list(unread.values())[:1]
            orders.append(Order(symbol, root, side, type_text, _order_kind(type_text, limit, stop),
                                limit, stop, positive(parse_number(row.get("takeProfit"))),
                                positive(parse_number(row.get("stopLoss"))), status, at,
                                str(row.get("orderId", "") or "").strip(),
                                symbol_contract(symbol, root, year), unread,
                                positive(parse_number(str(row.get("qty") or "").split("/")[-1])),
                                parse_quantity(row.get("filledQty"))))
        # Orders are only used to find a stop loss / take profit, so these are said, but don't stop a trade.
        if len(raw_orders) > MAX_FILLS:
            problems.append(f"There were {len(raw_orders):,} order rows; only the first {MAX_FILLS:,} were "
                            "looked at for a stop loss or take profit")
        if unreadable:
            problems.append(f"{_count(unreadable, 'order row')} had no readable buy/sell or symbol, so couldn't be "
                            "used to find a stop loss or take profit")
        if untimed:
            problems.append(f"{_count(untimed, 'order row')} had no readable time, so couldn't be tied to a "
                            "position to find its stop loss or take profit")
        if undated:
            problems.append(f"{_count(undated, 'order row')} showed a time without a full date (the latest such day "
                            "was assumed), so a stop loss or take profit may be tied to the wrong position")
        if bad_prices:
            problems.append(f"{_count(len(bad_prices), 'order row')} had a price that couldn't be read "
                            f"(“{bad_prices[0]}”), so a stop loss or take profit may be missing")
    if zone_known and shown_zone is local and payload["timeZone"]["kind"] == "offset":   # only today's offset is known
        offset = read_at.astimezone(local).utcoffset()
        if any(f.at.replace(tzinfo=local).utcoffset() != offset for f in fills):
            note += (f" Some of these fills are from before the clocks changed: if the chart isn't set to "
                     f"{home_zone.label()}, they are an hour out.")
    return Payload(fills, problems, note, orders, blocks, warnings,
                   read_at.astimezone(local).replace(tzinfo=None),
                   _orders_view(payload).lower() in ("", "all") and payload.get("settled") is not False)


def _drop_cross_tab_duplicates(fills: list[Fill]) -> list[Fill]:
    """The Orders > Filled tab and the History tab can show the same fill, one with an order id and one without.
    Keep the one with the id."""
    with_id = {(f.root, f.side, f.qty, f.price, f.at) for f in fills if f.order_id}
    return [f for f in fills if f.order_id or (f.root, f.side, f.qty, f.price, f.at) not in with_id]


# ---- 2. positions from flat to flat ---------------------------------------------------------------------

@dataclass
class Held:
    """A trade of the journal as a screenshot goes on from it: the fills it has so far."""
    trade_id: int
    fills: list[Fill]            # oldest first
    on_trade: Callable           # (a fill) -> the trade it is on already, or None
    trade: object = None         # the db.Trade while its fills don't end flat: it is open, or you closed it by hand
    orders: frozenset = frozenset()   # the numbers of the stops and targets that screenshots saw protect it
    follows: bool = False        # it is open, or still has the result its fills gave it when only part of it had closed
    from_pairs: bool = False     # all from a file that lists closed pairs only, in the account screenshots save to

    @property
    def last_at(self) -> datetime:
        return max(f.at for f in self.fills)


@dataclass
class Known:
    """What the journal knows from before a screenshot, by contract (see known_positions)."""
    held: dict[str, list[Held]] = field(default_factory=dict)   # the closed ones first, then the latest that is open
    looks: dict[str, list] = field(default_factory=dict)   # what screenshots saw open that isn't on a trade, newest first

    @property
    def still_open(self) -> dict[str, Held]:
        """The latest open trade of each contract."""
        return {contract: one for contract, several in self.held.items() for one in reversed(several)
                if one.trade is not None and one.trade.is_open}


def _stored_fill(row) -> Fill:
    """A row of trade_fills."""
    at = datetime.fromisoformat(row["filled_at"])
    return Fill(row["symbol"], symbol_root(row["symbol"], at.year), row["side"], row["qty"], row["price"], at,
                row["order_id"], key=row["fill_key"], row_qty=row["qty"])


def stored_position(db, trade_id: int) -> Position | None:
    """The position a trade's own fills make; None when they aren't one whole position."""
    fills = [_stored_fill(r) for r in db.trade_fills(trade_id)]
    if {f.at for f in fills if f.side == "buy"} & {f.at for f in fills if f.side == "sell"}:
        return None   # nothing says which came first
    found = walk(fills)
    return found[0] if len(found) == 1 and found[0].complete else None


def exits_of(db, t) -> tracking.Track | None:
    """What the fills kept with a closed trade say of its exits; None when they don't show the whole of it. The fills of
    a trade read before orders were tracked don't say what closed each."""
    if t.id is None or t.is_open:
        return None
    track = db.track(t.id)
    if track is not None and track.exits:
        whole = abs(sum(r["qty"] for r in db.trade_fills(t.id)) - 2 * sum(x.qty for x in track.exits)) <= EPS
        return track if whole else None
    p = stored_position(db, t.id)
    return None if p is None else tracking.track(p, (), unclear="the orders weren’t kept")


def known_positions(db) -> Known:
    """The trades of the journal that have fills. The panel names no account, so a contract is taken to have one open
    position at most: a fill belongs to the latest one it can."""
    in_journal, order_links = journal_links(db)
    out = Known()
    stored: dict[int, list[Fill]] = {}
    for r in db.conn.execute("SELECT * FROM trade_fills ORDER BY filled_at, id"):
        stored.setdefault(r["trade_id"], []).append(_stored_fill(r))
    trades = {t.id: t for t in db.read_open()}
    account = db.sticky_account_id()
    here = {r[0] for r in db.conn.execute("SELECT id FROM trades WHERE account_id = ?", (account,))}
    latest: dict[str, datetime] = {}
    for trade_id, fills in stored.items():
        contract = fills[0].contract
        latest[contract] = max(fills[-1].at, latest.get(contract, datetime.min))
        held = Held(trade_id, fills, lambda f: fill_owner(f, in_journal, order_links),
                    from_pairs=trade_id in here and all(map(_unnumbered, fills)))
        if abs(_net(fills)) > 1e-9:
            if trade_id not in trades:
                continue
            held.trade = trades[trade_id]
            held.follows = closing.follows_fills(held.trade, db.written(trade_id))
            held.orders = frozenset(s.order_id for s in db.sightings(position_name(fills[0]))
                                    if s.order_id and s.kind != tracking.LOOK)
        out.held.setdefault(contract, []).append(held)
    for several in out.held.values():
        several.sort(key=lambda h: (h.trade is None, h.trade is not None and h.trade.is_open, h.last_at), reverse=True)
    for look in db.looks():
        if look.at and look.order_id and look.at > latest.get(look.contract, datetime.min):
            out.looks.setdefault(look.contract, []).append(look)
    return out


@dataclass
class RoundTrip(Position):
    """A position (see positions.py) as the fill review needs it. `complete` means flat again within the fills shown."""
    contract: str = ""  # the exact contract its fills were grouped by (Fill.contract); "" on one built by hand
    # Why these fills may not be the whole trade as it really happened, in plain words (set by round_trips).
    # Empty for a position that can be trusted. One with doubts is never made into a new trade.
    doubts: list[str] = field(default_factory=list)
    # Why it isn't set to "Create a new trade" by itself although it could be one (set by round_trips): something
    # in your orders that fits an open trade as well as a closed one. You can still choose to create it.
    cautions: list[str] = field(default_factory=list)
    # Something says its first fill, or an earlier position's, closed a trade that isn't listed: it may be read the
    # wrong way round.
    backwards: bool = False
    # Its own orders show it went this way: all its exits were a bracket's, or its entry came with a bracket.
    proved: bool = False
    protected: bool = False      # (still open) a working order on its closing side shows that it really is
    # The trades of the journal, saved as closed when only part of one was, that this position is the whole of.
    goes_on: list[int] = field(default_factory=list)

    @property
    def only_open(self) -> bool:
        """Still open in the fills shown, and nothing else is wrong with it."""
        return not self.complete and self.doubts == [not_flat(self.contract)]

    @property
    def whole(self) -> bool:
        """Closed, and nothing says the fills shown are only part of it."""
        return self.complete and not self.doubts

    @property
    def fills(self) -> list[Fill]:
        return sorted(self.entries + self.exits, key=lambda f: f.at)

    @property
    def entry_at(self) -> datetime:
        return self.entries[0].at

    @property
    def exit_at(self) -> datetime | None:
        return self.exits[-1].at if self.complete and self.exits else None

    @staticmethod
    def _average(fills: list[Fill]) -> float | None:
        price = average(fills)
        return None if price is None else round(price, 6)

    @property
    def entry_price(self) -> float | None:
        return self._average(self.entries)

    @property
    def exit_price(self) -> float | None:
        return self._average(self.exits) if self.complete else None


HOW_TO_SHOW_ALL = "open Orders, choose All, scroll so the whole trade is listed, then take the screenshot again"
SAME_TIME = ("A buy and a sell here show the same time and nothing says which came first, so the entry and the exit "
             "can't be told apart")
STARTS_PART_WAY = ("May be incomplete: it can't be told whether the Orders table starts part-way, so the first "
                   f"fills of this trade may be missing. To check, {HOW_TO_SHOW_ALL}. If the whole table is already "
                   "showing, this clears once the trade that is open now has closed: take the screenshot again then")
# Said on the card of a position that is simply still open (see plainly_open): nothing is wrong, so it isn't a warning.
PROVED_OPEN = ("Still open: your stop or target is working. A screenshot taken after it closes fills in its exits and "
               "result.")
ASK_OPEN = ("Are you still in this trade? No working stop or target shows it. If you are, choose “Create as open”: "
            "a screenshot taken after it closes fills in its exits. If it has closed, the Orders table is cut off: "
            f"{HOW_TO_SHOW_ALL}.")
NOT_PROTECTED = ("These fills go on from a trade your journal has as closed, but no working stop or target shows that "
                 "you are still in it. Pick it only if you are")
MAY_HAVE_CLOSED = ("These fills may not be of the trade that is open in your journal: the rows listed start after it "
                   "was last seen, and it may have closed in between. Pick it only if it is that trade. If it isn’t, "
                   f"{HOW_TO_SHOW_ALL}, or close that trade by hand first")
STILL_WORKING = ("The fills shown close this trade, but its own stop or target is still working, so one that added to "
                 "it may be missing. Pick it only if you are out of the whole trade")
AFTER_UNSURE = ("What came just before this may not be the trade that is open in your journal, so this may be read "
                "wrongly too: settle that one first, then take the screenshot again")
PART_GONE = ("A later trade started from flat, so this one has ended, but some of its fills aren't listed: "
             f"{HOW_TO_SHOW_ALL}")
TOO_BIG = ("The order that closed this trade was for more than the fills shown opened, so a fill of it is missing: "
           f"{HOW_TO_SHOW_ALL}")
TOO_SMALL = ("Your working stop or target is for more contracts than the fills shown leave open, so an older fill may "
             f"be missing: {HOW_TO_SHOW_ALL}")
TOO_MANY = ("Your working stop or target is for fewer contracts than the fills shown leave open, so part of them may "
            f"be of an older trade. If they are all of this one, choose it. If not, {HOW_TO_SHOW_ALL}")
SIZE_UNSURE = ("How many contracts this is isn't certain: part of the order that opened it is taken to have closed the "
               "position before it, and that one may not be read right")


def not_flat(contract: str) -> str:
    return (f"{contract} doesn't end flat in the fills shown. Either this trade is still open, or the Orders table "
            f"is cut off and older fills are missing. If the trade is closed, {HOW_TO_SHOW_ALL}")


def _order_words(o: Order) -> str:
    return f"{o.side.title()} {o.type_text or o.kind or 'order'}" + (f" at {fmt_num(o.price)}" if o.price else "")


def entry_closes(o: Order) -> str:
    return (f"The first fill of this position is a {o.type_text} order, which closes a trade rather than opens one: "
            "the trade it closed started before the rows listed, so these fills may not be one whole trade. To "
            f"check, {HOW_TO_SHOW_ALL}")


def working_order(contract: str, o: Order) -> str:
    return (f"{contract} still has a working order ({_order_words(o)}). If it protects a trade that is open now, "
            "the Orders table is cut off and these fills are not that trade. Choose “Create a new trade” only if "
            "this trade really is closed")


PART_FILLED_TIME = ("An order here filled only in part or in several pieces, and TradingView shows when it was last "
                    "changed or cancelled, not when each piece filled, so the entry and the exit can't be told apart")


def exit_of_earlier(contract: str, first: Fill | None, because: str) -> str:
    """`first`: the fill it is about, or None for the first one listed."""
    which = f"The first {contract} fill listed" if first is None else f"The {contract} fill {first.describe()}"
    return (f"{which} looks like the exit of a trade that was already open ({because}). If it "
            "is, the Orders table is cut off and these fills are read the wrong way round. Choose “Create a new "
            "trade” only if this trade really happened as it is shown")


def _entry_orders(orders: list[Order]) -> dict[int, Order]:
    """The order each Take Profit / Stop Loss order came with: id() of the bracket's order -> the entry order. A bracket
    is placed with its entry, so its number follows the entry's: of the orders that can open a position, the last one
    placed before it, when that is on the other side."""
    out: dict[int, Order] = {}
    latest: dict[str, Order] = {}
    numbered = [(number, o) for o in orders if (number := order_number(o.order_id)) is not None]
    for _number, o in sorted(numbered, key=lambda x: x[0]):
        contract = o.contract or o.root
        if not o.exit_only:
            latest[contract] = o
        elif contract in latest and latest[contract].side != o.side:
            out[id(o)] = latest[contract]
    return out


class _Roles:
    """What the Orders table says about the order behind each fill."""

    def __init__(self, orders: list[Order], fills: list[Fill]):
        self.entry_of = _entry_orders(orders)
        self._orders: dict[str, list[Order]] = {}
        for o in orders:
            self._orders.setdefault(o.order_id, []).append(o)
        self._with_bracket = {id(e) for e in self.entry_of.values()}
        first: dict[int, Fill] = {}   # order -> its first fill
        for f in fills:
            first.setdefault(id(self.order(f)), f)
        # A bracket's fill -> the fill of the entry order it came with, which has to have happened first.
        self.entry_fill = {id(f): first[id(e)] for f in fills
                           if (e := self.entry_of.get(id(self.order(f)))) is not None and id(e) in first}

    def order(self, f: Fill) -> Order | None:
        return next((o for o in self._orders.get(f.order_id, ()) if o.side == f.side
                     and _same_contract(o.contract, o.root, f.contract, f.root)), None) if f.order_id else None

    def closes(self, f: Fill) -> bool:
        """It can only close a position."""
        o = self.order(f)
        return o is not None and o.exit_only

    def opens(self, f: Fill) -> bool:
        """It came with a Take Profit or Stop Loss of its own: it was placed to open a position, or add to one."""
        o = self.order(f)
        return o is not None and id(o) in self._with_bracket

    def market(self, f: Fill) -> bool:
        """It filled the moment it was placed, so for these the order numbers are the order they filled in too."""
        o = self.order(f)
        return o is not None and o.kind == "market" and f.order_number is not None and not f.time_unsure

    def broken(self, f: Fill, held: float, to_come) -> bool:
        """Whether this fill can't have happened with `held` contracts open (below zero: short) and the fills that
        `to_come` picks still to happen."""
        only_closes = held * f.signed_qty < 0 and f.qty <= abs(held) + 1e-9
        entry = self.entry_fill.get(id(f))
        return ((self.closes(f) and not only_closes) or (self.opens(f) and only_closes)
                or (entry is not None and to_come(entry)))

    def broken_in(self, fills: list[Fill], held: float = 0.0) -> list[bool]:
        """`broken` for each of these fills, in this order, starting with `held` contracts open."""
        ahead = {id(f) for f in fills}
        out = []
        for f in fills:
            ahead.discard(id(f))
            out.append(self.broken(f, held, lambda g: id(g) in ahead))
            held += f.signed_qty
        return out


def _net(fills: list[Fill]) -> float:
    return sum(f.signed_qty for f in fills)


def _told(trips: list[Position], whole: dict[int, Fill] | None = None) -> list[tuple]:
    """Each position in a form that is the same when the same fills did the same thing in it. A fill that reversed the
    position counts as closing it: which of two orders did the reversing makes no other trade. `whole`: the fill each
    piece was cut from (see _cut_in_pieces), so its pieces count as that fill. Then a position that a piece was in, or
    a fill that was cut, is told by its fills only: when the pieces filled changes how big it got on the way (a piece
    of a take profit before an add), not what it is, and the table only ever shows the size with the whole fill."""
    whole = whole or {}
    cut = {id(f) for f in whole.values()}
    seen: set[int] = set()
    out = []
    for trip in trips:
        ids = [(id(whole.get(id(f), f)), opened) for f, opened in trip.steps]
        own = frozenset((n, opened) for n, opened in ids if n not in seen)
        seen.update(n for n, _opened in ids)
        out.append((own, None if any(n in cut for n, _opened in ids) else round(trip.contracts, 9)))
    return out


MAX_READINGS = 1000  # orders the fills can have happened in that are tried; more than any real table needs


def _same_time_order(before: list[Fill], run: list[Fill], roles: _Roles) -> list[Fill] | None:
    """Buys and sells that show the same time, in the order they filled, or None when that can't be told. `before`: the
    fills before them. Market orders fill as they are placed, so in order of their numbers. The table's own order says
    it for the rest where that can be relied on (see _time_ranks), unless that has an order doing what it can't. Else
    what each order can be says it, when that leaves one thing that can have happened."""
    if all(roles.market(f) for f in run):
        return run   # sorted by order number already
    held = _net(before)

    def fits(way: list[Fill]) -> bool:
        numbers = [f.order_number for f in way if roles.market(f)]
        return numbers == sorted(numbers) and not any(roles.broken_in(way, held))

    buys, sells = ([f for f in run if f.side == side] for side in ("buy", "sell"))
    fitting = []
    if math.comb(len(run), len(buys)) <= MAX_READINGS:
        for places in combinations(range(len(run)), len(buys)):
            b, s = iter(buys), iter(sells)
            way = [next(b) if n in places else next(s) for n in range(len(run))]
            if fits(way):
                fitting.append(way)
    if len({f.table for f in run}) == 1 and all(f.rank is not None for f in run):
        listed = sorted(run, key=lambda f: f.rank)
        if not fitting or fits(listed):
            return listed
    return fitting[0] if len({tuple(_told(walk(before + way))) for way in fitting}) == 1 else None


def _orders_possible(fills: list[Fill], roles: _Roles, whole: dict[int, Fill] | None = None) -> list[list[Fill]] | None:
    """The orders these fills can have happened in, given that a part-filled one's time is when it was last changed (see
    Fill.part_filled), and an early piece of one that filled in pieces shows when the last piece filled (Fill.pieces):
    it filled then or earlier, but after any Market order with a lower number. Of those, the ones with the fewest fills
    doing what their order can't (a table that is cut off has some whatever the order). None when there are too many
    to try. `whole`: the fill each piece was cut from (see _cut_in_pieces); the pieces of one fill stay in their own
    order, as one piece of a contract is as good as another and every other order of them is the same reading again.
    A piece goes no earlier than the first fill of an order placed after its own: such a fill showing an earlier time
    is the only sign it filled in pieces (see _filled_in_pieces), and with no sign a time is taken as shown. A piece
    of a Take Profit or Stop Loss that leaves the position flat with more of it to fill counts as doing what its order
    can't: TradingView cancels those once their position is closed."""
    whole = whole or {}
    first = next(n for n, f in enumerate(fills) if f.time_unsure)
    place_of = {id(f): n for n, f in enumerate(fills)}
    # id() of a piece -> how many fills at least come before it
    earliest = {id(f): min((n for n, g in enumerate(fills[:place_of[id(f)]]) if g.order_number is not None
                            and g.order_number > f.order_number and whole.get(id(g)) is not whole[id(f)]),
                           default=place_of[id(f)])
                for f in fills if id(f) in whole and f.time_unsure}
    settled = [0, *accumulate(roles.broken_in(fills))]   # how many of the first n can't be right, with nothing moved
    fewest = settled[-1]
    found: list[tuple[int, list[Fill]]] = []
    # Newest fill first: (fills still to place, part-filled ones that happened before those placed so far, what was held
    # at that moment, the fills placed, how many of them can't be right). A part-filled one is kept with what had been
    # placed when it was set aside: putting it back at once would be the order it was in.
    todo = [(len(fills), (), _net(fills), (), 0)]
    while todo:
        n, earlier, held, after, broken = todo.pop()
        if broken > fewest or any(earliest.get(id(f), 0) > n for f, _aside in earlier):
            continue
        if n <= first and not earlier:
            order = fills[:n]
            while after:
                f, after = after
                order.append(f)
            found.append((broken + settled[n], order))
            fewest = min(fewest, broken + settled[n])
            if len(found) > MAX_READINGS:
                return None
            continue

        def place(f: Fill, left: int, others: tuple):
            if id(f) in whole and any(whole.get(id(g)) is whole[id(f)] and place_of[id(g)] > place_of[id(f)]
                                      for g, _aside in others):
                return   # a later piece of the same fill hasn't been placed yet (newest first)
            before = held - f.signed_qty
            wrong = (roles.broken(f, before, lambda g: place_of.get(id(g), -1) >= left
                                  and all(g is not o for o, _aside in others))
                     or (id(f) in whole and f.time_unsure and roles.closes(f) and abs(held) < 1e-9))
            todo.append((left, others, before, (f, after), broken + wrong))

        for i, (f, aside) in enumerate(earlier):
            if after is not aside:
                place(f, n, earlier[:i] + earlier[i + 1:])
        if n:
            f = fills[n - 1]
            if f.time_unsure and earliest.get(id(f), 0) < n - 1:
                todo.append((n - 1, earlier + ((f, after),), held, after, broken))
            if not (roles.market(f) and any(g.order_number is not None and f.order_number < g.order_number
                                            for g, _aside in earlier)):
                place(f, n - 1, earlier)
    return [order for count, order in found if count == fewest]


def _part_filled_doubts(fills: list[Fill], roles: _Roles) -> list[Fill]:
    """The fills of every position that would be another one if a part-filled order, or one that filled in pieces,
    filled earlier than its time."""
    last = max((n for n, f in enumerate(fills) if f.time_unsure), default=None)
    if last is None:
        return []
    cut, whole, cut_roles = _cut_in_pieces(fills, roles)
    possible = _orders_possible(cut, cut_roles, whole)
    if possible is None:
        return fills[:last + 1]
    trips = walk(fills)
    told = _told(trips, whole)
    certain = set(told).intersection(*(_told(walk(order), whole) for order in possible))
    return [f for trip, what in zip(trips, told) if what not in certain for f, _opened in trip.steps]


def _cut_in_pieces(fills: list[Fill], roles: _Roles) -> tuple[list[Fill], dict[int, Fill], _Roles]:
    """The fills, with each one that filled in pieces (Fill.pieces) cut into pieces of one contract -> (those fills,
    the fill each piece was cut from by id(), `roles` for them). Only the pieces before the last are marked as maybe
    earlier: the last piece filled at the time shown, as that is when the order last changed, so at least one contract
    of it stays there. Pieces of one contract stand for any sizes, as two that filled together are one of two."""
    cut: list[Fill] = []
    whole: dict[int, Fill] = {}
    first: dict[int, Fill] = {}   # id() of a fill that was cut -> its first piece
    for f in fills:
        if not f.pieces:
            cut.append(f)
            continue
        early = math.ceil(f.qty - 1e-9) - 1
        pieces = [replace(f, qty=1.0) for _n in range(early)] + [replace(f, qty=f.qty - early, pieces=False)]
        whole.update((id(piece), f) for piece in pieces)
        first[id(f)] = pieces[0]
        cut += pieces
    if not whole:
        return cut, whole, roles
    cut_roles = copy(roles)
    cut_roles.entry_fill = {id(g): first.get(id(entry), entry) for g in cut
                            if (entry := roles.entry_fill.get(id(whole.get(id(g), g)))) is not None}
    return cut, whole, cut_roles


def _filled_in_pieces(fills: list[Fill], roles: _Roles) -> None:
    """Sets Fill.pieces. The Orders table has one row per order, and its time (Update Time) is when the order last
    changed: for one that filled in pieces, when the LAST piece filled. No such row has been seen yet (the fills seen at
    a price between ticks were Stop Loss orders, which fill all at once), but a limit order for more than one contract
    can fill in pieces minutes apart when the market only just touches its price. That only matters when something else filled between the pieces, and the sign of it is a fill of an
    order placed after this one (a higher number) showing an earlier time. Only a limit order (Limit, Take Profit, Stop
    Limit) waits at its price for the rest to fill: a Market or Stop order fills all at once, so its time is taken as
    it is."""
    by_contract: dict[str, list[Fill]] = {}
    for f in fills:
        f.pieces = False
        by_contract.setdefault(f.contract, []).append(f)
    for group in by_contract.values():
        highest = None   # the highest order number of the fills that show an earlier time
        for _at, same in groupby(sorted(group, key=lambda f: f.at), key=lambda f: f.at):
            same = list(same)
            for f in same:
                o = roles.order(f)
                f.pieces = (f.qty > 1 + 1e-9 and not f.part_filled and f.order_number is not None
                            and highest is not None and highest > f.order_number and o is not None
                            and (o.kind == "limit" or "limit" in o.type_text.lower()))
            highest = max((n for n in (highest, *(f.order_number for f in same)) if n is not None), default=None)


def _in_time_order(fills: list[Fill], roles: _Roles) -> tuple[list[Fill], dict[int, str]]:
    """One contract's fills, oldest first -> (in the order they happened, the id()s of fills whose order is unknown and
    why). Buys and sells that show the same time are put in order by _same_time_order; when it can't tell, nothing is
    guessed, they are reported."""
    out, unsure = [], {}
    start = 0
    while start < len(fills):
        end = start + 1
        while end < len(fills) and fills[end].at == fills[start].at:
            end += 1
        run = fills[start:end]
        if len(run) > 1:
            if all(f.order_number is not None for f in run):
                run.sort(key=lambda f: f.order_number)  # between fills on one side it changes nothing that matters
            elif len({f.table for f in run}) == 1 and all(f.rank is not None for f in run):
                run.sort(key=lambda f: f.rank)
            if len({f.side for f in run}) > 1:
                settled = _same_time_order(out, run, roles)
                if settled is None:
                    unsure.update((id(f), SAME_TIME) for f in run)
                run = settled or run
        out += run
        start = end
    for f in _part_filled_doubts(out, roles):
        unsure.setdefault(id(f), PART_FILLED_TIME)
    return out, unsure


def _walk(contract: str, group: list[Fill], unsure: dict[int, str]) -> list[RoundTrip]:
    """One contract's fills, oldest to newest, taken as starting from flat -> its positions. The panel doesn't name the
    account. No `noise` is allowed for: fills have always been saved under keys split to the last decimal."""
    trips = walk(group, RoundTrip, noise=0.0)
    for trip in trips:
        trip.contract = contract
        trip.doubts += dict.fromkeys(unsure[id(f)] for f, _opened in trip.steps if id(f) in unsure)
        for f in trip.entries:
            f.opens = True
        for f in trip.exits:
            f.opens = False
    return trips


def _brackets_of_open_trades(orders: list[Order], contract: str, root: str, waiting, roles: _Roles,
                             filled: set[str]) -> list[Order]:
    """A contract's Take Profit / Stop Loss orders that `waiting` picks (the working ones, or the cancelled ones) and
    that tell of a position. One that came with an entry order which never filled tells of none, whenever it was
    cancelled itself. `filled`: the order numbers of the fills listed."""
    mine = [o for o in orders if _same_contract(o.contract, o.root, contract, root)]
    unfilled = [o for o in mine if not o.exit_only and (o.working or o.cancelled or o.rejected)
                and not (o.order_id and o.order_id in filled)]

    def of_unfilled_entry(o: Order) -> bool:
        numbered = order_number(o.order_id) is not None
        for e in unfilled:
            if e.side == o.side or (numbered and roles.entry_of.get(id(o)) is not e):
                continue
            if e.working or o.working:
                if e.working and (o.working or numbered):
                    return True
                continue
            late = (o.at - e.at).total_seconds() if o.at and e.at else 0.0
            # It never outlives its entry order. Without numbers, only being cancelled together ties the two.
            if late <= ORDER_LEAD_SECONDS and (numbered or late >= -ORDER_LEAD_SECONDS):
                return True
        return False
    return [o for o in mine if o.exit_only and waiting(o) and not of_unfilled_entry(o)]


def _typed_exit(t, held: Held, f: Fill) -> bool:
    """Can `f` be the exit of a trade you closed by hand? Only near the exit time you typed."""
    if not t.exit_time or f.side == held.fills[0].side:
        return False
    out = held.last_at.replace(hour=int(t.exit_time[:2]), minute=int(t.exit_time[3:5]), second=0)
    out += timedelta(days=out < held.last_at.replace(second=0))
    return abs(f.at - out) <= timedelta(minutes=FILL_CLEAR_MINUTES)


def _unnumbered(stored: Fill) -> bool:
    """A fill of a CSV file that gives no order numbers."""
    return stored.key.startswith("csv:") and not stored.order_id


def _part_of(stored: Fill, f: Fill) -> bool:
    """Is a stored fill the fill `f`, or a half or piece of its order?"""
    if _unnumbered(stored):
        return (stored.side == f.side and abs(stored.at - f.at) <= timedelta(minutes=1)
                and abs(stored.price - f.price) <= CONTRACT_SPECS.get(f.root, (0.0,))[0] + 1e-9)
    half = _half(stored.key)
    if _half(f.key) and half and half != _half(f.key):
        return False
    plain = stored.key.removesuffix(half)
    return f.key in (stored.key, plain) or (
        bool(f.order_id) and f.order_id == stored.order_id and _same_number(f, stored))


def _carry_on(group: list[Fill], held: Held, first_listed: datetime,
              orders: list[Order]) -> tuple[list[Fill], list[Fill], str, bool]:
    """A contract's fills as (those of other positions, those of the trade `held`, why the latter may not be its own,
    whether fills of it can be missing). What has left the table comes from the trade, so it is whole whatever is still
    listed. Nothing of the second: the table has nothing of it, or all there is."""
    untouched = group, [], "", False
    others, mine, new, listed = [], [], [], set()
    for f in group:
        parts = [s for s in held.fills if _part_of(s, f)]
        if not parts:
            new.append(f)
            continue
        listed |= {id(s) for s in parts}
        rest = f.qty - sum(s.qty for s in parts)
        half = _half(parts[0].key)
        if rest > 1e-9 and not _half(f.key) and (half or (held.trade is None and f.side != held.fills[0].side)):
            # The order turned the position round: the rest of it is the other trade's.
            other = "/close" if half == "/open" else "/open"
            others.append(replace(f, qty=rest, key=f.key + other))
            mine += parts
        else:
            mine.append(f)
    gone = [s for s in held.fills if id(s) not in listed]
    if held.trade is None:
        if not mine or not gone or any(_unnumbered(s) for s in gone):   # (one of those can be listed all the same)
            return untouched
        return sorted(others + new, key=lambda f: f.at), held.fills, "", False
    last = max(f.at for f in mine + gone)
    # It has been open since its first fill, so what was filled after that is its own (a cut-off table can have left
    # out a row in the middle of it). Where that fill is listed its time there counts: the clocks can have changed since.
    start = next((f.at for f in mine if f.key == held.fills[0].key), held.fills[0].at)
    later = [f for f in new if f.at > start and held.on_trade(f) is None]
    others += [f for f in new if f not in later]
    cut, why = not mine and first_listed > last, ""     # nothing from the last screenshot or before it is listed
    if not (mine or later):
        return untouched
    if cut and not any(o.order_id in held.orders and (o.working or (o.at and o.at >= later[0].at - tracking.END))
                       for o in orders):    # else its own stop or target was still there, so it was still open
        if held.follows:
            why = MAY_HAVE_CLOSED
        elif not _typed_exit(held.trade, held, later[0]):
            return untouched
    return sorted(others, key=lambda f: f.at), sorted(mine + gone + later, key=lambda f: f.at), why, cut


def _begins(held: Held, trip: RoundTrip, journal: list[Held]) -> bool:
    """Is a trade that came from a file of closed pairs the part of this position that had closed by then? It opened
    with the same fill, and all it has is in these fills, which have more that no other trade of the `journal` has."""
    root = held.fills[0].root
    if (not held.from_pairs or not _same_contract(held.fills[0].contract, root, trip.contract, trip.root)
            or not any(_part_of(s, trip.entries[0]) for s in held.fills)):
        return False
    others = [s for h in journal if h is not held for s in h.fills if _unnumbered(s)]
    wanted, more = {id(s): s.qty for s in held.fills}, False
    for f in trip.fills:
        left = f.qty
        for s in held.fills:
            if _part_of(s, f):
                used = min(wanted[id(s)], left)
                wanted[id(s)] -= used
                left -= used
        if left < f.qty and sum(s.qty for s in others if _part_of(s, f)) > max(f.row_qty - f.qty, 0.0) + 1e-9:
            return False   # (what another trade has of an order can only be the other half of it)
        more |= left > 1e-9
    return more and max(wanted.values()) <= 1e-9


def _seen_open(looks: list, first: Fill, filled: set[str]) -> str:
    """Why the first fill listed may be the exit of a position a screenshot saw open, whose entry isn't listed any more."""
    look = next((s for s in looks if s.order_id not in filled), None)
    if look is None or look.side == first.side or first.at <= look.seen_at:
        return ""
    return f"the screenshot of {moment(look.seen_at, False)} saw a {'long' if look.side == 'buy' else 'short'} one open"


def _numbered_before(o: Order, f: Fill) -> bool:
    number = order_number(o.order_id)
    return number is not None and f.order_number is not None and number < f.order_number


def _placed_before(o: Order, f: Fill) -> bool:
    if order_number(o.order_id) is not None and f.order_number is not None:
        return _numbered_before(o, f)
    return o.at is not None and o.at < f.at


def _turned(trip: RoundTrip) -> bool:
    """Did the order that opened it close the position before it as well?"""
    return trip.entries[0].key.endswith("/open")


def _covers(orders: list[Order]) -> float:
    """How many contracts working stops or targets are for, taken together."""
    return max((sum(o.qty for o in orders if o.kind == kind) for kind in {o.kind for o in orders}), default=0.0)


def _check_sizes(trips: list[RoundTrip], gap: bool, whole: bool, left: float, working: list[Order]):
    """Says so when the size of a contract's positions isn't sure. An order that closed one and opened the next did so in
    parts that are only as sure as the size of the first. `gap`: fills of the first position can be missing. `whole`: the
    fills listed start with a position. `left`, `working`: what is held now, and the working orders to close it."""
    covered = [o.qty for o in working]
    first = len(trips) - 1      # the first of those that turned into each other
    while first and _turned(trips[first]):
        first -= 1
    missing = gap and first == 0
    if any(abs(qty - left) <= 1e-9 for qty in covered):
        return
    if (gap or not whole) and 0 < _covers(working) < left - 1e-9:
        (trips[0].doubts if gap and len(trips) == 1 else trips[-1].cautions).append(TOO_MANY)
    if first < len(trips) - 1:
        if missing and TOO_BIG not in trips[0].doubts:
            trips[0].doubts.append(TOO_BIG)
        if missing or any(t.backwards for t in trips[first:-1]):
            for trip in trips[first + 1:]:
                trip.cautions.append(SIZE_UNSURE)
    elif not whole and not any(f.part_filled for f in trips[-1].fills) and any(
            o.qty > left and (first == 0 or _numbered_before(o, trips[-1].entries[0])) for o in working):
        trips[-1].cautions.append(TOO_SMALL)   # (a stop from before its entry is of something that was held then)


@dataclass
class _Part:
    """One contract's fills that are read together: those of a trade the journal has, or all the others."""
    contract: str
    fills: list[Fill]
    held: Held | None = None     # the trade they go on from
    may_not_be: str = ""         # why they may not be that trade's
    gap: bool = False            # some of them can be missing
    current: bool = True         # it runs up to now


def _check_directions(part: _Part, trips: list[RoundTrip], from_flat: bool, orders: list[Order], roles: _Roles,
                      filled: set[str], looks: list) -> None:
    """Which positions go the way they read, and which may be read the wrong way round. An exit whose entry isn't listed
    reads as a new trade, and so does everything after it, until a position whose own orders prove its direction. Only
    evidence against a position's first fill counts: without any it is taken as the entry it looks like."""
    because, about = "", None
    for n, trip in enumerate(trips):
        first = trip.entries[0]
        if part.held is not None and n == 0:
            trip.proved = True
            trip.doubts += [part.may_not_be] if part.may_not_be else []
            continue
        if part.may_not_be:
            trip.doubts.append(AFTER_UNSURE)
        trip.proved = (from_flat and n == 0) or roles.opens(first) or (
            trip.complete and all(roles.closes(f) for f in trip.exits))
        if roles.closes(first):
            trip.proved = False
            trip.doubts.append(entry_closes(roles.order(first)))
            if not trip.doubts[:-1]:   # else the order of its fills is unknown, which explains it
                because = f"it is a {roles.order(first).type_text} order, which closes a trade"
                about = first if n else None
        elif trip.proved:
            because = ""
        elif n == 0:
            over = last_activity(trip) + timedelta(seconds=ORDER_TAIL_SECONDS)
            cancelled = _brackets_of_open_trades(orders, part.contract, first.root, lambda o: o.cancelled, roles,
                                                 filled)
            left = [o for o in cancelled if o.side == first.side and o.order_id != first.order_id
                    and _placed_before(o, first) and (o.at is None or o.at <= over)]
            because = f"a {_order_words(left[0])} from before it was cancelled" if left else \
                _seen_open(looks, first, filled)
        if because:
            trip.backwards = True
            if not roles.closes(first):  # its doubt says so already
                trip.cautions.append(exit_of_earlier(part.contract, about, because))


def round_trips(fills: list[Fill], orders: list[Order] | None = None, known: Known | None = None) -> list[RoundTrip]:
    """Groups fills into positions per exact contract (MGCZ2026 and MGCG2027 are never netted together): opens
    when flat, ends when flat again. A position the fills shown can't prove whole says why in its `doubts`.
    `orders` (Payload.orders) are asked where the fills alone can't tell a whole table from a cut-off one. `known`: the
    positions that were open before this screenshot, which go on from the fills their trades have."""
    out: list[RoundTrip] = []
    by_contract: dict[str, list[Fill]] = {}
    for f in sorted(fills, key=lambda f: f.at):
        by_contract.setdefault(f.contract, []).append(f)
    table_start = min((f.at for f in fills), default=None)
    orders = orders or []
    roles = _Roles(orders, fills)
    _filled_in_pieces(fills, roles)
    filled = {f.order_id for f in fills if f.order_id}
    known = known or Known()
    # (a working order can be older than everything else that is listed)
    first_listed = min([o.at for o in orders if o.at and not o.working] + [table_start]) if fills else None
    parts: list[_Part] = []
    journal = [held for several in known.held.values() for held in several]
    ended: dict[str, datetime] = {}   # when a trade of the journal whose exit is listed left the contract flat
    for contract, group in by_contract.items():
        current = True
        for held in known.held.get(contract, ()):
            group, own, why, gap = _carry_on(group, held, first_listed, orders) if group else ([], [], "", False)
            if own:
                parts.append(_Part(contract, own, held, why, gap, current and held.trade is not None))
                if held.trade is None:
                    ended[contract] = max(held.last_at, ended.get(contract, held.last_at))
                else:
                    current = False
        if group:
            parts.append(_Part(contract, group, current=current))

    for part in parts:
        contract, held, current = part.contract, part.held, part.current
        group, unsure = _in_time_order(part.fills, roles)
        trips = _walk(contract, group, unsure)
        # The table may be cut off (old rows not listed), so the oldest fill shown needn't be an opening one and
        # every position after it may be read the wrong way round. The fills can only say whether the contract
        # ends flat; the orders say more: a Take Profit / Stop Loss order closes a trade, and a working order on
        # the closing side of an open position is its stop or target.
        from_flat = contract in ended and group[0].at >= ended[contract]
        _check_directions(part, trips, from_flat, orders, roles, filled, known.looks.get(contract, []))
        last = trips[-1]
        whole = from_flat or group[0].at > table_start    # something older is listed, so it starts where it seems to
        closing_side = _exit_side(last)
        since = last.entry_at - timedelta(seconds=ORDER_LEAD_SECONDS)
        working = [o for o in orders if current and o.working and (o.at is None or o.at >= since)
                   and _same_contract(o.contract, o.root, contract, last.root)]
        # A Take Profit / Stop Loss order protects a position that is open now, however long ago it was placed.
        protecting = _brackets_of_open_trades(orders, contract, last.root, lambda o: current and o.working, roles,
                                              filled)
        if abs(_net(group)) > 1e-9 and not current:   # a later trade started from flat, so this one has ended
            last.backwards = held is None
            for trip in trips:
                if trip is last or not trip.proved:
                    trip.doubts.append(PART_GONE)
        elif abs(_net(group)) > 1e-9:
            last.doubts.append(not_flat(contract))
            protected = any(o.side == closing_side for o in working)
            last.protected = protected and all(o.side == closing_side for o in protecting)
            if not whole and not protected:  # nothing older is listed, nothing says it is open
                for trip in trips[:-1]:
                    if not any(roles.closes(f) for f in trip.exits):
                        trip.doubts.append(STARTS_PART_WAY)
        elif held is not None and last is trips[0] and any(o.order_id in held.orders for o in working):
            last.doubts.append(STILL_WORKING)
        elif (working or protecting) and not last.doubts:
            # Flat, as far as the fills go. A table cut off while a trade is open can sum to zero as well (its
            # entry row missing): then this "closed" position never happened, and that trade's stop is working.
            last.cautions.append(working_order(contract, (working or protecting)[0]))
        for trip, after in zip(trips, trips[1:]):
            if _turned(after) and roles.closes(after.entries[0]):
                trip.doubts.append(TOO_BIG)
        if not last.complete:
            _check_sizes(trips, part.gap, whole, abs(_net(group)),
                         [o for o in working if o.side == closing_side and o.qty])
        for trip in trips:
            trip.goes_on = ([held.trade_id] if held is not None and held.follows and trip is trips[0] else
                            [h.trade_id for h in journal if _begins(h, trip, journal)])
        out += trips
    return sorted(out, key=lambda r: r.entry_at)


# ---- 3. which trade does each position belong to? ---------------------------------------------------------

CLEAR, CONFIRM, UNMATCHED, IN_JOURNAL = "clear", "confirm", "unmatched", "in journal"


@dataclass
class Proposal:
    trip: RoundTrip
    status: str  # CLEAR / CONFIRM / UNMATCHED / IN_JOURNAL
    trade_id: int | None  # the trade it will be applied to (preselected only when CLEAR, or IN_JOURNAL)
    candidates: list[int]  # trades offered in the dropdown, best first
    reasons: list[str] = field(default_factory=list)  # why it needs confirming
    linked: int | None = None  # the trade some or all of these fills already belong to (never moved off it)
    # Trades in this market on the entry day (any size, any time) that these fills could still belong to.
    same_day: list[int] = field(default_factory=list)
    # Trades typed in by hand and dated the day before or after that could be this position (see typed_another_day).
    other_day: list[int] = field(default_factory=list)
    blocked: list[str] = field(default_factory=list)  # why no NEW trade can be made from it (set by validate)
    # The reasons in `blocked` that hold for the whole screenshot, not this position alone (said once, at the top).
    shot_blocks: list[str] = field(default_factory=list)
    # Why fills of this position may be missing from this screenshot (the table still loading, a row of it left out...):
    # then they can't close or bring up to date the trade they go on (set by validate, checked again by apply).
    missing: list[str] = field(default_factory=list)
    twin: int | None = None  # a journal trade that looks like this very position (see probable_duplicate)


def _trade_dt(t) -> datetime | None:
    if not t.trade_time:
        return None
    try:
        return datetime.fromisoformat(f"{t.trade_date}T{t.trade_time}")
    except ValueError:
        return None


def _minutes_apart(t, trip: RoundTrip) -> float | None:
    at = _trade_dt(t)
    return None if at is None else abs((at - trip.entry_at.replace(second=0)).total_seconds()) / 60


def linked_trade(f: Fill, in_journal: dict[str, int]) -> int | None:
    """The trade this fill was already stored on."""
    return in_journal.get(f.key)


# A fill is also known by its order number, whatever key it was stored under: earlier versions read CSV files too, and stored
# the same order numbers under keys of their own ("csv:..."), and an order first seen partly filled gets another key once it is
# completely filled (the quantity and average price are part of the key).
ORDER_SAME_SECONDS = 600  # a short order number (1, 2, 3...) can come round again: it only counts this close in time
ORDER_LONG_DIGITS = tracking.LONG_DIGITS  # a broker's own numbers are never given out twice (Tradovate's: 12 digits)...
ORDER_LONG_HOURS = 26  # ...so they count even when a wrong time zone moved one of the two times by hours


def _half(key: str) -> str:
    """Which part of a reversal a stored key is: "/close", "/open", or "" for a whole fill."""
    return "/close" if key.endswith("/close") else "/open" if key.endswith("/open") else ""


def same_half(f, stored) -> bool:
    """Whether two fills of one order are the same half of a reversal (or neither is part of one). An order that
    reversed in pieces can be stored piece by piece, whole fills with no "/close" or "/open" in their keys, and read
    again as one row that is split in two (or the other way round): then what each fill does on its trade is
    compared, open it or close it (`opens`), and one that isn't known to do the same is another fill."""
    a, b = _half(f.key), _half(stored.key)
    if a == b or (a and b):
        return a == b
    ours = a == "/open" if a else f.opens
    theirs = b == "/open" if b else stored.opens
    return ours is not None and ours == theirs


def same_order(f: Fill, stored) -> bool:
    """Whether `stored` (a fill already on a journal trade, as journal_links gives it: trade_id, key, root,
    side, at, opens) is the order `f` came from, and the same half of a reversal."""
    return _same_number(f, stored) and same_half(f, stored)


def _same_number(f: Fill, stored) -> bool:
    """Whether `stored` is of the order `f` came from, either half. The number alone proves nothing: it must be the same
    market and side, and close enough in time for the kind of number it is."""
    if not stored.root or not same_market(f.root, stored.root) or stored.side != f.side:
        return False
    long_number = f.order_id.isascii() and f.order_id.isdigit() and len(f.order_id) >= ORDER_LONG_DIGITS
    if stored.at is None:
        return long_number
    apart = abs((stored.at - f.at).total_seconds())
    return apart <= (ORDER_LONG_HOURS * 3600 if long_number else ORDER_SAME_SECONDS)


def order_owner(f: Fill, order_links: dict) -> int | None:
    """The trade that already has this fill's order number on it, or None."""
    if not f.order_id:
        return None
    return next((stored.trade_id for stored in order_links.get(f.order_id, ()) if same_order(f, stored)), None)


def whole_owner(f: Fill, in_journal: dict[str, int], order_links: dict) -> int | None:
    """The trade that has the WHOLE order `f` is half of, or None. Fills that show the same time can be read in another
    order than when they were saved, and an order saved whole then comes back as a reversal's two halves. Both are on
    that trade already, whatever it did there. (An order saved only in part leaves the other half to be new.)"""
    half = _half(f.key)
    if not half:
        return None
    if in_journal.get(f.key[:-len(half)]):
        return in_journal[f.key[:-len(half)]]
    held: dict[int, float] = {}
    for stored in order_links.get(f.order_id, ()) if f.order_id and f.row_qty else ():
        if not _half(stored.key) and _same_number(f, stored):
            held[stored.trade_id] = held.get(stored.trade_id, 0.0) + (stored.qty or 0.0)
    return next((trade_id for trade_id, qty in held.items() if qty >= f.row_qty - 1e-9), None)


def fill_owner(f: Fill, in_journal: dict[str, int], order_links: dict) -> int | None:
    """The trade this fill is already on: by its key or its order number."""
    return linked_trade(f, in_journal) or order_owner(f, order_links) or whole_owner(f, in_journal, order_links)


@dataclass
class Linked:
    """A fill already on a journal trade (a trade_fills row), as far as duplicate spotting needs it."""
    trade_id: int
    key: str = ""
    root: str = ""
    side: str = ""
    at: datetime | None = None
    qty: float | None = None
    price: float | None = None
    opens: bool | None = field(default=None, compare=False)   # it opened its trade / closed it; None: not known


def journal_links(db) -> tuple[dict[str, int], dict[str, list]]:
    """(fill key -> trade id, order number -> the fills stored under it, as Linked) for every fill already on a
    journal trade."""
    fill_links = db.stored_fill_keys()
    order_links: dict[str, list] = {}
    for r in db.conn.execute("SELECT order_id, trade_id, fill_key, symbol, side, filled_at, qty, price "
                             "FROM trade_fills WHERE order_id != ''"):
        try:
            at = datetime.fromisoformat(r[5])
        except (TypeError, ValueError):
            at = None
        order_links.setdefault(r[0], []).append(Linked(r[1], r[2] or "", symbol_root(r[3], at.year if at else None),
                                                       r[4] or "", at, r[6], r[7]))
    by_trade: dict[int, list[Linked]] = {}
    for one in (one for stored in order_links.values() for one in stored):
        by_trade.setdefault(one.trade_id, []).append(one)
    counts = Counter(fill_links.values())
    for trade_id, fills in by_trade.items():   # a trade is opened by the side of its first fill
        if len(fills) < counts[trade_id] or any(one.at is None for one in fills):
            continue   # a fill without an order number or a time may have been the first
        start = min(one.at for one in fills)
        first = {one.side for one in fills if one.at == start}
        if len(first) == 1:
            for one in fills:
                one.opens = one.side in first
    return fill_links, order_links


def trade_words(t) -> str:
    """'3 Dec 2026, 10:00 am': how a journal trade is named in a message (trade numbers are shown nowhere else)."""
    try:
        day = date.fromisoformat(t.trade_date).strftime("%d %b %Y").lstrip("0")
    except (TypeError, ValueError):
        day = str(t.trade_date)
    at = _trade_dt(t)
    return day if at is None else f"{day}, {at.hour % 12 or 12}:{at.minute:02d} {'am' if at.hour < 12 else 'pm'}"


def probable_duplicate(trip: RoundTrip, trades: list):
    """The journal trade that is very likely this position already, wherever it came from (typed in, an
    older screenshot, a file) — or None. Same market, dated the entry day or the day either side, the same
    direction and contracts where the trade records them, and an entry price within one tick (exactly the same for
    a contract with no tick size in CONTRACT_SPECS). It never decides anything: the card asks."""
    price = trip.entry_price
    if price is None:
        return None
    day = trip.entry_at.date()
    spec = CONTRACT_SPECS.get(trip.root)
    slack = (spec[0] if spec else 0.0) + 1e-9
    found = []
    for t in trades:
        if t.entry_price is None or not same_market(journal_root(t.symbol), trip.root):
            continue
        try:
            days = abs((date.fromisoformat(t.trade_date) - day).days)
        except (TypeError, ValueError):
            continue
        side = direction(t.entry_price, t.stop_price, t.opened)
        if days > 1 or (side and side != trip.direction) or abs(t.entry_price - price) > slack:
            continue
        if t.contracts is not None and abs(t.contracts - trip.contracts) > 1e-9:
            continue
        found.append((days, abs(t.entry_price - price), t.id, t))
    return min(found, key=lambda x: x[:3])[3] if found else None


TYPED_PRICE_SLACK = 0.001  # a price typed by hand (rounded, or the planned one) is within 0.1% of the fill's


def typed_another_day(trip: RoundTrip, t, has_fills: set[int]) -> bool:
    """Whether journal trade `t` could be this position typed in with the date a day out: a trade taken after
    midnight and typed with the session's date, say. Same market, dated the day before or after the entry, no fills
    of its own (a trade that has fills is known by them), and nothing it records says otherwise: its direction,
    its contracts, its entry price (within TYPED_PRICE_SLACK), its time of day (within FILL_NEAR_MINUTES of the
    entry's). It never decides anything: the position is just not set to "Create a new trade" by itself."""
    if t.id in has_fills or not same_market(journal_root(t.symbol), trip.root):
        return False
    try:
        if abs((date.fromisoformat(t.trade_date) - trip.entry_at.date()).days) != 1:
            return False
    except (TypeError, ValueError):
        return False
    side = direction(t.entry_price, t.stop_price, t.opened)
    if (side and side != trip.direction) or (t.contracts is not None and abs(t.contracts - trip.contracts) > 1e-9):
        return False
    price = trip.entry_price
    if t.entry_price is not None and price and abs(t.entry_price - price) > price * TYPED_PRICE_SLACK:
        return False
    at = _trade_dt(t)
    if at is None:
        return True
    apart = abs((at.hour * 60 + at.minute) - (trip.entry_at.hour * 60 + trip.entry_at.minute))
    return min(apart, 24 * 60 - apart) <= FILL_NEAR_MINUTES


def _shape_reasons(trip: RoundTrip, exit_missing: str) -> list[str]:
    """Why a position's fills can't be taken at face value: what round_trips found, else that it is still open."""
    return list(trip.doubts) or ([] if trip.complete else [exit_missing])


def propose(trips: list[RoundTrip], trades: list, in_journal: dict[str, int],
            order_links: dict | None = None) -> list[Proposal]:
    """For each position: the trade it clearly belongs to, or the likely trades for you to choose from.
    `trades` are db.Trade objects; `in_journal` and `order_links` are the two halves of journal_links(db): every fill
    key, and every order number, already on a journal trade. Without `order_links` only keys are recognised."""
    proposals = []
    order_links = order_links or {}
    by_id = {t.id: t for t in trades}
    named = lambda ids: _listed([f"the trade of {trade_words(by_id[i])}" for i in ids])
    # First, whose fills are in the journal already. A trade one position of this screenshot is on can't be another
    # position's trade as well, however close in time the two are, so it is left out of what the others are offered.
    on_trade = [[fill_owner(f, in_journal, order_links) for f in trip.fills] for trip in trips]
    owned = [sorted({tid for tid in links if tid is not None and tid in by_id}) for links in on_trade]
    for n, trip in enumerate(trips):
        day = trip.entry_at.date()
        links, owners = on_trade[n], owned[n]
        elsewhere = {own[0] for m, own in enumerate(owned) if m != n and len(own) == 1} - set(owners)
        offered = [t for t in trades if t.id not in elsewhere]
        same_day = [t.id for t in offered if t.trade_date == day.isoformat()
                    and same_market(journal_root(t.symbol), trip.root)]
        # this screenshot can bring it up to date, or close it
        is_open = len(owners) == 1 and (by_id[owners[0]].is_open or owners[0] in trip.goes_on)
        if len(owners) == 1 and all(tid is not None for tid in links) and not (is_open and trip.complete):
            proposals.append(Proposal(trip, IN_JOURNAL, owners[0], [owners[0]], linked=owners[0], same_day=same_day))
            continue
        if len(owners) == 1:
            # Part of this position is on a trade already (read while it was still open, or its order numbers
            # came in with a file): it belongs there, and nowhere else.
            tid = owners[0]
            reasons = [] if is_open and trip.only_open else _shape_reasons(
                trip, "The position isn't closed in the fills shown (exit missing)")
            proposals.append(Proposal(trip, CONFIRM if reasons else CLEAR, None if reasons else tid, [tid], reasons,
                                      linked=tid, same_day=same_day))
            continue
        if len(owners) > 1:
            proposals.append(Proposal(trip, CONFIRM, None, owners, [
                f"These fills are already split between {named(owners)} — pick the one they belong to"],
                same_day=same_day))
            continue
        begun = [tid for tid in trip.goes_on if tid in by_id and tid not in elsewhere]
        if begun:   # a file made while it was still open brought it in as a closed trade: never a second one by itself
            reasons = [] if trip.only_open else _shape_reasons(trip, "")
            reasons += ([] if trip.complete or trip.protected else [NOT_PROTECTED]) + (
                [] if trip.backwards else trip.cautions)
            if len(begun) > 1:
                reasons.insert(0, f"These fills go on from more than one trade ({named(begun)}): pick the one they "
                                  "belong to")
            proposals.append(Proposal(trip, CONFIRM if reasons else CLEAR, None if reasons else begun[0], begun,
                                      reasons, same_day=same_day))
            continue
        nearby_days = {(day + timedelta(days=d)).isoformat() for d in (-1, 0, 1)}
        same = [t for t in offered if t.trade_date in nearby_days and journal_root(t.symbol) == trip.root]
        timed = sorted(((m, t) for t in same if (m := _minutes_apart(t, trip)) is not None and m <= FILL_NEAR_MINUTES),
                       key=lambda x: x[0])
        untimed = [t for t in same if not t.trade_time and t.trade_date == day.isoformat()]
        near = [t for m, t in timed if m <= FILL_CLEAR_MINUTES]
        close = [t for m, t in timed if m <= FILL_AMBIGUOUS_MINUTES]
        candidates = [t for _m, t in timed] + untimed
        reasons = []
        if not candidates:
            # nothing for this contract near this time: that day's trades in this market first, then any symbol
            others = [t for t in offered if t.trade_date in nearby_days]
            others.sort(key=lambda t: (t.id not in same_day, _minutes_apart(t, trip) is None,
                                       _minutes_apart(t, trip) or 0))
            reasons.append(f"No {trip.root} trade in the journal near {moment(trip.entry_at, False)}")
            proposals.append(Proposal(trip, UNMATCHED, None, [t.id for t in others], reasons, same_day=same_day))
            continue
        if len(close) > 1:
            reasons.append(f"{len(close)} {trip.root} trades are within {FILL_AMBIGUOUS_MINUTES} min of the first "
                           "fill — which one is it?")
        elif untimed:
            reasons.append(f"{len(untimed)} {trip.root} trade{'s' * (len(untimed) != 1)} that day "
                           f"{'have' if len(untimed) != 1 else 'has'} no entry time, so can't be told apart by time")
        elif not near:
            t = candidates[0]
            reasons.append(f"The closest {trip.root} trade's entry time is {_minutes_apart(t, trip):.0f} min "
                           "from the first fill")
        if near and len(close) == 1 and not untimed:
            t = near[0]
            side = direction(t.entry_price, t.stop_price, t.opened)
            if side and side != trip.direction:
                reasons.append(f"The journal trade is a {side}, these fills are a {trip.direction}")
            if t.trade_date != day.isoformat():
                reasons.append(f"The journal trade is dated {t.trade_date}, the fills {day.isoformat()}")
            if t.id in in_journal.values():
                reasons.append(f"That trade ({trade_words(t)}) already has fills of its own: pick it only if it is "
                               "this trade")
        reasons += _shape_reasons(trip, "The position isn't closed in the fills shown (exit missing) — or earlier "
                                        "fills are scrolled out of view")
        clear = not reasons and len(near) == 1
        proposals.append(Proposal(trip, CLEAR if clear else CONFIRM, near[0].id if clear else None,
                                  [t.id for t in candidates], reasons, same_day=same_day))
    # Two positions can't both be "clearly" the same trade.
    clear_ids = [p.trade_id for p in proposals if p.status == CLEAR]
    for p in proposals:
        if p.status == CLEAR and clear_ids.count(p.trade_id) > 1:
            p.status, p.trade_id = CONFIRM, None
            p.reasons.append("Another set of fills also points at this trade")
    # A position with no matching trade is held back ("pick it if it's this one") by that day's trades in its market
    # that could still BE this position. A trade another position of this very screenshot belongs to can't be. (A trade
    # that merely has fills from somewhere — an earlier screenshot, a file — still can: it may be this same trade.)
    taken = {p.trade_id for p in proposals if p.status in (CLEAR, IN_JOURNAL) and p.trade_id}
    taken |= {own[0] for own in owned if len(own) == 1}
    # The last safety net before a position may be set to "Create a new trade": a journal trade that looks like
    # this very position. It changes what is asked and what is preselected, never what can be chosen.
    free = [t for t in trades if t.id not in taken]
    has_fills = set(in_journal.values()) | {s.trade_id for stored in order_links.values() for s in stored}
    for p in proposals:
        twin = probable_duplicate(p.trip, free) if p.status == UNMATCHED else None
        if twin is None:
            continue
        p.status, p.twin = CONFIRM, twin.id
        p.candidates = [twin.id] + [i for i in p.candidates if i != twin.id]
        p.reasons = [f"Looks like the trade of {trade_words(twin)} already in your journal (same market, size and "
                     "entry price). Pick it if it is that trade, and choose “Create a new trade” only if this "
                     "really is another one"]
    for p in proposals:
        if p.status in (CLEAR, CONFIRM) and p.linked is None and p.trip.backwards:
            p.status, p.trade_id = CONFIRM, None  # these fills may not be what they read as: you choose
            p.reasons += p.trip.cautions
        if p.status != UNMATCHED:
            continue
        p.same_day = [i for i in p.same_day if i not in taken]
        p.other_day = [t.id for t in free if typed_another_day(p.trip, t, has_fills)]
        held = p.same_day + p.other_day
        p.candidates = held + [i for i in p.candidates if i not in held]
        if p.same_day:
            p.reasons.append(
                f"You already have {len(p.same_day)} trade{'s' * (len(p.same_day) != 1)} in this market that day "
                f"({named(p.same_day)}) that these fills could belong to: pick it if it's this one, and choose "
                "“Create a new trade” only if this really is another trade")
        if p.other_day:
            p.reasons.append(
                f"{named(p.other_day)[0].upper()}{named(p.other_day)[1:]} {'is' if len(p.other_day) == 1 else 'are'} "
                "dated a day away from these fills, in this market and with no fills of "
                f"{'its' if len(p.other_day) == 1 else 'their'} own: pick it if it is this trade typed with another "
                "date, and choose “Create a new trade” only if this really is another trade")
        p.reasons += p.trip.cautions
    return proposals


def validate(proposals: list[Proposal], parsed: Payload | None = None, trades: list = ()) -> None:
    """Sets each position's `blocked`: every reason a NEW trade must not be created from it. Applying it to a trade
    you already have stays possible (you see the fills and choose). Warnings that block nothing are in
    parsed.problems. Blocking: the position isn't provably whole (table cut off, fills at the same time in unknown
    order; one that is simply still open can be made, as an open trade), or its contract's rows can't be relied on
    (unknown time zone, a row that couldn't be read, a time with no date or year, a fill in the future).
    Those last reasons also mean fills of it may be missing (`missing`): then the trade these fills go on is not
    picked for you, and apply won't let them close or bring it up to date, as it would be saved from part of its
    fills. Filling in a trade you choose, ticking what to take, stays possible.
    `trades` are the journal's trades (db.Trade objects, open ones too): an open trade typed in by hand has no fills
    yet, but these fills would close it all the same, so it isn't picked for you either."""
    open_ids = {t.id for t in trades if t.is_open}
    for p in proposals:
        p.blocked = _blocked(p.trip, parsed)
        p.shot_blocks = list(parsed.blocks.get("", [])) if parsed is not None else []
        p.missing = _missing(p.trip, parsed)
        if p.missing and p.status in (CLEAR, CONFIRM) and (p.linked is not None or p.trip.goes_on
                                                           or p.trade_id in open_ids):
            p.status, p.trade_id = CONFIRM, None
            p.reasons += [why for why in p.missing if why not in p.reasons]


def _blocked(trip: RoundTrip, parsed: Payload | None) -> list[str]:
    why = [] if trip.only_open else _shape_reasons(
        trip, "The position isn't closed in the fills shown (exit missing)")
    return why + _missing(trip, parsed)


def _missing(trip: RoundTrip, parsed: Payload | None) -> list[str]:
    """Why this screenshot's rows of the position's contract can't be relied on (for the whole screenshot, then its own)."""
    if parsed is None:
        return []
    return parsed.blocks.get("", []) + parsed.blocks.get(trip.contract or trip.root, [])


def last_activity(trip: RoundTrip) -> datetime:
    """When this position last did something: its latest fill (the exit, once it's closed)."""
    return max(f.at for f in trip.fills)


def describe_position(trip: RoundTrip) -> str:
    return (f"{trip.contract or trip.root} {trip.direction} {fmt_num(trip.contracts)}, entered "
            f"{moment(trip.entry_at)}")


def own_blocks(p: Proposal) -> list[str]:
    """Why no new trade can be made from this position in particular (what holds for the whole screenshot left out)."""
    return [why for why in p.blocked if why not in p.shot_blocks]


def plainly_open(p: Proposal) -> bool:
    """Still open in the fills shown and nothing else is wrong with it: the everyday screenshot while in a trade."""
    return p.trip.only_open and not p.trip.cautions and not own_blocks(p)


def newest_trips(trips: list[RoundTrip]) -> list[RoundTrip]:
    """The position(s) with the most recent fill. An order that closed one and opened the other way is the newer one's."""
    newest_at = max((last_activity(t) for t in trips), default=None)
    newest = [t for t in trips if last_activity(t) == newest_at]
    turned = {f.key.removesuffix("/open") for t in newest for f in t.entries if f.key.endswith("/open")}
    return [t for t in newest
            if not any(f.key.endswith("/close") and f.key.removesuffix("/close") in turned for f in t.exits)]


def _newest(proposals: list[Proposal]) -> list[Proposal]:
    newest = {id(t) for t in newest_trips([p.trip for p in proposals])}
    return [p for p in proposals if id(p.trip) in newest]


def still_open(proposals: list[Proposal]) -> str:
    """What to say, calmly, when the latest position isn't in the journal and is simply still open; else ""."""
    newest = _newest(proposals)
    if len(newest) != 1 or newest[0].status != UNMATCHED or not plainly_open(newest[0]):
        return ""
    said = f"Your latest trade ({describe_position(newest[0].trip)}) is still open in the fills shown"
    if newest[0].trip.protected:
        return f"{said}. It is set to “Create as open”."
    return (f"{said}, but no working stop or target shows that you are still in it: see the question below. "
            "Import a new screenshot once it has closed.")


def latest_position(proposals: list[Proposal]) -> tuple[Proposal | None, str]:
    """(the ONE position the review sets to "Create a new trade" by itself, why there is none when that needs
    saying as a warning). It is the position with the most recent fill of all contracts, and only when it is
    closed (or a working order shows that it really is open), whole, nothing blocks it (call validate first), it isn't
    in the journal, no trade of that day or typed a day out could be it, and nothing in your orders fits a trade that
    is still open. What its own card or the note at the top already says (see still_open) isn't said again.
    Older positions are never set to create (see older_unmatched): you can still choose that by hand."""
    if not proposals:
        return None, ""
    newest = _newest(proposals)
    if len(newest) > 1:
        if all(p.status != UNMATCHED for p in newest):
            return None, ""
        return None, (f"No new trade is set to be created: {len(newest)} positions end at the same time "
                      f"({fmt_clock(last_activity(newest[0].trip))}), so there is no single latest trade. Choose “Create "
                      "a new trade” on the one you want.")
    p = newest[0]
    if p.status != UNMATCHED:  # already in the journal, or waiting for you to pick its trade
        return None, ""
    if plainly_open(p) and not p.trip.protected:   # still_open asks
        return None, ""
    if own_blocks(p):
        return None, (f"No new trade is set to be created, because your most recent position "
                      f"({describe_position(p.trip)}) can't be made into a trade:\n" +
                      "\n".join(f"• {why}" for why in own_blocks(p) + p.trip.cautions))
    if p.blocked or p.same_day or p.other_day or p.trip.cautions:  # the note at the top, or its card, says why
        return None, ""
    return p, ""


def turned_from(proposals: list[Proposal]) -> Proposal | None:
    """The position that was closed by the very order that opened the latest one. A flip is two trades, so it is set to be
    created too, when the latest one is and nothing speaks against it."""
    latest, _why = latest_position(proposals)
    order, half = ("", "") if latest is None else latest.trip.entries[0].key.rpartition("/")[::2]
    if half != "open":
        return None
    before = next((p for p in proposals if any(f.key == f"{order}/close" for f in p.trip.exits)), None)
    if (before is None or before.status != UNMATCHED or not before.trip.complete
            or before.blocked or before.same_day or before.other_day or before.trip.cautions):
        return None
    return before


def older_unmatched(proposals: list[Proposal]) -> list[Proposal]:
    """Positions that aren't in the journal and aren't the most recent one: listed apart and never set to create."""
    newest = {id(p) for p in (*_newest(proposals), turned_from(proposals))}
    return [p for p in proposals if p.status == UNMATCHED and id(p) not in newest]


def chart_root(title: str) -> str:
    """The contract a TradingView tab shows, from its title ("MNQ1! 27,394.25 ▲ +0.4% Unnamed" -> "MNQ"), or ""."""
    words = str(title or "").split()
    first = words[0] if words else ""
    return symbol_root(first) if re.search(r"[A-Za-z]", first) else ""


def picture_position(proposals: list[Proposal], title: str) -> tuple[Proposal | None, str]:
    """(the position the chart picture belongs to, a note when it wasn't used): the position with the most recent
    fill (the trade you just closed or opened), and only one in the contract the chart shows, when that's known."""
    if not proposals:
        return None, ""
    shown = chart_root(title)
    pool = proposals
    if shown:
        pool = [p for p in proposals if same_market(p.trip.root, shown)]
        if not pool:
            return None, (f"The chart picture shows {shown}, and none of these positions is in {shown}, so it "
                          "wasn't used.")
    return _newest(pool)[0], ""


# ---- 4. what it would change --------------------------------------------------------------------------

FILL, LEFT, SAME, DIFFERS = "fill", "left", "same", "differs"
FIELD_LABELS = {"trade_date": "Date", "trade_time": "Entry time", "exit_time": "Exit time",
                "entry_price": "Entry price", "exit_price": "Exit price", "contracts": "Contracts",
                "target_price": "Take profit", "stop_price": "Stop loss", "risk_amount": "Risk ($)",
                recovery.MORE: "Another take profit"}
SCREENSHOT = "screenshot"  # the "attach the chart picture" choice
ENDING = "ending"  # the "how it ended" choice: the partials, or the Outcome of a trade closed in one go


@dataclass
class FieldChange:
    field: str
    label: str
    old: object  # what the trade has now (None / "" when empty)
    new: object  # what the fills say
    state: str  # FILL (empty now) / LEFT (empty because you left it so) / SAME / DIFFERS (you typed something else)
    detail: str = ""  # e.g. the exact time with seconds


def _blank(t, name: str) -> str:
    return LEFT if name in t.offered else FILL


def field_changes(trip: RoundTrip, t) -> list[FieldChange]:
    """What the fills would fill in on trade `t` (an exit only once the position is closed in the fills)."""
    closed = trip.complete
    day = trip.entry_at.date().isoformat()
    wanted = [("trade_date", day, "") if t.trade_date != day else None,  # only offered when the dates differ
              ("trade_time", trip.entry_at.strftime("%H:%M"), fmt_clock(trip.entry_at)),
              ("exit_time", trip.exit_at.strftime("%H:%M"), fmt_clock(trip.exit_at)) if closed else None,
              ("entry_price", trip.entry_price, ""),
              ("exit_price", trip.exit_price, "") if closed else None,
              ("contracts", trip.contracts, "")]
    wanted = [w for w in wanted if w]
    out = []
    for name, new, detail in wanted:
        old = getattr(t, name)
        if old in (None, ""):
            state = _blank(t, name)
        elif isinstance(new, float):
            state = SAME if abs(float(old) - new) < 1e-9 else DIFFERS
        else:
            state = SAME if old == new else DIFFERS
        out.append(FieldChange(name, FIELD_LABELS[name], old, new, state, detail))
    return out


# ---- 4a. the picture that came with the fills -------------------------------------------------------------------

SHOT_KINDS = {"stop_price": tracking.STOP, "target_price": tracking.LIMIT}  # field -> the kind of order it comes from


@dataclass
class ShotRead:
    png: bytes  # the picture as sent (PNG), saved as the trade's chart image
    width: int = 0
    height: int = 0
    read: bool = False  # whether its price labels were read


# ---- 4a'. the real stop loss / take profit: the orders that protected the position ------------------------------
# The Orders table (Orders → All) lists every order with its status, cancelled ones included. While a position was
# open, an order on the other side (a Buy for a short) with a Stop Price on the losing side of the first entry is its
# stop loss; a Limit / Take Profit order on the winning side is its take profit. These are the prices you actually
# set, so they come first. The chart picture is only read for a price no order gives (see recover).
# The table shows each order's LAST price. A stop that was moved shows where it ended, so: one stop price is used
# and said to be the order's last price; several stop prices are left blank and listed, never chosen between.

ORDER_LEAD_SECONDS = 5  # an order can show a time a moment before the entry fill (a bracket placed with the entry)
ORDER_TAIL_SECONDS = 120  # ...and the bracket's other half is cancelled after the exit fill (a broker can be slow)
NO_ORDERS_SENT = f"the Orders table wasn't read — {TAKE_AGAIN}"


def _same_contract(a: str, a_root: str, b: str, b_root: str) -> bool:
    """The exact contract when both name a month (MGCZ2026 is not MGCG2027), else the same root."""
    if a and b and a != a_root and b != b_root:
        return a == b
    return a_root == b_root


def _handover(exit_at: datetime, entry_at: datetime) -> datetime:
    """Where one position's orders stop and the next one's start, between its exit and the next entry in that
    contract: the next one gets its few seconds of lead, but never more than half the gap."""
    return max(entry_at - timedelta(seconds=ORDER_LEAD_SECONDS), exit_at + (entry_at - exit_at) / 2)


def _order_window(trip: RoundTrip, trips: list[RoundTrip]) -> tuple[datetime, datetime | None]:
    """When an order can belong to `trip`: from just before its entry to two minutes after its exit (open-ended
    while the position is open), never overlapping the previous or next position in the same contract."""
    start = trip.entry_at - timedelta(seconds=ORDER_LEAD_SECONDS)
    end = trip.exit_at + timedelta(seconds=ORDER_TAIL_SECONDS) if trip.exit_at else None
    for other in trips:
        if other is trip or not _same_contract(other.contract, other.root, trip.contract, trip.root):
            continue
        if other.exit_at and other.exit_at <= trip.entry_at:
            start = max(start, _handover(other.exit_at, trip.entry_at))
        if other.entry_at > trip.entry_at:
            limit = (_handover(trip.exit_at, other.entry_at) if trip.exit_at else other.entry_at) \
                    - timedelta(milliseconds=1)
            end = limit if end is None else min(end, limit)
    return start, end


def _in_window(at: datetime, window: tuple[datetime, datetime | None]) -> bool:
    return at >= window[0] and (window[1] is None or at <= window[1])


def _apart(seconds: float) -> str:
    """75 -> '1 min 15 s'."""
    s = int(round(abs(seconds)))
    h, m, s = s // 3600, s % 3600 // 60, s % 60
    return " ".join(f"{n} {unit}" for n, unit in ((h, "h"), (m, "min"), (s, "s")) if n) or "0 s"


def _order_name(o: Order) -> str:
    return f"{o.side.title()} {o.type_text or o.kind} order at {fmt_num(o.price)}"


def _listed(parts: list[str]) -> str:
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]


def _no_order_reason(label: str, trip: RoundTrip, window: tuple[datetime, datetime | None],
                     untimed: list[Order], outside: list[Order]) -> str:
    """Why no order gave this position's stop loss / take profit: there is none at all, or there is one that can't
    be tied to the position (its time couldn't be read, or it is outside the time the position's orders are
    looked for)."""
    if not untimed and not outside:
        return (f"no {label} order for this position in the Orders table (open Orders → All so cancelled ones are "
                "listed too)")
    said = []
    if untimed:
        said.append(f"the time of {_listed(['the ' + _order_name(o) for o in untimed[:3]])}"
                    f"{f' (and {len(untimed) - 3} more)' if len(untimed) > 3 else ''} couldn't be read, so "
                    f"{'it' if len(untimed) == 1 else 'they'} can't be tied to this position")
    for o in outside[:3]:
        if o.at < window[0]:
            when = f"{_apart((trip.entry_at - o.at).total_seconds())} before this position's entry"
        else:
            when = f"{_apart((o.at - trip.exit_at).total_seconds())} after this position's exit"
        said.append(f"the {_order_name(o)} shows {fmt_clock(o.at)}, {when} — outside the time its orders are looked "
                    f"for, so it wasn't used")
    if len(outside) > 3:
        said.append(f"{len(outside) - 3} more such orders are further away")
    return f"no {label} order could be tied to this position: " + "; ".join(said)


class _NotPassed:
    """The `stop_qty` of risk_and_rr when there is no stop order to speak of (the user's own stop, a label)."""

    def __repr__(self) -> str:
        return "NOT_PASSED"


NOT_PASSED = _NotPassed()


@dataclass
class OrderRead:
    """What the Orders table says about one position's stop loss and take profit."""
    found: dict = field(default_factory=dict)  # field -> (price, where it came from)
    blank: dict = field(default_factory=dict)  # field -> why not
    notes: list = field(default_factory=list)  # said beside the prices, e.g. the other take profit orders
    # Fields the orders show were moved or placed again, so they don't show the original.
    moved: set = field(default_factory=set)
    # How many contracts the stop order(s) covered; None: not known. NOT_PASSED: the stop came from no stop order.
    stop_qty: float | None | _NotPassed = NOT_PASSED
    # Fields whose price is known to be the one at the entry: from the entry order itself, or from a screenshot that saw it.
    proved: set = field(default_factory=set)
    ended: dict = field(default_factory=dict)  # field -> what is said of an order that was moved: where it ended
    # A note that says a price is used -> (its field, what is said on a trade that has another one), see notes_on.
    unused: dict = field(default_factory=dict)
    track: tracking.Track = field(default_factory=tracking.Track)  # all that the orders show, saved with the trade


LAST_PRICE = ("that is the order's last price: if you moved the stop after the entry, this is where it ended, not "
              "where it started")


COLUMN_PRICE = ("that column shows where the order is now: if you moved it after the entry, this isn't where it "
                "started")


def _trailing(o: Order) -> bool:
    return "trail" in o.type_text.lower()


def _left_from(o: Order, earlier: RoundTrip, later: RoundTrip) -> bool:
    """Is an order timed where one position ends and the next begins left over from the earlier one? Its number says so
    when it was placed before the order that opened the next. When the position turned round, its side does too: what
    closes one can only add to the other."""
    if earlier.exit_at is None or o.side != _exit_side(earlier):
        return False
    lead, opened = timedelta(seconds=ORDER_LEAD_SECONDS), later.entries[0]
    if not max(earlier.exit_at, opened.at) - lead <= o.at <= earlier.exit_at + timedelta(seconds=ORDER_TAIL_SECONDS):
        return False
    number, next_number = order_number(o.order_id), opened.order_number
    before = None if number is None or next_number is None else number < next_number
    if earlier.direction == later.direction:
        return bool(before) and o.at <= opened.at + lead
    return before if before is not None else o.at <= earlier.exit_at + lead


def _is_of(o: Order, trip: RoundTrip, before: RoundTrip | None, after: RoundTrip | None, window,
           entry: Order | None) -> bool:
    """Does this order belong to `trip`? `before` and `after`: the positions either side of it in that contract.
    `entry`: the order its bracket came with, which may have rested a long time before it filled."""
    if entry is not None and entry.at is not None and any(
            f.order_id == entry.order_id and abs((f.at - entry.at).total_seconds()) <= ORDER_SAME_SECONDS
            for f in trip.entries):
        return True
    if o.order_id and any(f.order_id == o.order_id and f.side == o.side
                          and abs((f.at - o.at).total_seconds()) <= ORDER_SAME_SECONDS for f in trip.exits):
        return True   # it closed some of it, whatever else happened that second
    if after is not None and _left_from(o, trip, after):
        return True
    return _in_window(o.at, window) and not (before is not None and _left_from(o, before, trip))


@dataclass
class _Orders:
    """The orders of one position, and what is needed to say why another wasn't one of them."""
    mine: list[Order]  # oldest first
    market: list[Order]  # all of its contract that were ever in place
    entry_of: dict[int, Order]  # as _entry_orders
    window: tuple[datetime, datetime | None]
    stray: list[Order]  # those with a time that no position's window covers, between the positions either side


def _orders_of(trip: RoundTrip, trips: list[RoundTrip], orders: list[Order]) -> _Orders:
    same = [o for o in orders if _same_contract(o.contract, o.root, trip.contract, trip.root)]
    came_with = _entry_orders(same)
    # A rejected order never worked, and nor did the stop and take profit placed with it: TradingView cancels them.
    ours = [o for o in same if not o.rejected and not _with_rejected(o, came_with)]
    entry_of = _entry_orders(ours)
    # One with a bracket of its own was placed to open a trade the other way. It isn't a target or a stop, unless it
    # did close this one.
    openers = {id(entry_of[id(o)]) for o in ours
               if id(o) in entry_of and tracking.follows(o.order_id, entry_of[id(o)].order_id)}
    closed = {f.order_id for f in trip.exits}
    ours = [o for o in ours if o.side != _exit_side(trip) or id(o) not in openers or o.order_id in closed]
    siblings = [t for t in trips if _same_contract(t.contract, t.root, trip.contract, trip.root)]
    windows = [_order_window(t, trips) for t in siblings]
    window = _order_window(trip, trips)
    before = max((t for t in siblings if t.exit_at and t.exit_at <= trip.entry_at and t is not trip),
                 key=lambda t: t.exit_at, default=None)
    after = min((t for t in siblings if t.entry_at > trip.entry_at), key=lambda t: t.entry_at, default=None)
    mine = [o for o in ours if o.at is not None and _is_of(o, trip, before, after, window, entry_of.get(id(o)))]
    used = {id(o) for o in mine}
    stray = [o for o in ours if o.at is not None and not any(_in_window(o.at, w) for w in windows)
             and (before is None or o.at > before.exit_at) and (after is None or o.at < after.entry_at)
             and (o.at < window[0] or trip.exit_at is not None) and id(o) not in used]
    return _Orders(sorted(mine, key=lambda o: (o.at, order_number(o.order_id) or 0)), ours, entry_of, window,
                   sorted(stray, key=lambda o: o.at))


def _with_rejected(o: Order, came_with: dict[int, Order]) -> bool:
    """Is it the stop or take profit of a bracket whose entry order was rejected? `came_with`: as _entry_orders."""
    entry = came_with.get(id(o))
    return entry is not None and entry.rejected and o.cancelled and tracking.follows(o.order_id, entry.order_id)


def _exit_side(trip: RoundTrip) -> str:
    return "sell" if trip.direction == "long" else "buy"


def sighted_as(trip: RoundTrip) -> str:
    """Names a position in the order sightings."""
    return position_name(trip.entries[0])


def position_name(first: Fill) -> str:
    """`first`: the fill that opened it. By its order number where there is one: the key of a fill changes when the order
    fills further."""
    long_number = first.order_number is not None and len(first.order_id) >= ORDER_LONG_DIGITS
    return f"{first.contract}|{first.order_id}{_half(first.key)}" if long_number else first.key


def last_seen_open(db, trade_id: int) -> datetime | None:
    """When a screenshot last saw something new of a trade while it was open; None when none did."""
    stored = db.trade_fills(trade_id)
    seen = db.sightings(position_name(_stored_fill(stored[0]))) if stored else []
    return max((s.seen_at for s in seen if s.kind == tracking.LOOK or s.working), default=None)


def sightings_of(parsed: Payload, known: Known | None = None) -> list[tracking.Sighting]:
    """The stop and limit orders of one screenshot, to be remembered (Database.add_sightings). Those that protect a position
    that is open say so, and it gets a row of its own: a later screenshot can then tell which orders weren't there yet."""
    orders = parsed.orders or []
    trips = round_trips(parsed.fills, orders, known)
    out, protects = [], {}
    for trip in (t for t in trips if not t.complete and MAY_HAVE_CLOSED not in t.doubts):
        found, first = _orders_of(trip, trips, orders), trip.entries[0]
        mine = {id(o) for o in found.mine}
        protects |= {id(o): sighted_as(trip) for o in found.market
                     if o.side == _exit_side(trip) and (o.working or id(o) in mine)}
        if parsed.every_order and not trip.backwards:
            out.append(tracking.Sighting("", first.contract, first.order_id, parsed.read_at, first.side, "",
                                         tracking.LOOK, "open", first.price, None, None, first.at, sighted_as(trip)))
    return out + [tracking.Sighting("", o.contract, o.order_id, parsed.read_at, o.side, o.type_text, o.kind, o.status,
                                    o.price, o.qty, o.filled, o.at, protects.get(id(o), ""))
                  for o in orders if o.kind in (tracking.STOP, tracking.LIMIT) and not o.rejected]


def _with_sightings(mine: list[Order], listed: set[str], sightings: list[tracking.Sighting],
                    first_look: datetime | None) -> dict[int, tuple[Order, tuple]]:
    """A position's stops and limits with what screenshots saw of each while it was open: id() -> (order, sightings). Those
    that aren't in the table any more (`listed`: its order numbers) come back as they were last seen."""
    out = {}
    for o in mine:
        alike = [s for s in sightings if (s.order_id, s.kind) == (o.order_id, o.kind)]
        if not o.order_id:   # a row with no number is known again by its price, or by being the only one there was
            alone = sum(not x.order_id and x.kind == o.kind for x in mine) == 1 \
                and sum(s.seen_at == first_look for s in alike) <= 1
            alike = alike if alone else [s for s in alike if s.price == o.price]
        out[id(o)] = o, tuple(alike)
    known = {id(s) for _o, seen in out.values() for s in seen}
    gone: dict = {}
    for s in sightings:
        if id(s) not in known and (s.order_id not in listed if s.order_id else s.working and s.seen_at == first_look):
            gone.setdefault(s.order_id or id(s), []).append(s)
    for seen in gone.values():
        s = seen[-1]
        stop = s.kind == tracking.STOP
        o = Order(s.contract, symbol_root(s.contract), s.side, s.type_text, s.kind, None if stop else s.price,
                  s.price if stop else None, None, None, tracking.UNKNOWN_END if s.working else s.status,
                  s.at or s.seen_at, s.order_id, s.contract, qty=s.qty, filled=s.filled, listed=False)
        out[id(o)] = o, tuple(seen)
    return out


def _as_tracked(o: Order, seen: tuple, entry: Order | None, opener: str) -> tracking.Order:
    """An order of the table as tracking.py needs it. `entry`: the order its bracket came with. `opener`: the one order
    that opened the position, when the table doesn't list it."""
    status = ("cancelled" if o.cancelled else "working" if o.working else
              "filled" if re.search("fill", o.status, re.I) else "")
    return tracking.Order(
        o.kind, (o.price,) if o.price else (), o.qty, status if o.listed or not o.working else tracking.UNKNOWN_END,
        o.at, o.order_id, o.filled, o.exit_only, (entry.order_id if entry else opener) if o.exit_only else "",
        _trailing(o), bool(re.search(r"stop\s*limit", o.type_text, re.I)), seen, o)


def _column_price(rows: list[Order], column: str, side_ok) -> float | None:
    """The one price a bracket column of these entry orders shows; None when there is none, or more than one."""
    found = {v for o in rows if (v := getattr(o, column)) and side_ok(v)}
    return found.pop() if len(found) == 1 else None


def order_prices(trip: RoundTrip, trips: list[RoundTrip], orders: list[Order], sightings=()) -> OrderRead:
    """Stop loss and take profit for `trip` from the orders that were working while it was open. `sightings`: what
    screenshots saw of it. Which stop the trade was entered with is decided in tracking.py; this puts it into words."""
    out = OrderRead()
    entry, long = trip.entry_price, trip.direction == "long"
    if entry is None:
        out.blank = {n: "no entry price" for n in SHOT_KINDS}
        return out
    first, exit_side = trip.entries[0], _exit_side(trip)
    winning = (lambda p: p > entry) if long else (lambda p: p < entry)
    own = _orders_of(trip, trips, orders)
    # A bracket order's own Take Profit / Stop Loss columns (on the order that opened the position).
    entry_ids = {f.order_id for f in trip.entries if f.order_id}
    parents = [o for o in own.mine if o.side != exit_side and (o.order_id in entry_ids if entry_ids else
                                                                 re.search("fill", o.status, re.I))]
    openers = [o for o in parents if o.order_id == first.order_id] if first.order_id else parents
    stated = _column_price(openers, "stop_loss", (lambda p: p < first.price) if long else (lambda p: p > first.price))

    first_look = min((s.seen_at for s in sightings if s.kind == tracking.LOOK), default=None)
    listed = {o.order_id for o in orders}
    exit_orders = _with_sightings([o for o in own.mine if o.side == exit_side and o.kind in SHOT_KINDS.values()],
                                  listed, [s for s in sightings if s.kind != tracking.LOOK], first_look)
    opener = first.order_id if len(entry_ids) == 1 and first.order_id not in listed else ""
    tracked = {n: _as_tracked(o, seen, own.entry_of.get(n), opener) for n, (o, seen) in exit_orders.items()}
    mine = sorted([o for o, _seen in exit_orders.values()] + [o for o in own.mine if id(o) not in exit_orders],
                  key=lambda o: (o.at, order_number(o.order_id) or 0))
    out.track = tracking.track(trip, [tracked[id(o)] for o in mine if id(o) in tracked], stated,
                               first_look=first_look)
    # A target that was deleted while the trade was on only counts when there is nothing else.
    at, limits = tracking.base(trip), [t for t in tracked.values() if t.kind == tracking.LIMIT and t.price]
    lasting = tracking.lasting(at, [t for t in limits if winning(tracking.began_at(trip.entry_at, t)[0])])
    stood = [t.ref for t in lasting]
    # The entry row's bracket columns show where its orders are now (they follow a dragged stop or target), so they
    # are never proof: they stand in as a last price when no such order is listed (tracking.initial_stop does the same
    # for the stop), and the Take Profit column also when it is further from the entry than every listed limit order.
    target = _column_price(parents, "take_profit", winning)
    shown = lambda o: (f"{o.side.title()} {o.type_text or o.kind} order "
                       f"({o.status.lower() or 'no status'} {fmt_clock(o.at)})")
    for name, kind in SHOT_KINDS.items():
        label = FIELD_LABELS[name].lower()
        read = out.track.read if kind == "stop" else None
        of_kind = lambda pool: [o for o in pool if o.side == exit_side and o.kind == kind and o.price]
        candidates = of_kind(mine)
        if read:
            column = stated if read.code == tracking.FOUND and not read.orders else None
        else:
            # The bracket's own take profit may not be listed beside a nearer partial: the furthest is the Take profit.
            reach = [abs(p - entry) for o in candidates
                     for p in (o.price, tracking.began_at(trip.entry_at, tracked[id(o)])[0]) if p]
            column = target if target is not None and all(abs(target - entry) > r for r in reach) else None
        if column is not None:
            how = f"from the {FIELD_LABELS[name]} column of your entry order"
            out.found[name] = (column, f"{how} — {COLUMN_PRICE}")
            if read:
                out.stop_qty = read.covered
            continue
        if read and read.code == tracking.TRAILING:
            trail = read.orders[0]
            ended = f" ({fmt_num(trail.price)})" if trail.price else ""
            out.blank[name] = (f"a trailing stop protected this trade: the Orders table only shows where it "
                               f"{'ended' if trip.complete else 'is now'}{ended}, not where it started")
            out.moved.add(name)
            continue
        cell = "stopPrice" if kind == "stop" else "limitPrice"
        unread = [o for o in mine if o.side == exit_side and o.kind in (kind, "") and not o.price and cell in o.unread]
        if not candidates and unread:
            o = unread[0]
            out.blank[name] = (f"your {o.side.title()} {o.type_text or kind} order ({o.status.lower() or 'no status'} "
                               f"{fmt_clock(o.at)}) shows a price that couldn't be read (“{o.unread[cell]}”), so the "
                               f"{label} can't be taken from it")
            continue
        if not candidates:
            out.blank[name] = _no_order_reason(label, trip, own.window,
                                               of_kind([o for o in own.market if o.at is None]), of_kind(own.stray))
            continue
        if unread:  # one more order of this kind, at a price that isn't known: what was found may not be all of it
            out.notes.append(f"Another {label} order of this position shows a price that couldn't be read "
                             f"(“{unread[0].unread[cell]}”), so check the {label} against your orders.")
        if read:
            _say_stop(out, name, trip, read, shown)
            continue
        fewer = bool(stood) and len(stood) < len(candidates)
        candidates = [o for o in candidates if any(o is x for x in stood)] or candidates
        # A target that was dragged after a screenshot saw it counts at the price it had then.
        began = {id(o): tracking.began_at(trip.entry_at, tracked[id(o)]) for o in candidates}
        good = tracking.distinct(v for o in candidates if winning(v := began[id(o)][0]))
        if not good:
            wrong = " / ".join(fmt_num(p) for p in dict.fromkeys(o.price for o in candidates))
            out.blank[name] = (f"the {kind} order at {wrong} is on the wrong side of the entry {fmt_num(entry)}, so "
                               f"it doesn't show the {label}")
            continue
        # Several targets: the furthest from the entry is the Take profit, the nearer ones are partials.
        # All of them are kept with the trade (Track.targets) for its Partials section.
        main = max(good, key=lambda p: abs(p - entry))
        o = next(o for o in candidates if tracking.same(began[id(o)][0], main))
        how, sighting = f"from your {shown(o)}", tracked[id(o)].sighting
        if began[id(o)][1] == tracking.PROVED:
            out.proved.add(name)
        if not tracking.same(o.price, main):
            out.ended[name] = _say_ended(out, name, [o.price], main)
        if sighting is not None and (name in out.ended or not o.listed):
            how = _first_set(label, sighting)
        if len(good) == 1:
            out.found[name] = (main, how)
        else:
            others = _listed([fmt_num(p) for p in sorted(good, key=lambda p: abs(p - entry)) if p != main])
            out.found[name] = (main, f"{how} — the furthest from the entry of your {len(good)} {label} orders")
            out.notes.append(f"This position {'still ' * fewer}had {len(good)} {label} orders. The furthest from "
                             f"the entry, {fmt_num(main)}, is used as the {FIELD_LABELS[name]}; the other"
                             f"{'s were' if len(good) > 2 else ' was'} at {others} (in Partials).")
            out.unused[out.notes[-1]] = name, (f"Your orders had {label}s at " + _listed(
                [fmt_num(p) for p in sorted(good, key=lambda p: abs(p - entry))]))
    out.track = trade_exits.told(out.track, trip, [tracked[id(o)] if id(o) in tracked else _as_tracked(o, (), None, "")
                                                   for o in (*mine, *(o for o in own.market if o.kind == "market"))])
    return out


def _first_set(label: str, sighting: tracking.Sighting) -> str:
    return (f"the {label} you first set (seen at {moment(sighting.seen_at, False)} while the trade was "
            "open)")


def _say_ended(out: OrderRead, name: str, ended: list[float], was: float, when: str = "") -> str:
    """Notes where an order that was moved ended, and returns that note."""
    said = (f"Your {FIELD_LABELS[name].lower()} order ended at {_listed([fmt_num(v) for v in ended])} — it was moved "
            f"after the entry{when}")
    note = f"{said}, so the original {fmt_num(was)} is used."
    out.notes.append(note)
    out.unused[note] = name, said
    return note


def _moved_when(track: tracking.Track) -> str:
    """' (at 10:03:00 am)' / ' (between 10:00:00 am and 10:20:00 am)': when the stop was moved."""
    if track.moved_at is None:
        return ""
    if track.moved_from is None:
        return f" (at {fmt_clock(track.moved_at)})"
    return f" (between {fmt_clock(track.moved_from)} and {fmt_clock(track.moved_at)})"


def _say_stop(out: OrderRead, name: str, trip: RoundTrip, read: tracking.StopRead, shown) -> None:
    """Puts what the stop orders say about the stop loss into words."""
    label = FIELD_LABELS[name].lower()
    if read.code != tracking.FOUND:
        out.moved.add(name)
        if read.code == tracking.SEVERAL:
            at: dict[float, datetime] = {}  # every stop price, in time order -> when it first shows
            for o in read.orders:
                if o.sighting:
                    at.setdefault(o.sighting.price, o.sighting.at or o.sighting.seen_at)
                at.setdefault(o.price, o.at)
            out.blank[name] = (
                f"this position had {len(at)} stop prices — "
                f"{', then '.join(f'{fmt_num(p)} ({fmt_clock(t)})' for p, t in at.items())} — so the stop was moved or "
                "placed again (or each entry had its own) and the one you entered with can't be told: type it in")
        elif read.code == tracking.PAST:
            out.blank[name] = (f"the position was closed at {fmt_num(read.past)}, past the stop at "
                               f"{fmt_num(read.price)}, so that stop wasn't in place for the whole trade")
        elif read.code == tracking.BETWEEN:
            out.blank[name] = (f"the stop order at {fmt_num(read.price)} is between your entry prices, so it wasn't "
                               f"there from the start and doesn't show the original {label}")
        elif read.code == tracking.LATER:
            out.blank[name] = (f"the only stop order ({fmt_num(read.orders[0].price)}) came with a later entry, so it "
                               "isn't the one you entered with")
        elif read.code == tracking.ABSENT:
            out.blank[name] = (f"this position had no {label} yet when it was first seen open, so the stop order "
                               f"at {fmt_num(read.orders[0].price)} isn't the one you entered with")
        else:
            out.blank[name] = (f"the stop order at {fmt_num(read.price)} is on the wrong side of the entry "
                               f"{fmt_num(trip.entries[0].price)} (moved to break-even?), so it doesn't show the "
                               f"original {label}")
        return
    out.stop_qty = read.covered
    how = f"from your {shown(read.orders[0].ref)}"
    if len(tracking.distinct(leg.price for leg in read.legs)) > 1:
        legs = [f"{fmt_num(leg.qty)} at {fmt_num(leg.price)}" for leg in read.legs]
        how = f"the average of {len(read.legs)} stops ({_listed(legs)})"
    sighting = next((o.sighting for o in read.orders if o.sighting), None)
    if sighting is None:
        out.found[name] = (read.price, f"{how} — {LAST_PRICE}")
    else:
        when = moment(sighting.seen_at, False)
        if read.state != tracking.PROVED:
            said = (f"the {label} seen at {when} while the trade was open — if you moved it before that, "
                    "this isn't where it started")
        elif out.track.moved or not read.orders[0].ref.listed:
            said = _first_set(label, sighting)
        else:
            said = f"{how} — the same price seen at {when} while the trade was open"
        out.found[name] = (read.price, said)
    if read.state == tracking.PROVED:
        out.proved.add(name)
    ended = tracking.distinct(leg.price for leg in out.track.final)
    if out.track.moved and ended and ended != [read.price]:
        out.ended[name] = _say_ended(out, name, ended, read.price, _moved_when(out.track))


@dataclass
class Planned:
    """The take profit / stop loss the review offers for one position, and what it only suggests."""
    prices: dict = field(default_factory=dict)  # field -> (price, where it came from)
    blank: dict = field(default_factory=dict)  # field -> why it was left blank
    notes: list = field(default_factory=list)  # e.g. where a moved stop ended
    from_orders: set = field(default_factory=set)  # the fields whose price came from the Orders table
    moved: set = field(default_factory=set)  # the fields the orders show were moved or placed again (left blank)
    stop_qty: float | None | _NotPassed = NOT_PASSED  # as OrderRead.stop_qty
    proved: set = field(default_factory=set)  # as OrderRead.proved
    unused: dict = field(default_factory=dict)  # as OrderRead.unused
    track: tracking.Track = field(default_factory=tracking.Track)  # as OrderRead.track
    readings: list = field(default_factory=list)  # (recovery.Suggestion) found in another way than the Orders table

    def asked(self, t) -> list[recovery.Suggestion]:
        """What is suggested for the boxes that are empty on a trade, to accept or change there."""
        return [s for s in self.readings if s.answer == recovery.PENDING and getattr(t, s.field, None) is None]


def is_moved_stop(old, new, entry) -> bool:
    """True when `new` is on the same side of the entry as the stop you entered (`old`) but closer to the entry:
    a stop that was moved up after the entry, not the stop the trade was planned with."""
    if old is None or new is None or entry is None:
        return False
    if (old - entry) * (new - entry) <= 0:  # opposite sides (or at the entry): not a tighter version of it
        return abs(new - entry) < 1e-9 and abs(old - entry) > 1e-9  # a break-even stop is a moved stop too
    return abs(new - entry) < abs(old - entry) - 1e-9


def kept_stop_note(planned: Planned, t) -> str:
    """Why a stop you entered isn't offered for replacing (see price_changes), or ""."""
    new = planned.prices.get("stop_price")
    if new is None or not is_moved_stop(t.stop_price, new[0], t.entry_price):
        return ""
    return (f"Your stop loss {fmt_num(t.stop_price)} is kept: the stop order ended at {fmt_num(new[0])}, closer to "
            "the entry, so it was moved after the entry and isn't the stop the trade was taken with.")


def planned_prices(trip: RoundTrip, trips: list[RoundTrip], orders: list[Order] | None, sightings=()) -> Planned:
    """Stop loss and take profit for `trip` from its orders. `orders` None = the message had no Orders table.
    `sightings`: what earlier screenshots saw of the orders."""
    if orders is None:
        read = OrderRead(blank={n: NO_ORDERS_SENT for n in SHOT_KINDS},
                         track=tracking.track(trip, (), unclear="the Orders table wasn’t read"))
    else:
        read = order_prices(trip, trips or [trip], orders, sightings)
    order = ("target_price", "stop_price")   # as the review lists them
    return Planned({n: read.found[n] for n in order if n in read.found},
                   {n: read.blank[n] for n in order if n not in read.found}, list(read.notes), set(read.found),
                   set(read.moved), read.stop_qty, set(read.proved), dict(read.unused), read.track)


# ---- 4a''. what the orders don't show: the other ways of finding it (recovery.py) ----------------------------------

_LABEL_TEXT = re.compile(r"(stop\s*loss|sl|take\s*profit|tp)\W*?([\d.,]+)", re.I)


def order_labels(payload: dict) -> recovery.Reading:
    """The order labels that were readable as text on the chart page. TradingView normally draws them as part of the
    chart's picture, and then there are none."""
    sent, found = payload.get("orderLabels"), []
    for text in sent[:50] if isinstance(sent, list) else ():
        m = _LABEL_TEXT.fullmatch(str(text).strip())
        price = parse_number(m.group(2)) if m else None
        if price:
            found.append(recovery.Value("stop_price" if m.group(1).lower().startswith("s") else "target_price", price))
    return recovery.Reading(recovery.LABELS, tuple(dict.fromkeys(found)))


def _case(long, fills, entry, size, root: str, track: tracking.Track | None, target) -> recovery.Case:
    """`target`: the take profit the trade has. Without one, the first is what's missing, not another."""
    more = {} if track is None or target is None else {
        "targets": (target, *(x.price for x in track.targets)), "uncovered": recovery.uncovered(track, size)}
    return recovery.Case(long, tuple(fills), entry, size, CONTRACT_SPECS.get(root, (None,))[0],
                         tuple(track.not_first) if track is not None else (), **more)


def recovery_case(trip: RoundTrip, track: tracking.Track, target: float | None) -> recovery.Case:
    """What the fills say for certain, for the cross-check."""
    return _case(trip.direction == "long", (f.price for f in trip.entries), trip.entry_price, trip.contracts, trip.root,
                 track, target)


def trade_case(t, fills, track: tracking.Track | None) -> recovery.Case:
    """The same for a trade as it is in the editor, from its stored fills (none for one you typed in)."""
    way = fills[0]["side"] == "buy" if fills else t.stop_price < t.entry_price \
        if None not in (t.stop_price, t.entry_price) else t.target_price > t.entry_price \
        if None not in (t.target_price, t.entry_price) else None
    return _case(way, (r["price"] for r in fills if r["side"] == fills[0]["side"]), t.entry_price, t.contracts,
                 _trade_root(t), track, t.target_price)


def known_track(db, trade_id: int) -> tracking.Track | None:
    """What is known of a trade's stops and targets, with the take profits you added from a picture."""
    return recovery.with_more(db.track(trade_id), db.readings(trade_id))


def _trade_root(t) -> str:
    return symbol_root(t.contract) if t.contract else journal_root(t.symbol)


def trade_risk(t, fills) -> float | None:
    """The dollars at risk on a trade as it is in the editor, by the same rules as for one that is imported."""
    if not t.contracts:
        return None
    opened = max((sum(r["qty"] for r in fills if r["side"] == side) for side in ("buy", "sell")), default=0)
    return risk_and_rr(_trade_root(t), t.entry_price, t.stop_price, None, t.contracts, max(opened, t.contracts))[0]


def recover(planned: Planned, trip: RoundTrip, t=None, others=(), known: tracking.Track | None = None) -> None:
    """Cross-checks what the orders gave, and tries the other ways of finding what they didn't give. `t`: the trade the
    fills go to, when that is known, and `known` what was known of it before. `others`: what to try after the orders, in
    order (recovery.recover)."""
    have = {name for name in SHOT_KINDS if t is not None and getattr(t, name) is not None}
    if planned.track.read.code == tracking.TRAILING and not trip.complete:
        have.add("stop_price")   # a label would show where it is at this moment

    def orders() -> recovery.Reading:
        values = []
        for name, (price, _how) in planned.prices.items():
            averaged = name == "stop_price" and planned.track.stop == price
            parts = tuple(leg.price for leg in planned.track.initial) if averaged else ()
            values.append(recovery.Value(name, price, parts=parts))
        return recovery.Reading(recovery.ORDERS, tuple(values))

    target = planned.prices.get("target_price", (t and t.target_price,))[0]
    case = recovery_case(trip, tracking.keep_best(known, planned.track), target)
    found = recovery.recover(case, [orders, *others], have)
    for name in SHOT_KINDS:
        values = found.values.get(name, [])
        why = "; and ".join(found.why.get(name, []))
        if not values or values[0][0] != recovery.ORDERS:
            if planned.prices.pop(name, None) is not None:   # the cross-check threw it out
                planned.from_orders.discard(name)
                planned.blank[name] = f"your order can't be right: {why}"
            elif why:
                planned.blank[name] = f"{planned.blank[name]}; and {why}" if name in planned.blank else why
        for method, v in values:
            if method == recovery.LABELS:
                if len(values) > 1:   # which of them is this position's can't be told
                    planned.blank[name] += f"; and the chart has {len(values)} {FIELD_LABELS[name].lower()} labels"
                    break
                planned.prices[name] = (v.price, f"from the order label on the chart: {planned.blank.pop(name, '')}")
                planned.from_orders.add(name)
                planned.readings.append(recovery.Suggestion(name, v.price, v.qty, method, method))
            elif method != recovery.ORDERS:
                planned.readings.append(recovery.Suggestion(name, v.price, v.qty, method))
    planned.readings += [recovery.Suggestion(recovery.MORE, v.price, v.qty, method)
                         for method, v in found.values.get(recovery.MORE, ())]


def suggestion_text(planned: Planned, name: str, t) -> str:
    """'Stop loss 4095: from screenshot, confirm'; "" when nothing is suggested for it."""
    prices = [fmt_num(s.price) for s in planned.asked(t) if s.field == name]
    return f"{FIELD_LABELS[name]} {' or '.join(prices)}: {recovery.TO_CONFIRM}" if prices else ""


def still_to_ask(db, t, readings) -> list[recovery.Suggestion]:
    """What was found for a trade, without the prices you have answered, and without a stop nearer the entry than one
    that still waits for your answer: that is where it was moved to since. A price that waits already, whichever method
    read it, is that same suggestion."""
    kept = db.readings(t.id)
    waits = {(s.field, s.price): s for s in kept if not s.answer}
    answered = {(s.field, s.price) for s in kept if s.answer}
    stops = [s.price for s in kept if s.field == "stop_price" and not s.answer]

    def moved(s) -> bool:
        return s.field == "stop_price" and s.price not in stops and any(
            is_moved_stop(first, s.price, t.entry_price) for first in stops)
    return [s if s.answer else waits.get((s.field, s.price), s) for s in readings
            if s.answer or not ((s.field, s.price) in answered or moved(s))]


def asks_more(db, t, planned: Planned) -> bool:
    """Whether something is suggested that doesn't wait on the trade already."""
    return bool({(s.field, s.price) for s in planned.asked(t)} - {(s.field, s.price) for s in db.readings(t.id)})


def _keep_readings(db, trade_id: int, planned: Planned) -> None:
    """Keeps what was suggested for boxes that are still empty, until you answer on the trade."""
    t = db.trade(trade_id)
    new = {s.key: s for s in planned.readings if s.answer or getattr(t, s.field, None) is None}
    db.save_readings(trade_id, ({s.key: s for s in db.readings(trade_id)} | new).values())


def price_changes(planned: Planned, t) -> list[FieldChange]:
    """What the orders would fill in on trade `t` (take profit / stop loss), like field_changes.
    A stop you entered is never offered for replacing with a moved (tighter) stop: see kept_stop_note."""
    out = []
    for name, (new, how) in planned.prices.items():
        old = getattr(t, name)
        if name == "stop_price" and is_moved_stop(old, new, t.entry_price):
            continue
        state = _blank(t, name) if old is None else SAME if abs(float(old) - new) < 1e-9 else DIFFERS
        out.append(FieldChange(name, FIELD_LABELS[name], old, new, state, how))
    return out


# ---- 4a+. risk: dollars between entry and stop loss, from the contract's tick size and tick value ------------------

def risk_dollars(root: str, entry, stop, contracts) -> tuple[float | None, str]:
    """(|entry − stop| ÷ tick size × tick value × contracts, how it was worked out) — or (None, why not).
    Uses CONTRACT_SPECS in config.py; nothing is guessed for a contract that isn't listed."""
    spec = CONTRACT_SPECS.get(root)
    if spec is None:
        return None, f"no tick size / tick value for {root or 'this symbol'} (CONTRACT_SPECS in config.py)"
    if entry is None:
        return None, "no entry price"
    if stop is None:
        return None, "no stop loss"
    if not contracts:
        return None, "no contracts"
    if abs(entry - stop) < 1e-9:
        return None, "the stop loss equals the entry"
    tick, value = spec
    ticks = round(abs(entry - stop) / tick, 6)  # prices sit on ticks; rounding only removes float noise
    risk = round(ticks * value * contracts, 2)
    how = (f"{fmt_num(abs(entry - stop))} ÷ {fmt_num(tick)} = {fmt_num(ticks)} ticks × ${value:.2f} × "
           f"{fmt_num(contracts)} contract{'s' * (contracts != 1)}")
    return risk, how


NO_RISK = "no stop loss, so no risk"


def risk_and_rr(root, entry_price, stop, target, contracts, traded, stop_qty=NOT_PASSED) \
        -> tuple[float | None, str, float | None]:
    """(dollars at risk, how it was worked out or why it is blank, planned R:R).

    `entry_price` is the size-weighted average entry (what the journal stores), `contracts` the biggest position
    held, `traded` the total opened. `stop_qty` is the quantity the stop ORDERS covered: pass it only for a stop
    read from orders or an entry order's Stop Loss column (None = their quantity couldn't be read or told, which
    blanks the risk); leave it out for the user's own stop. The R:R is the editor's own automatic value, unrounded."""
    rr = risk_reward(entry_price, stop, target)[0]
    if stop is None:
        return None, NO_RISK, None
    if traded > contracts + 1e-9:
        return None, ("scaled in and out: the dollars at risk depend on which contracts were open when, so "
                      "type the risk in"), rr
    if stop_qty is None:
        return None, "the stop order’s quantity couldn’t be read, so type the risk in", rr
    if stop_qty is not NOT_PASSED and stop_qty < contracts - 1e-9:
        return None, (f"the stop order covered {fmt_num(stop_qty)} of {fmt_num(contracts)} contracts, so type "
                      "the risk in"), rr
    risk, how = risk_dollars(root, entry_price, stop, contracts)
    return risk, how, rr


CONTRACT_NAMES = {"MGC": "Micro Gold", "GC": "Gold (full size)", "SIL": "Micro Silver", "SI": "Silver (full size)",
                  "MNQ": "Micro Nasdaq", "NQ": "Nasdaq (full size)", "MES": "Micro S&P 500", "ES": "S&P 500 (full size)",
                  "MYM": "Micro Dow", "YM": "Dow (full size)", "M2K": "Micro Russell", "RTY": "Russell (full size)",
                  "MCL": "Micro Crude", "CL": "Crude (full size)"}


def contract_line(root: str) -> str:
    """'Contract: MGC (Micro Gold) — $10 per 1.00 point ($1.00 per 0.1 tick)', so the multiplier used is in view."""
    spec = CONTRACT_SPECS.get(root)
    name = f" ({CONTRACT_NAMES[root]})" if root in CONTRACT_NAMES else ""
    if spec is None:
        return f"Contract: {root or 'unknown'}{name} — no $ per point set (CONTRACT_SPECS in config.py)"
    tick, value = spec
    return (f"Contract: {root}{name} — ${fmt_num(round(value / tick, 6))} per 1.00 point "
            f"(${value:.2f} per {fmt_num(tick)} tick)")


def planned_stop(planned: Planned | None, t):
    """The stop loss the risk is worked out from on the review card: the one from the orders, else the trade's
    own."""
    found = planned.prices.get("stop_price") if planned is not None else None
    if found and is_moved_stop(t.stop_price, found[0], t.entry_price):
        return t.stop_price  # yours is kept (a moved stop is never offered), so the risk is worked out from it
    return found[0] if found else t.stop_price


def _risk(trip: RoundTrip, planned: Planned | None, entry, stop, contracts) -> tuple[float | None, str]:
    """(the risk on `trip` with this entry, stop and contracts, how it was worked out), or (None, why it is left to
    you). What the stop order covered only counts when `stop` is that order's price."""
    if stop is None or not contracts:
        return risk_dollars(trip.root, entry, stop, contracts)
    found = planned.prices.get("stop_price") if planned is not None and "stop_price" in planned.from_orders else None
    from_order = found is not None and planned.stop_qty is not NOT_PASSED and abs(found[0] - stop) < 1e-9
    return risk_and_rr(trip.root, entry, stop, None, contracts, contracts + trip.traded - trip.contracts,
                       planned.stop_qty if from_order else NOT_PASSED)[:2]


def risk_change(trip: RoundTrip, t, planned: Planned | None) -> tuple[FieldChange | None, str]:
    """The risk tick box for trade `t` — entry from the fills, stop from the orders (else the trade),
    contracts from the fills — or (None, why it can't be worked out)."""
    risk, how = _risk(trip, planned, trip.entry_price, planned_stop(planned, t), trip.contracts)
    if risk is None:
        return None, how
    old = t.risk_amount
    state = _blank(t, "risk_amount") if old is None else SAME if abs(float(old) - risk) < 0.005 else DIFFERS
    return FieldChange("risk_amount", FIELD_LABELS["risk_amount"], old, risk, state, f"from {how}"), ""


def _set_risk(t, trip: RoundTrip, planned: Planned) -> list[str]:
    """Works out the risk from the trade's own (final) entry, stop and contracts and sets it. Notes for you."""
    risk, how = _risk(trip, planned, t.entry_price, t.stop_price, t.contracts)
    if risk is None:
        return [f"Risk not filled in: {how}."]
    t.risk_amount = risk
    return [f"Risk ${risk:,.2f} ({how})."]


def _save_track(db, trade_id: int, trip: RoundTrip, planned: Planned) -> None:
    """Keeps what the orders showed of this trade: its stops and targets, and what each exit made."""
    track = planned.track
    risk = None if track.stop is None else _risk(trip, planned, trip.entry_price, track.stop, trip.contracts)[0]
    db.save_track(trade_id, track.with_risk(risk))


def _set_ending(t, planned: Planned) -> list[str]:
    """Fills in how the trade ended (closing.put_ending) -> what to say when that isn't possible."""
    why = closing.put_ending(t, planned.track)
    return [f"How it ended was left empty: {why}."] if why else []


def ending_change(trip: RoundTrip, t, planned: Planned) -> tuple[str, str]:
    """(what can be filled in on trade `t` about how it ended, why nothing can be); both "" when there is nothing."""
    after, why = closing.told_better(t, planned.track) if trip.whole else (None, "")
    if after is None:
        return "", why
    if after.exit_outcome:
        what = f"outcome: {EXIT_OUTCOMES[after.exit_outcome]}" + " (one exit, no partials)" * bool(t.exits)
    elif t.exits:
        what = f"how the runner ended: {EXIT_OUTCOMES[after.exits[-1].result]}"
    else:
        what = f"{_count(sum(x.kind == 'partial' for x in after.exits), 'partial')} and the runner"
    return what + (f", and the P/L: {money(after.pnl)}" if after.pnl != t.pnl else ""), ""


def ending_news(db, trip: RoundTrip, t, planned: Planned) -> bool:
    """Whether a screenshot can say how a trade ended that came from a file that couldn't. A trade read before orders were
    kept never looks new: it has a button for this."""
    known = db.track(t.id)
    return (known is not None and bool(known.exits) and not any(x.how for x in known.exits)
            and bool(ending_change(trip, t, planned)[0]))


def _r_note(t) -> list[str]:
    r = t.r_multiple
    return [f"Result {r:+.2f}R (P/L {t.pnl:+,.2f} ÷ risk {t.risk_amount:,.2f})."] if r is not None else []


def _attach(db, t, shot: ShotRead | None, fields: set[str], planned: Planned) -> None:
    """Saves the picture, if it was chosen, into the journal's screenshots and adds it to the trade's images (saved with
    the trade). A price read from it is only asked when the picture is there to check it against."""
    kept = ()
    if shot is not None and SCREENSHOT in fields:
        from config import SHOTS_DIR
        from db import TradeImage
        name = db.new_screenshot_name(".png")
        SHOTS_DIR.mkdir(parents=True, exist_ok=True)
        (SHOTS_DIR / name).write_bytes(shot.png)
        if shot.read:
            db.set_picture_read(name)
        t.images = list(t.images) + [TradeImage(name, "")]
        kept = (name,)
    waits = {s.key: s.pictures for s in db.readings(t.id)}
    planned.readings = [s if s.answer else replace(s, pictures=waits.get(s.key, ()) + kept)
                        for s in still_to_ask(db, t, planned.readings) if s.answer or kept or s.key in waits]


def notes_on(planned: Planned, t, saved: bool = False) -> list[str]:
    """What is said about the prices found, as it is true for trade `t`: a price is only "used" when the trade has it
    (`saved`), or gets it unless you choose otherwise."""
    out = []
    for note in planned.notes:
        name, said = planned.unused.get(note, ("", ""))
        if name:
            price, mine = planned.prices.get(name, (None,))[0], getattr(t, name)
            used = (tracking.same(price, mine) if None not in (price, mine) else
                    price is not None and not saved and name not in t.offered)
            note = note if used else f"{said}{f'; the trade has {fmt_num(mine)}' if mine is not None else ''}."
        out.append(note)
    return out


def _price_notes(planned: Planned, shot: ShotRead | None, chosen: set[str], t) -> list[str]:
    # "left blank" only where the trade really is still empty (a stop you typed yourself stays, and isn't blank)
    notes = [f"{FIELD_LABELS[name]} left blank: {why}." for name, why in planned.blank.items()
             if getattr(t, name) is None and not suggestion_text(planned, name, t)]
    notes += [f"{text}. Accept or change it on the trade." for name in (*SHOT_KINDS, recovery.MORE)
              if (text := suggestion_text(planned, name, t))]
    notes += [f"{FIELD_LABELS[name]} {fmt_num(price)} {how}." for name, (price, how) in planned.prices.items()
              if name in chosen]
    notes += notes_on(planned, t, saved=True)
    if shot is not None and SCREENSHOT in chosen:
        notes.append("Chart picture attached to the trade.")
    return notes


# ---- 4b. a new trade, for fills that have no journal trade yet ------------------------------------------------

def journal_symbol(root: str, known: list[str]) -> str:
    """The journal's own name for a contract, e.g. 'MGC' -> 'Micro Gold (COMEX)' (first known symbol with that root);
    the contract root itself when the journal has none."""
    return next((s for s in known if journal_root(s) == root), root)


def gross_pnl(trip: RoundTrip) -> float | None:
    """Dollars made or lost on a closed position, from the fills (before commissions). None for a contract whose
    dollar value per point isn't in FILL_POINT_VALUES, or a position that isn't closed."""
    value = FILL_POINT_VALUES.get(trip.root)
    if value is None or not trip.complete:
        return None
    move = trip.exit_price - trip.entry_price if trip.direction == "long" else trip.entry_price - trip.exit_price
    return round(move * trip.traded * value, 2)


def result(trip: RoundTrip) -> str:
    """How a closed position ended, from its average prices."""
    move = (trip.exit_price - trip.entry_price) * (1 if trip.direction == "long" else -1)
    return "breakeven" if abs(move) < 1e-9 else "win" if move > 0 else "loss"


def held_days(trip: RoundTrip) -> int:
    """How many days after its entry's date a closed position's exit was (1 = it was held over midnight), both on the
    same clock as its trade date and times (db.Trade.exit_days). 0 while it is open."""
    return max((trip.exit_at.date() - trip.entry_at.date()).days, 0) if trip.exit_at else 0


def new_trade(trip: RoundTrip, known_symbols: list[str]):
    """A journal trade built from a position's fills (an open trade while it is still open). Flagged 'needs review' so
    you add the strategy, stop loss, risk and notes; nothing is invented (no stop, target or risk)."""
    from db import Trade  # here, so this module still imports without the database
    if not trip.complete:
        return Trade(trade_date=trip.entry_at.date().isoformat(), trade_time=trip.entry_at.strftime("%H:%M"),
                     symbol=journal_symbol(trip.root, known_symbols), outcome="breakeven", entry_price=trip.entry_price,
                     contracts=trip.contracts, needs_review=True, is_open=True)
    pnl, outcome = gross_pnl(trip), result(trip)
    return Trade(
        trade_date=trip.entry_at.date().isoformat(),
        trade_time=trip.entry_at.strftime("%H:%M"),
        exit_time=trip.exit_at.strftime("%H:%M"),
        exit_days=held_days(trip),   # held a day or more: the duration counts every day
        symbol=journal_symbol(trip.root, known_symbols),
        outcome=outcome,
        amount=abs(pnl) if pnl else 0.0,
        entry_price=trip.entry_price,
        exit_price=trip.exit_price,
        contracts=trip.contracts,
        needs_review=True,
    )


def _same_amount(a: list[tuple], b: list[tuple], slack: float = 0.0) -> bool:
    """Whether two lists of (quantity, price) are the same quantity at the same average price. `slack`: how far
    apart the averages may be, for an average that TradingView shows rounded."""
    (qty_a, value_a), (qty_b, value_b) = ((sum(q for q, _p in one), sum(q * p for q, p in one)) for one in (a, b))
    return abs(qty_a - qty_b) < 1e-9 and abs(value_a - value_b) <= max(1e-6 * abs(value_b), slack * qty_b)


def _in_the_file(db, trade_id: int, fresh: list[Fill]) -> tuple[list[Fill], list[Fill], list[tuple[str, str]]]:
    """The fills of `fresh` this trade already has from a CSV file that gives no order numbers (Tradovate's
    Performance report, say): on one side, the same quantity at the same average price (within a tick, as TradingView
    may show the average rounded). Also returns what the file lacks of them (it was made before the rest had closed),
    and (order number, stored key) for each of the file's rows that can be told to be one of these orders, oldest first
    on both sides, so the trade is recognised by its orders from then on."""
    there, rest, numbers = [], [], []
    unnumbered = [r for r in db.trade_fills(trade_id) if r["fill_key"].startswith("csv:") and not r["order_id"]]
    for side in ("buy", "sell"):
        rows = [r for r in unnumbered if r["side"] == side]
        mine = sorted((f for f in fresh if f.side == side), key=lambda f: f.at)
        spec = CONTRACT_SPECS.get(mine[0].root) if mine else None
        tick = spec[0] if spec else 0.0
        if not (rows and mine and _same_amount([(r["qty"], r["price"]) for r in rows],
                                               [(f.qty, f.price) for f in mine], tick)):
            for f in mine:   # the file had only some of the side: what it has of this order
                own = [r for r in rows if _part_of(_stored_fill(r), f)]
                lacks = f.qty - sum(r["qty"] for r in own)   # (the rest of it had not closed when the file was made)
                if own and (lacks > 1e-9 or
                            _same_amount([(r["qty"], r["price"]) for r in own], [(f.qty, f.price)], tick)):
                    rows = [r for r in rows if r not in own]
                    there.append(f)
                    rest += [replace(f, qty=lacks)] if lacks > 1e-9 else []
                    numbers += [(f.order_id, r["fill_key"]) for r in own if f.order_id]
            continue
        there += mine
        orders: dict[str, list[Fill]] = {}
        for f in mine:
            orders.setdefault(f.order_id, []).append(f)
        found, in_turn = [], iter(rows)
        for order_id, pieces in orders.items():
            wanted, part = sum(f.qty for f in pieces), []
            while sum(r["qty"] for r in part) < wanted - 1e-9:
                part.append(next(in_turn))
            if not order_id or not _same_amount([(r["qty"], r["price"]) for r in part],
                                                [(f.qty, f.price) for f in pieces],
                                                tick if len(orders) == 1 else 0.0):
                break   # which row is which order can't be told: none of this side gets a number
            found += [(order_id, r["fill_key"]) for r in part]
        else:
            numbers += found
    return there, rest, numbers


def link_fills(db, trade_id: int, fills: list[Fill]) -> list[str]:
    """Links a position's fills to a trade, each order once. Returns notes for you.
    A fill is stored under a key that holds its quantity and average price, so an order first read partly filled
    comes back under another key once it is completely filled. It is the same fill: the row already on this trade
    is brought up to date (its key stays as it is, so it is still found under it), never added a second time.
    An order that came in with a CSV file is already on its trade, fill by fill: nothing is added beside it, and
    when the file gave no order numbers its rows get them here (see _in_the_file).
    An order that is on another trade, or stored in more pieces than one, is left exactly as it is, and said.
    Everything else goes through Database.add_trade_fills (which never moves a fill off the trade it is on)."""
    in_journal, order_links = journal_links(db)
    shown = {f.key for f in fills}
    new = [f for f in fills if linked_trade(f, in_journal) is None and whole_owner(f, in_journal, order_links) is None]
    fresh, grown, left = [], [], 0
    for f in new:
        stored = [s for s in order_links.get(f.order_id, ()) if same_order(f, s)] if f.order_id else []
        behind = [s for s in stored if s.key not in shown]  # stored fills of this order that these fills don't show
        if not behind:
            fresh.append(f)  # a new order, or one more fill of an order whose other fills are all still shown
            continue
        if all(s.key.startswith("csv:") and s.trade_id == trade_id for s in behind):
            continue  # the file's own rows for this order, on this trade: they stay as the file gave them
        pieces = [g for g in new if (g.order_id, g.side, _half(g.key)) == (f.order_id, f.side, _half(f.key))]
        if len(behind) == 1 and len(pieces) == 1 and behind[0].trade_id == trade_id:
            grown.append((f.qty, f.price, f.at.strftime("%Y-%m-%d %H:%M:%S"), behind[0].key, trade_id))
        else:
            left += 1
    there, rest, numbers = _in_the_file(db, trade_id, fresh)
    fresh = [f for f in fresh if f not in there] + rest
    if grown or numbers:
        with db.transaction():
            db.conn.executemany("UPDATE trade_fills SET qty = ?, price = ?, filled_at = ? "
                                "WHERE fill_key = ? AND trade_id = ?", grown)
            db.conn.executemany("UPDATE trade_fills SET order_id = ? WHERE fill_key = ?", numbers)
    db.add_trade_fills(trade_id, fresh)
    if not left:
        return []
    return [f"{_count(left, 'fill')} of this position {'is' if left == 1 else 'are'} already in the journal under "
            f"{'its order number' if left == 1 else 'their order numbers'} (on another trade, or in more than one "
            f"piece) and {'was' if left == 1 else 'were'} left exactly as {'it is' if left == 1 else 'they are'}."]


def already_in_journal(db, trip: RoundTrip) -> str:
    """Why no new trade may be made from this position: some of its fills are on a journal trade already (under
    their key or their order number). "" when none is."""
    in_journal, order_links = journal_links(db)
    owners = sorted({tid for f in trip.fills if (tid := fill_owner(f, in_journal, order_links)) is not None})
    if not owners:
        return ""
    trades = [db.trade(tid) for tid in owners]
    names = _listed([f"the trade of {trade_words(t)}" for t in trades if t is not None]) or "a trade"
    return (f"these fills are already in your journal, on {names}, so a second trade wasn't created. Choose that "
            "trade instead of “Create a new trade”")


def _settled(t, offered, fields: set[str]) -> list[str]:
    """Which of the columns offered for a trade are settled: filled in on it, or left unticked by you."""
    return [n for n in offered if n in closing.LABELS and (n not in fields or getattr(t, n) is not None)]


def create(db, trip: RoundTrip, shot: ShotRead | None = None,
           fields: set[str] = frozenset(), planned: Planned | None = None) -> tuple[int, list[str]]:
    """Saves a new trade from a position's fills and links the fills to it: an open trade while it is still open,
    which a later screenshot closes (see found). Returns (trade id, notes).
    The take profit / stop loss from the orders and the chart picture itself are added when
    chosen in `fields` ("target_price", "stop_price", SCREENSHOT).
    Refuses (ValueError, nothing written) a position that isn't whole, and one that is in the journal already:
    checked here, at the moment of saving, whatever the review showed when it opened."""
    if not trip.complete and not trip.only_open:
        raise ValueError("; ".join(["the position isn't closed in these fills", *trip.doubts]))
    if trip.doubts and trip.complete:
        raise ValueError("these fills may not be a whole trade: " + "; ".join(trip.doubts))
    taken = already_in_journal(db, trip)
    if taken:
        raise ValueError(taken)
    if planned is None:
        planned = planned_prices(trip, [trip], None)
    t = new_trade(trip, db.symbols(active_only=False) + db.traded_symbols())
    risk = risk_change(trip, t, planned)[0]
    offered = {n: planned.prices[n][0] for n in planned.from_orders} | ({"risk_amount": risk.new} if risk else {})
    for c in price_changes(planned, t):  # a new trade has none yet, so these are all "fill in"
        if c.field in fields:
            setattr(t, c.field, c.new)
    t.rr = risk_reward(t.entry_price, t.stop_price, t.target_price)[0]
    _attach(db, t, shot, fields, planned)
    risk_notes = _set_risk(t, trip, planned) if "risk_amount" in fields else []
    risk_notes += _set_ending(t, planned) if gross_pnl(trip) is not None else []
    if t.is_open and (said := closing.put_so_far(t, planned.track)):
        risk_notes.append(said)
    with db.transaction():
        trade_id = db.save_trade(t)
        link_notes = link_fills(db, trade_id, trip.fills)
        _save_track(db, trade_id, trip, planned)
        _keep_readings(db, trade_id, planned)
        if t.is_open:   # what was found but not ticked too: it isn't filled in later
            db.set_written(trade_id, {n: v for n in closing.LABELS
                                      if (v := getattr(t, n) or offered.get(n)) is not None})
        else:
            db.set_offered(trade_id, _settled(t, offered, fields))
    missing = ["the strategy"] + (["stop loss"] if t.stop_price is None else []) + \
              (["risk"] if t.risk_amount is None else [])
    notes = ["Saved as an open trade: import a new screenshot once it has closed, and its exits and result are "
             "filled in."] \
        if t.is_open else []
    notes += [f"New trade created and flagged “Needs review”: add {', '.join(missing[:-1]) + ' and ' if len(missing) > 1 else ''}"
             f"{missing[-1]}."]
    if trip.complete and gross_pnl(trip) is None:
        notes.append(f"No tick value is set for {trip.root} (CONTRACT_SPECS in config.py), "
                     "so the amount is $0 — type it in.")
    return trade_id, notes + _price_notes(planned, shot, set(fields), t) + risk_notes + _r_note(t) + link_notes


# ---- 5. writing it --------------------------------------------------------------------------------------

def found(trip: RoundTrip, planned: Planned) -> closing.Found:
    """What this screenshot shows of an open trade. Only stops and targets read from its orders: a picture is no proof."""
    price = lambda name: planned.prices[name][0] if name in planned.from_orders else None
    return closing.Found(
        trip.entry_price, trip.contracts, price("stop_price"), price("target_price"),
        lambda entry, stop, contracts: _risk(trip, planned, entry, stop, contracts), planned.track, trip.complete,
        *((trip.exit_price, trip.exit_at.strftime("%H:%M"), result(trip), gross_pnl(trip))
          if trip.complete else ()), exit_days=held_days(trip))


def decides(db, t, trip: RoundTrip) -> bool:
    """Whether a position says how a trade went, with nothing to choose: the trade is open, or it was closed from fewer
    fills than these and still has the result it got then."""
    if t.is_open or not closing.follows_fills(t, db.written(t.id)):
        return t.is_open
    stored = [_stored_fill(r) for r in db.trade_fills(t.id)]
    return t.id in trip.goes_on or (trip.complete and not all(map(_unnumbered, stored))
                                    and sum(f.qty for f in trip.fills) > sum(f.qty for f in stored) + 1e-9)


def found_notes(db, t, trip: RoundTrip, planned: Planned) -> list[str]:
    """What applying this screenshot to such a trade will do, before anything is saved."""
    return closing.brought_up_to_date(t, found(trip, planned), db.written(t.id))[2] + _moved_since(db, t, planned)


def _moved_since(db, t, planned: Planned) -> list[str]:
    """Which stops and targets of a trade aren't where the screenshot before saw them."""
    old = db.track(t.id)
    if old is None or not t.is_open:
        return []
    new, out = tracking.keep_best(old, planned.track), []
    for name, was, now in (("Stop", old.final, new.final), ("Target", old.targets, new.targets)):
        was, now = (tracking.distinct(o.price for o in orders) for orders in (was, now))
        if now and was != now:   # (one that isn't listed any more may be as it was)
            out.append(f"{name} moved: {_listed([fmt_num(v) for v in was])} → {_listed([fmt_num(v) for v in now])}."
                       if was else f"{name} set: {_listed([fmt_num(v) for v in now])}.")
    return out


def has_news(db, t, trip: RoundTrip, planned: Planned) -> bool:
    """Whether a screenshot that has no new fills of an open trade shows something else of it: an order that filled further, or
    a stop or target that was moved."""
    after = closing.brought_up_to_date(t, found(trip, planned), db.written(t.id))[0]
    return (any(getattr(after, n) != getattr(t, n) for n in closing.LABELS) or bool(_moved_since(db, t, planned))
            or (t.is_open and after.exits != t.exits))


PRICE_FIELDS = {"entry_price", "exit_price", "target_price", "stop_price"}


def _has_its_fills(stored_fills, trip: RoundTrip) -> bool:
    """Whether a position goes on from the fills an open trade has already."""
    stored = [_stored_fill(r) for r in stored_fills]
    return all(_unnumbered(s) or any(_part_of(s, f) for f in trip.fills) for s in stored)


def apply(db, trade_id: int, trip: RoundTrip, fields: set[str], shot: ShotRead | None = None,
          planned: Planned | None = None, missing: list[str] = ()) -> list[str]:
    """Writes the chosen fields onto the trade, links the fills to it, and returns notes for you.
    RR and the worked-out P/L are updated the way the trade editor would when a price changes.
    The take profit / stop loss from the orders and the chart picture itself can be chosen too.
    `missing`: why fills of this position may be missing from the screenshot (Proposal.missing). A trade whose fills decide
    it is then refused (ValueError, nothing written), as it would be closed or updated from part of its fills."""
    t = db.trade(trade_id)
    if t is None:
        raise ValueError(f"trade {trade_id} no longer exists")
    if planned is None:
        planned = planned_prices(trip, [trip], None)
    if decides(db, t, trip):   # nothing to choose: it is brought up to date, and closed once its fills are
        if missing:
            raise ValueError("fills may be missing from this screenshot, so this trade wasn't changed: " + "; ".join(missing))
        # Picking the trade answers only the doubts that ask "pick it only if…". Any other one, even beside those,
        # means these fills may not be a whole trade, the same as create() refuses.
        hard = [why for why in trip.doubts
                if why not in (MAY_HAVE_CLOSED, STILL_WORKING, TOO_MANY, not_flat(trip.contract))]
        if hard:
            raise ValueError("these fills may not be a whole trade: " + "; ".join(hard))
        if not _has_its_fills(db.trade_fills(trade_id), trip):
            raise ValueError("the fills this trade has already aren't in this position, so it is another trade")
        _attach(db, t, shot, fields, planned)
        with db.transaction():
            notes = closing.save(db, t, found(trip, planned), lambda: link_fills(db, trade_id, trip.fills))
            _keep_readings(db, trade_id, planned)
        return notes
    notes = []
    changes = field_changes(trip, t) + price_changes(planned, t)
    risk = risk_change(trip, t, planned)[0]
    offered = [c.field for c in (*changes, *([risk] if risk else []))]
    for c in changes:
        if c.field in fields:
            setattr(t, c.field, c.new)
    if "exit_time" in fields and any(c.field == "exit_time" for c in changes):
        t.exit_days = held_days(trip)   # the exit time from the fills: so are the days it was held
    _attach(db, t, shot, fields, planned)
    notes += _price_notes(planned, shot, set(fields), t)
    if "risk_amount" in fields:  # from the trade's final entry / stop / contracts, after the choices above
        notes += _set_risk(t, trip, planned)
    day = trip.entry_at.date().isoformat()
    if "trade_time" in fields and t.trade_date != day:  # the time was taken from the fills, the date wasn't
        notes.append(f"The entry time is from fills on {day}, but the trade is still dated {t.trade_date}. "
                     "Import the screenshot again and tick “Replace date…”, or change the date on the trade.")
    if fields & (PRICE_FIELDS | {"risk_amount"}):  # an outcome-based P/L depends on the risk too
        if not t.rr_manual:
            t.rr = risk_reward(t.entry_price, t.stop_price, t.target_price)[0]
        if any(not x.pnl_typed for x in t.exits):
            notes.append("This trade has partials: open it and press Save to update their P/L from the new prices.")
        elif t.exit_outcome and not t.pnl_override:
            pnl, _missing = outcome_pnl(t.exit_outcome, t.risk_amount, t.entry_price, t.stop_price, t.rr, t.exit_price)
            if pnl is not None:
                before = t.pnl
                t.amount = abs(pnl)
                t.outcome = "breakeven" if round(pnl, 2) == 0 else "win" if pnl > 0 else "loss"
                if round(before, 2) != round(t.pnl, 2):
                    notes.append(f"P/L re-worked out from the new prices: {before:+.2f} → {t.pnl:+.2f}")
    if ENDING in fields and trip.whole:
        notes += _set_ending(t, planned)
    if "risk_amount" in fields:
        notes += _r_note(t)
    with db.transaction():
        db.save_trade(t)
        notes += link_fills(db, trade_id, trip.fills)
        _save_track(db, trade_id, trip, planned)
        _keep_readings(db, trade_id, planned)
        db.set_offered(trade_id, _settled(t, offered, fields))
    return notes
