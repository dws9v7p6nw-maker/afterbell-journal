"""Stop loss and take profit from a broker's orders (or from a CSV's own columns), worked out per trade.

Pure: no Qt, no database, no file. `trade_import` turns its trades into `Position`s and the orders of a report
(or the Stop loss / Take profit cells of a row) into `OrderRecord`s; `match()` answers with one `Protection` per
position. The rule everywhere is that an order is used only when the file ties it to one trade and no other:
anything that could belong to two trades, could not be read, or has a type or status the journal doesn't know
is refused with a sentence that says why, and never assigned.

Every sentence in here is shown to the user as written, with one exception: what a file's own Stop loss / Take profit
columns lack (none chosen, an empty or unreadable cell, rows that differ) is said by trade_import, which knows which
columns were chosen.
"""
from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from itertools import accumulate

from config import fmt_clock, fmt_num
from fill_review import NO_RISK, NOT_PASSED, risk_and_rr
from tracking import (
    AT_ENTRY, BETWEEN, EPS, FOUND, LATER, LIMIT, NONE, PAST, SEVERAL, STOP, TRAILING, UNCLEAR, WINNING, Base, Order,
    distinct as _distinct, initial_stop, lasting, same as _same,
)

LEAD_SECONDS, TAIL_SECONDS, STALE_SECONDS, NEAR_SECONDS = 5, 30, 600, 600
TOGETHER_SECONDS = 1                              # an entry order and its bracket are sent within this of each other
MARKET, OTHER = "market", "other"                 # OrderRecord.kind, with STOP and LIMIT
FILLED, CANCELLED, WORKING, REJECTED, STATED, UNKNOWN = \
    "filled", "cancelled", "working", "rejected", "stated", "unknown"               # OrderRecord.status
T_UNKNOWN, T_PLACEMENT, T_LAST_CHANGE = "unknown", "placement", "last_change"       # OrderSource.timing
MOVED, UNCOVERED, NO_SOURCE = "moved", "uncovered", "no_source"     # Protection.stop_state, with what tracking.py finds

SAME, DIFFERENT = "same", "different"            # clock_check verdicts; the third is UNKNOWN
QUARTER_HOUR, SNAP_SECONDS = 900, 2               # anchor_offsets: clocks differ by whole quarter hours, give or take


CAVEAT_STOP = ("This is the price the order ended at: if you tightened it while the trade was open, the file "
               "doesn’t show the first price.")
CAVEAT_TARGET = "Each price is where that limit order ended; a target you moved shows only its last price."


# ---- shapes ----------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class OrderRecord:
    """ONE ORDER (all its rows grouped), or one Stop loss / Take profit cell of a CSV row."""
    account: str                           # stripped; "" = not named
    symbol: str                            # clean_symbol(contract)
    side: str                              # "buy" / "sell" ("" only with error)
    kind: str
    status: str
    prices: tuple[float, ...] = ()         # every distinct price on the order's rows (STOP: trigger; LIMIT: limit)
    qty: float | None = None               # the largest Quantity on the order's rows; None = not given
    times: tuple[datetime, ...] = ()       # every distinct Timestamp of its rows, journal time, whole seconds, sorted
    alt_times: tuple[datetime, ...] = ()   # the same instants under the other clock offset (daylight-saving doubt)
    day: date | None = None                # the row's Date cell, for a record with no usable time
    order_id: str = ""
    trailing: bool = False
    stop_limit: bool = False
    bound_in: str = ""                     # row-bound (Generic): the key of the row's "|in" fill
    bound_out: str = ""                    # ... and of its "|out" fill
    line: int = 0                          # first row of the order
    label: str = ""                        # "Sell Stop order" / 'the “SL” column'
    type_text: str = ""
    status_text: str = ""
    error: str = ""                        # non-empty: exists but can't be trusted; never used


@dataclass(frozen=True)
class OrderSource:
    kind: str                              # "orders" | "columns" | "none"
    label: str = ""                        # "the Orders file" / "the file’s Stop loss / Take profit columns"
    none_reason: str = ""                  # kind "none": the sentence every trade gets
    timing: str = T_UNKNOWN                # what an order's time means
    own_rows: bool = True                  # False when fills and orders come from different files


@dataclass(frozen=True)
class Position:
    """One trade of the file, as the matcher needs it (built by trade_import from a Candidate)."""
    ref: int
    account: str
    symbol: str
    root: str
    long: bool
    state: str                             # "closed" | "open" | "doubt"
    entry_prices: tuple[float, ...]
    entry_price: float | None              # size-weighted average = what the journal stores
    exits: tuple[tuple[float, str], ...]   # (price, order_id) of every closing fill
    contracts: float                       # biggest position held
    traded: float                          # total opened
    entry_at: datetime | None
    exit_at: datetime | None               # None: still open
    timed: bool                            # its fills have a clock time (an open trade is judged by its entry)
    entry_order_ids: frozenset[str]
    exit_order_ids: frozenset[str]
    entry_keys: frozenset[str]             # base keys (no /open, /close)
    exit_keys: frozenset[str]              # base keys
    covered: bool = True
    uncovered_why: str = ""
    first_entry_id: str = ""               # the order that opened it, and how much that order opened
    first_entry_qty: float | None = None
    exact_entry: float | None = None       # entry_price before it was rounded: the risk is worked out from this


@dataclass
class Protection:
    stop: float | None = None
    stop_state: str = NONE
    stop_note: str = ""                    # never empty after match()
    targets: tuple[float, ...] = ()        # distinct, nearest to the entry first; targets[-1] (the furthest) = main
                                           # Take profit, the nearer ones are partials (the rule for several targets)
    targets_hit: frozenset[float] = frozenset()
    target_note: str = ""                  # never empty after match()
    target_check: str = ""                 # non-empty: the take profit needs a look
    risk: float | None = None
    risk_note: str = ""
    rr: float | None = None
    orders: tuple[Order, ...] = ()         # the stop and limit orders that were this trade's, for tracking.track

    @property
    def target(self) -> float | None:
        return self.targets[-1] if self.targets else None


# ---- small helpers ---------------------------------------------------------------------------------------------

def _between(price: float, lo: float, hi: float) -> bool:
    return (price > lo or _same(price, lo)) and (price < hi or _same(price, hi))


def _prices(values) -> str:
    return " / ".join(fmt_num(v) for v in values)


def _name(o: OrderRecord) -> str:
    """“Sell Stop”: what the order is called in a sentence."""
    if o.label:
        return o.label[:-len(" order")] if o.label.endswith(" order") else o.label
    side = {"buy": "Buy ", "sell": "Sell "}.get(o.side, "")
    kind = ("Trailing Stop" if o.trailing else "Stop Limit" if o.stop_limit else
            {STOP: "Stop", LIMIT: "Limit", MARKET: "Market"}.get(o.kind, o.type_text or "order"))
    return side + kind


def _number(o: OrderRecord) -> str:
    """The start of "(order 123, timed 9:00:01)"; nothing when the file gives the order no number."""
    return f"order {o.order_id}, " if o.order_id else ""


def row_words(lines) -> str:
    """'row 5', 'rows 5 and 9', 'rows 5, 9 and 3 more'."""
    lines = sorted(set(lines))
    if len(lines) == 1:
        return f"row {lines[0]}"
    if len(lines) == 2:
        return f"rows {lines[0]} and {lines[1]}"
    return f"rows {lines[0]}, {lines[1]} and {len(lines) - 2} more"


def apart_words(seconds: float) -> str:
    """'about 1 hour' / 'about 5.5 hours' / '40 minutes': how far apart two times are, for a flag."""
    if seconds < 3600:
        minutes = max(1, round(seconds / 60))
        return f"{minutes} minute{'s' * (minutes != 1)}"
    hours = round(seconds / 1800) / 2
    return f"about {fmt_num(hours)} hour{'s' * (hours != 1)}"


def _exit_side(p: Position) -> str:
    return "sell" if p.long else "buy"


def _entry_side(p: Position) -> str:
    return "buy" if p.long else "sell"


def _in_pool(p: Position, o: OrderRecord) -> bool:
    """Same account and same contract, exactly. A record that couldn't be read is in the pool of every position
    it doesn't provably differ from (it is only ever used to refuse)."""
    if o.error:
        return (not o.account or o.account == p.account) and (not o.symbol or o.symbol == p.symbol)
    return o.account == p.account and o.symbol == p.symbol


def _within(spans, t: datetime) -> bool:
    return any((start is None or t >= start) and (end is None or t <= end) for start, end in spans)


def _distance(spans, t: datetime) -> float | None:
    """Seconds from `t` to the nearest interval (0 inside one); None when there is none to measure to."""
    if _within(spans, t):
        return 0.0
    gaps = [abs((t - edge).total_seconds()) for span in spans for edge in span if edge is not None]
    return min(gaps) if gaps else None


def _timed(by_time, start: datetime, end: datetime) -> list[int]:
    """The numbers in a sorted list of (time, number) whose time is from `start` to `end`, both included."""
    return [n for _, n in by_time[bisect_left(by_time, (start, -1)):bisect_right(by_time, (end, math.inf))]]


def _near_day(p: Position, day: date) -> bool:
    return any(at is not None and abs((day - at.date()).days) <= 1 for at in (p.entry_at, p.exit_at))


# ---- the file as the matcher sees it ---------------------------------------------------------------------------

class _Book:
    """Every position and every order of one file, with each position's intervals and each order's place in them."""

    def __init__(self, positions, orders, source: OrderSource):
        self.positions: list[Position] = list(positions)
        self.orders: list[OrderRecord] = list(orders)
        self.source = source
        # Indexes, so that a file with thousands of trades isn't searched from end to end for each of them.
        self.by_id: dict[str, list[int]] = {}             # order number -> orders
        self.by_row: dict[str, set[int]] = {}             # fill key -> the Stop loss / Take profit cells of its row
        self.unfilled: dict[tuple, list] = {}             # (account, symbol, side) -> (time, unfilled order), by time
        self.unreadable: set[int] = set()
        for oi, o in enumerate(self.orders):
            if o.order_id:
                self.by_id.setdefault(o.order_id, []).append(oi)
            if o.bound_in or o.bound_out:
                for key in (o.bound_in, o.bound_out):
                    self.by_row.setdefault(key, set()).add(oi)
            elif o.error:
                self.unreadable.add(oi)
            if o.status in (CANCELLED, REJECTED, WORKING, UNKNOWN):
                self.unfilled.setdefault((o.account, o.symbol, o.side), []).extend((t, oi) for t in o.times)
        self.closes: dict[str, set[int]] = {}             # order number -> the positions it is an exit of
        self.ended: dict[tuple, list] = {}                # (account, symbol, long) -> (exit time, position), by time
        sides: dict[tuple, list[int]] = {}                # (account, symbol, exit side) -> positions
        for pi, p in enumerate(self.positions):
            for order_id in p.exit_order_ids:
                self.closes.setdefault(order_id, set()).add(pi)
            if p.exit_at is not None:
                self.ended.setdefault((p.account, p.symbol, p.long), []).append((p.exit_at, pi))
            sides.setdefault((p.account, p.symbol, _exit_side(p)), []).append(pi)
        for found in (*self.ended.values(), *self.unfilled.values()):
            found.sort()
        self.spans = [self._spans(i) for i in range(len(self.positions))]
        self.by_time: dict[tuple, tuple] = {}             # as `sides` -> (starts, latest end so far, positions)
        for key, members in sides.items():
            whole = sorted((min(start or datetime.min for start, _ in self.spans[pi]),
                            max(end or datetime.max for _, end in self.spans[pi]), pi) for pi in members)
            self.by_time[key] = ([w[0] for w in whole], list(accumulate((w[1] for w in whole), max)),
                                 [w[2] for w in whole])
        self.main = [self._inside(o, o.times) for o in self.orders]
        self.alt = [self._inside(o, o.alt_times) if o.alt_times else self.main[n]
                    for n, o in enumerate(self.orders)]
        self.near: list[set[int]] = [set() for _ in self.positions]     # the readable orders that can matter to each
        for oi in range(len(self.orders)):
            for pi in self.main[oi] + self.alt[oi]:
                self.near[pi].add(oi)
        for pi, p in enumerate(self.positions):
            for order_id in p.exit_order_ids:
                self.near[pi].update(self.by_id.get(order_id, ()))
            for key in p.entry_keys | p.exit_keys:
                self.near[pi] |= self.by_row.get(key, set())

    def _anchors(self, pi: int) -> list[datetime]:
        """The times of the position's own entry orders: a bracket is timed beside the order it came with."""
        p = self.positions[pi]
        anchors = []
        for o in (self.orders[oi] for order_id in p.entry_order_ids for oi in self.by_id.get(order_id, ())):
            if not _in_pool(p, o):
                continue
            reversing = bool(self.closes.get(o.order_id, set()) - {pi})
            anchors.append(p.entry_at if not o.times or o.error or reversing else max(o.times))
        return anchors or [p.entry_at]

    def _spans(self, pi: int) -> list[tuple[datetime | None, datetime | None]]:
        p, timing = self.positions[pi], self.source.timing
        tail = timedelta(seconds=0 if timing == T_PLACEMENT else TAIL_SECONDS)
        lead = timedelta(seconds=LEAD_SECONDS)
        ended = None if p.state == "open" else p.exit_at
        if not p.timed:   # no clock time: it can't take an order by time, but all of its days stay contested
            start = None if p.entry_at is None else datetime.combine(p.entry_at.date(), time.min)
            end = None if ended is None else datetime.combine(ended.date(), time(23, 59, 59))
            return [(start, end)]
        end = None if ended is None else ended + tail
        if p.entry_at is None:
            return [(None, end)]
        spans = [(p.entry_at, end)]
        if timing != T_LAST_CHANGE:
            spans += [(a - lead, a + lead) for a in self._anchors(pi)]
        return spans

    def _inside(self, o: OrderRecord, stamps) -> tuple[int, ...]:
        """The positions this order could protect (its account, its contract, its side) that hold one of `stamps`."""
        key = (o.account, o.symbol, o.side)
        if o.error or o.bound_in or o.bound_out or not stamps or key not in self.by_time:
            return ()
        starts, ends, members = self.by_time[key]
        around = members[bisect_left(ends, min(stamps)):bisect_right(starts, max(stamps))]
        return tuple(sorted(pi for pi in around if any(_within(self.spans[pi], t) for t in stamps)))

    def here(self, pi: int, oi: int) -> bool:
        return self.positions[pi].timed and (pi in self.main[oi] or pi in self.alt[oi])

    def raw(self, pi: int, oi: int) -> bool:
        o = self.orders[oi]
        return o.status == CANCELLED and o.kind in (STOP, LIMIT) and self.here(pi, oi)

    def has_own(self, pi: int, kind: str) -> bool:
        """Does this position have an order of this kind of its own in the file (timed inside it, or filled)?"""
        p = self.positions[pi]
        for oi in self.near[pi]:
            o = self.orders[oi]
            if o.kind != kind or o.error:
                continue
            if self.raw(pi, oi):
                return True
            if (o.status == FILLED and o.order_id and o.order_id in p.exit_order_ids and _in_pool(p, o)
                    and o.side == _exit_side(p)):
                return True
        return False

    def stamp(self, pi: int, o: OrderRecord) -> datetime:
        """The time of the order that puts it in this position."""
        for t in o.times + o.alt_times:
            if _within(self.spans[pi], t):
                return t
        return o.times[0]

    # ---- why an order isn’t used --------------------------------------------------------------------------------

    def refusal(self, pi: int, oi: int) -> str:
        """Why this cancelled order, timed inside the position, is not used for it; "" when it is."""
        p, o = self.positions[pi], self.orders[oi]
        name, at = _name(o), _prices(o.prices)
        if o.alt_times and set(self.main[oi]) != set(self.alt[oi]):
            return (f"the PC’s clock changed (daylight saving) around a {name} at {at} on row {o.line}, so it "
                    "can’t be told whether it belongs to this trade")
        stamp = fmt_clock(self.stamp(pi, o))
        others = [qi for qi in self.main[oi] if qi != pi]
        if others:
            q = self.positions[others[0]]
            later = self._starts_after(others[0], pi)
            first, second = (p, q) if later else (q, p)
            t, margin = self.stamp(pi, o), timedelta(seconds=TAIL_SECONDS)
            if (None not in (first.exit_at, second.entry_at)
                    and not first.exit_at - margin <= t <= second.entry_at + margin):
                return (f"a {name} at {at} timed {stamp} fits both this trade and the "
                        f"{'next' if later else 'previous'} one, so it wasn’t used: it could belong to either")
            apart = ""
            if first.exit_at is not None and second.entry_at is not None and second.entry_at >= first.exit_at:
                apart = f" ({int((second.entry_at - first.exit_at).total_seconds())} s apart)"
            return (f"a {name} at {at} timed {stamp} sits between this trade and the "
                    f"{'next' if later else 'previous'} one{apart} and could belong to either, so it wasn’t used")
        if self.source.timing != T_PLACEMENT:
            ended, first = self.ended.get((p.account, p.symbol, p.long), []), min(o.times)
            for qi in sorted(_timed(ended, first - timedelta(seconds=STALE_SECONDS), first)):
                q = self.positions[qi]
                if qi == pi or q.state == "open" or qi in self.main[oi]:
                    continue
                since = (first - q.exit_at).total_seconds()
                if not self.has_own(qi, o.kind):
                    ago = f"{round(since / 60)} min" if since >= 60 else f"{int(since)} s"
                    began = f" ({fmt_clock(q.entry_at)})" if q.entry_at is not None else ""
                    own = "stop" if o.kind == STOP else "limit order"
                    return (f"a {name} at {at} timed {stamp} may be left over from the trade that ended {ago} "
                            f"earlier{began}, which has no {own} of its own in the file, so it wasn’t used")
        lead = timedelta(seconds=LEAD_SECONDS)
        unfilled = self.unfilled.get((p.account, p.symbol, _entry_side(p)), [])
        for ri in sorted({ri for t in o.times for ri in _timed(unfilled, t - lead, t + lead)}):
            r = self.orders[ri]
            if r.order_id and r.order_id in p.entry_order_ids:
                continue
            beside = [t for t in r.times if any(abs(t - mine) <= lead for mine in o.times)]
            if not self.of_other_trade(ri, o):
                what = "the stop" if o.kind == STOP else "the limit order"
                return (f"an entry order that never filled sits beside this {name} ({fmt_clock(beside[0])}), so it "
                        f"can’t be told whether {what} belonged to this trade or to that order")
        if o.kind == STOP and o.qty is not None and o.qty > p.contracts + EPS:
            return (f"a {name} for {fmt_num(o.qty)} with only {fmt_num(p.contracts)} held may be an entry the "
                    "other way, not a stop")
        return ""

    def of_other_trade(self, ri: int, o: OrderRecord) -> bool:
        """Is `r` the stop or target of a trade the other way (a reversal puts it beside `o`), and not an entry that
        `o` came with? An entry and its bracket are sent together and cancelled together, so `r` needs a time of
        its own in that trade. While that trade is still open a working `r` will do: `o` is cancelled."""
        r, together = self.orders[ri], timedelta(seconds=TOGETHER_SECONDS)
        if r.kind not in (STOP, LIMIT) or r.status not in (CANCELLED, WORKING):
            return False
        for qi in self.main[ri]:
            q = self.positions[qi]
            if not q.timed:
                continue
            if r.status == WORKING and q.state == "open":
                return True
            if any(_within(self.spans[qi], t) and all(abs(t - mine) > together for mine in o.times) for t in r.times):
                return True
        return False

    def _starts_after(self, qi: int, pi: int) -> bool:
        q, p = self.positions[qi], self.positions[pi]
        if q.entry_at is None or p.entry_at is None:   # a trade with no opening fills comes first
            return qi > pi if q.entry_at is p.entry_at else p.entry_at is None
        return q.entry_at > p.entry_at or (q.entry_at == p.entry_at and qi > pi)

    def member_of_none(self, oi: int) -> bool:
        return not any(self.raw(pi, oi) and pi in self.main[oi] and not self.refusal(pi, oi)
                       for pi in set(self.main[oi]) | set(self.alt[oi]))

    def near_miss(self, pi: int) -> str:
        """A stop that is close to the trade, outside it, and used for no trade at all: said, never assigned."""
        p = self.positions[pi]
        if not p.timed:
            return ""
        for oi, o in enumerate(self.orders):
            if (o.kind != STOP or o.status in (FILLED, STATED) or o.error or o.bound_in or o.bound_out
                    or not o.times or o.side != _exit_side(p) or not _in_pool(p, o) or self.here(pi, oi)):
                continue
            gaps = [(d, t) for t in o.times if (d := _distance(self.spans[pi], t)) is not None]
            if gaps and min(gaps)[0] <= NEAR_SECONDS and self.member_of_none(oi):
                return (f"A {_name(o)} at {_prices(o.prices)} timed {fmt_clock(min(gaps)[1])} is near this trade "
                        "but outside it; nothing ties it to the trade, so it wasn’t used.")
        return ""


# ---- one position ----------------------------------------------------------------------------------------------

def _skip(p: Position, source: OrderSource) -> tuple[str, str] | None:
    """The positions nothing is looked up for (state, sentence)."""
    if p.state == "open":
        return NONE, "still open"
    if p.state == "doubt":
        return NONE, "not looked up: the trade itself may be wrong"
    if p.entry_at is None or not p.entry_prices:
        return NONE, ("this file doesn’t contain the fills that opened this trade, so its stop can’t be "
                      "worked out")
    if not p.covered:
        return UNCOVERED, p.uncovered_why
    if not p.account and source.kind == "orders" and not source.own_rows:
        return UNCOVERED, ("this file doesn’t say which account the trade is on, so orders can’t be "
                           "matched to it")
    return None


@dataclass
class _Found:
    """What the file holds for one position, sorted into what each step of the decision needs."""
    stops: list = field(default_factory=list)            # member STOP records
    limits: list = field(default_factory=list)           # member LIMIT records
    refused_stops: list = field(default_factory=list)    # sentences
    refused_limits: list = field(default_factory=list)   # sentences
    unreadable: list = field(default_factory=list)       # records with `error` that may be the stop
    bad_limits: list = field(default_factory=list)       # LIMIT records with `error`
    unknown: list = field(default_factory=list)          # the unknown status / type of orders carrying a stop price
    odd: list = field(default_factory=list)              # (sentence, needs a look) for orders that were not counted
    broken: list = field(default_factory=list)           # rows whose two fills ended up in different trades
    bound_lines: list = field(default_factory=list)      # rows of this trade that state a stop loss or take profit
    idle: list = field(default_factory=list)             # STOP / LIMIT records timed inside it that never counted:
                                                         # still working, or rejected

    def why_idle(self, kind: str) -> list[str]:
        return [f"a {_name(o)} at {fmt_num(o.prices[-1])} timed {fmt_clock(o.times[-1])} was "
                + ("still working when the file was downloaded, so it wasn’t counted" if o.status == WORKING else
                   "rejected, so it was never in place") for o in self.idle if o.kind == kind]


def _bound_to(p: Position, o: OrderRecord) -> str:
    """A row-bound record against a position: "member", "broken" (the row was rebuilt across trades) or ""."""
    keys = p.entry_keys | p.exit_keys
    if o.bound_in not in keys and o.bound_out not in keys:
        return ""
    whole = o.bound_in in p.entry_keys and o.bound_out in p.exit_keys
    return "member" if whole and (o.error or o.side == _exit_side(p)) else "broken"


def _error_concerns(book: _Book, pi: int, o: OrderRecord) -> bool:
    """Could this unreadable row be about this trade?"""
    p = book.positions[pi]
    stamps = o.times + o.alt_times
    if stamps:
        if p.timed:
            return any(_within(book.spans[pi], t) for t in stamps)
        return any(_near_day(p, t.date()) for t in stamps)
    return o.day is None or _near_day(p, o.day)


def _gather(book: _Book, pi: int) -> _Found:
    p = book.positions[pi]
    exit_side, entry_side = _exit_side(p), _entry_side(p)
    f = _Found()
    for oi in sorted(book.near[pi] | book.unreadable):
        o = book.orders[oi]
        if o.bound_in or o.bound_out:
            bound = _bound_to(p, o)
            if bound == "broken":
                f.broken.append(o.line)
            elif bound == "member":
                f.bound_lines.append(o.line)
                if o.error:
                    (f.bad_limits if o.kind == LIMIT else f.unreadable).append(o)
                elif o.kind == STOP:
                    f.stops.append(o)
                elif o.kind == LIMIT:
                    f.limits.append(o)
            continue
        if not _in_pool(p, o):
            continue
        tied = bool(o.order_id) and o.order_id in p.exit_order_ids
        if o.error:
            concerned = tied if o.status == FILLED else o.side != entry_side and _error_concerns(book, pi, o)
            if concerned:
                (f.bad_limits if o.kind == LIMIT else f.unreadable).append(o)
            continue
        if o.side != exit_side:
            continue
        own_entry = bool(o.order_id) and o.order_id in p.entry_order_ids
        here = book.here(pi, oi)
        if (o.status == UNKNOWN or o.kind == OTHER) and not own_entry and (here or tied):
            text = o.status_text if o.status == UNKNOWN else o.type_text
            if o.prices and o.kind != LIMIT:
                f.unknown.append(text)
            elif o.kind == OTHER:
                f.odd.append((f"an order of a type the journal doesn’t know (“{o.type_text}”) is near this "
                              "trade and wasn’t counted", False))
            else:
                f.odd.append((f"an order with a status the journal doesn’t know (“{text}”) is near this "
                              "trade and wasn’t counted", o.kind == LIMIT))
            continue
        if o.status == FILLED:
            if tied and o.kind == STOP:
                f.stops.append(o)
            elif tied and o.kind == LIMIT:
                f.limits.append(o)
        elif book.raw(pi, oi):
            why = book.refusal(pi, oi)
            if why:
                (f.refused_stops if o.kind == STOP else f.refused_limits).append(why)
            else:
                (f.stops if o.kind == STOP else f.limits).append(o)
        elif o.status in (WORKING, REJECTED) and o.kind in (STOP, LIMIT) and here:
            f.idle.append(o)
    return f


def _stop(book: _Book, pi: int, f: _Found) -> tuple[float | None, str, str, object]:
    """(stop, state, note, quantity the stop orders covered)."""
    p, source = book.positions[pi], book.source
    columns = source.kind == "columns"
    if f.unreadable:
        o = f.unreadable[0]
        return None, UNCLEAR, (f"row {o.line} of {source.label} may be this trade’s stop but couldn’t be read "
                               f"({o.error})"), None
    if f.unknown:
        return None, UNCLEAR, (f"an order with a status/type the journal doesn’t know (“{f.unknown[0]}”) may "
                               "be this trade’s stop, so nothing was assumed"), None
    if f.refused_stops:
        return None, UNCLEAR, f.refused_stops[0], None
    chosen = {id(o): o for o in f.stops}
    read = initial_stop(_base(p), [_as_tracked(o, source) for o in chosen.values()])   # (tracking.py decides)
    if read.code == TRAILING:
        o = read.orders[0].ref
        ended = f" ({fmt_num(o.prices[-1])})" if o.prices else ""
        return None, TRAILING, ("a trailing stop protected this trade: the file only shows where it "
                                f"ended{ended}, not where it started"), None
    if read.code == NONE:
        if not p.timed:
            note = "the file gives no time for this trade, so orders can’t be matched to it"
        else:
            hint = book.near_miss(pi)
            note = ". ".join(f.why_idle(STOP) or [f"no stop order for this trade in {source.label}"])
            note += f". {hint}" if hint else ""
        return None, NONE, note, None
    if read.code == SEVERAL:
        seen = read.prices
        if (all(len(o.prices) == 1 and o.qty is not None for o in f.stops)
                and sum(o.qty for o in f.stops) <= p.contracts + EPS):   # each had contracts of its own
            return None, SEVERAL, (f"{len(f.stops)} stop orders at different prices ({_prices(seen)}) protected this "
                                   "trade, so there is no single planned stop"), None
        return None, SEVERAL, (f"{len(seen)} different stop prices for this trade ({_prices(seen)}): the stop "
                               "was moved or replaced, so the planned stop isn’t known"), None
    if read.code == LATER:
        return None, UNCLEAR, (f"the only stop order ({_prices(read.orders[0].prices)}) came with a later entry, so it "
                               "isn’t the planned stop"), None
    price, first = read.price, read.orders[0].ref
    lo, hi = min(p.entry_prices), max(p.entry_prices)
    entry = fmt_num(p.entry_price if p.entry_price is not None else (lo if p.long else hi))
    shown = fmt_num(price)
    if read.code == AT_ENTRY:
        if columns:
            return None, MOVED, (f"the stop loss {shown} ({first.label}, row {first.line}) is at the entry "
                                 f"{entry}, so it can’t be the planned stop"), None
        return None, MOVED, (f"the stop order ended at {shown}, at your entry: moved to break-even, so it "
                             "isn’t the planned stop"), None
    if read.code == BETWEEN:
        return None, MOVED, (f"the stop {shown} sits between your entry prices ({fmt_num(lo)} to {fmt_num(hi)}), "
                             "so it can’t be told whether it was the planned stop"), None
    if read.code == WINNING:
        if columns:
            return None, MOVED, (f"the stop loss {shown} (row {first.line}) is {'above' if p.long else 'below'} "
                                 f"the entry {entry} of a {'long' if p.long else 'short'}, so it can’t be the "
                                 "planned stop"), None
        return None, MOVED, (f"the stop order ended at {shown}, on the winning side of the entry {entry}: it "
                             "was moved after the entry, so the planned stop isn’t in the file"), None
    if read.code == PAST:
        return None, MOVED, (f"the position was closed at {fmt_num(read.past)}, past the stop at {shown}, so "
                             "that stop wasn’t in place for the whole trade"), None
    if columns:
        return price, FOUND, f"from {first.label}, row {first.line}", NOT_PASSED
    first = next((o.ref for o in read.orders if o.status == FILLED), first)
    how = "filled: stopped out" if first.status == FILLED else f"timed {fmt_clock(book.stamp(pi, first))}"
    return price, FOUND, (f"from your {_name(first)} order at {shown} ({_number(first)}{how}). "
                          + CAVEAT_STOP), read.covered


def _base(p: Position) -> Base:
    ids = tuple(p.entry_order_ids) if len(p.entry_order_ids) == 1 else (p.first_entry_id,)
    opened = tuple((order_id, p.first_entry_qty) for order_id in ids)
    return Base(p.long, p.entry_prices, opened, p.contracts,
                tuple((price, order_id, None) for price, order_id in p.exits), p.entry_at, p.exit_at)


def _as_tracked(o: OrderRecord, source: OrderSource) -> Order:
    """An order of the file as tracking.py needs it. Its time is only its last change when the report is known to say
    so."""
    at = o.times[-1] if o.times and source.timing == T_LAST_CHANGE else None
    return Order(o.kind, o.prices, o.qty, o.status, at, o.order_id, trailing=o.trailing, stop_limit=o.stop_limit, ref=o)


def _targets(book: _Book, pi: int, f: _Found) -> tuple[tuple[float, ...], frozenset[float], str, str]:
    """(targets nearest first, the ones that filled, note, what needs a look)."""
    p, source = book.positions[pi], book.source
    columns = source.kind == "columns"
    lo, hi = min(p.entry_prices), max(p.entry_prices)
    centre = p.entry_price if p.entry_price is not None else (lo + hi) / 2
    entry, way = fmt_num(centre), "long" if p.long else "short"
    notes: list[str] = []
    checks: list[str] = []
    found: list[list] = []    # [price, the orders at that price]
    for o in f.limits:
        seen = _distinct(o.prices)
        if len(seen) != 1:
            why = (f"a take-profit order was moved ({_prices(seen)}), so its planned price isn’t known" if seen
                   else f"another limit order on row {o.line} couldn’t be read")
            notes.append(why)
            checks.append(why)
            continue
        price = seen[0]
        if not (price > hi if p.long else price < lo) or _same(price, hi if p.long else lo):
            if columns and not _same(lo, hi) and _between(price, lo, hi):
                notes.append(f"the take profit {fmt_num(price)} ({o.label}, row {o.line}) sits between your entry "
                             f"prices ({fmt_num(lo)} to {fmt_num(hi)}): not used")
            elif columns:
                side = "above" if price > centre else "below"
                notes.append(f"the take profit {fmt_num(price)} ({o.label}, row {o.line}) is "
                             f"{'at' if _same(price, centre) else side} the entry {entry} of a {way}: not used")
            else:
                notes.append(f"a {_name(o)} at {fmt_num(price)} isn’t beyond the entry, so it wasn’t counted "
                             "as a take profit")
            continue
        slot = next((s for s in found if _same(s[0], price)), None)
        if slot is None:
            found.append([price, [o]])
        else:
            slot[1].append(o)
    for why in f.refused_limits:
        notes.append(why)
        checks.append(why)
    for o in f.bad_limits:
        why = f"{'another' if found else 'a'} limit order on row {o.line} couldn’t be read"
        notes.append(why)
        checks.append(why)
    for why, look in f.odd:
        notes.append(why)
        if look:
            checks.append(why)
    found.sort(key=lambda s: abs(s[0] - centre))
    # One that was deleted while the trade was on only counts when there is nothing else.
    last = [t.ref for t in lasting(_base(p), [_as_tracked(o, source) for s in found for o in s[1]])]
    kept = [s for s in found if any(o is x for o in s[1] for x in last)]
    if kept and len(kept) < len(found):
        gone = [fmt_num(s[0]) for s in found if s not in kept]
        notes.append(f"{' · '.join(gone)} was cancelled while the trade was open, so it isn’t used")
        found = kept
    # More contracts than the trade had: one replaced another. When the ones that filled cover every contract, the
    # others are the ones replaced (as a 2-lot target deleted for two 1-lots), so the furthest can't be one of them.
    filled = [s for s in found if any(o.status == FILLED for o in s[1])]
    sizes = [o.qty for s in found for o in s[1]]
    if (not columns and filled and len(filled) < len(found) and None not in sizes and sum(sizes) > p.traded + EPS
            and sum(o.qty for s in filled for o in s[1] if o.status == FILLED) >= p.traded - EPS):
        gone = [fmt_num(s[0]) for s in found if s not in filled]
        notes.append(f"{' · '.join(gone)} {'was' if len(gone) == 1 else 'were'} replaced (the ones that filled cover "
                     f"every contract), so {'it isn’t' if len(gone) == 1 else 'they aren’t'} used")
        found = filled
    targets = tuple(s[0] for s in found)
    hit = frozenset(s[0] for s in found if any(o.status == FILLED for o in s[1]))
    if not found:
        if columns:
            head = f"no take profit for this trade in {source.label}"
        elif not p.timed and not notes:
            head = "the file gives no time for this trade, so orders can’t be matched to it"
        else:
            head = ". ".join(f.why_idle(LIMIT) or [f"no take-profit order for this trade in {source.label}"])
        return (), hit, ". ".join([head] + notes), ". ".join(checks)
    nearest = found[0]
    if len(found) >= 2 and not columns:
        by_order = {o.order_id for o in f.stops + f.limits if o.status == FILLED and o.order_id}
        sizes = [o.qty for s in found for o in s[1]]
        if (all(o.status == CANCELLED for o in nearest[1])
                and any(order_id not in by_order for _, order_id in p.exits)):
            checks.append(f"the nearest ({fmt_num(nearest[0])}) was a limit order that was cancelled (timed "
                          f"{fmt_clock(book.stamp(pi, nearest[1][0]))}); if it was only an attempt to get out, "
                          f"it wasn’t a take profit (the Take profit is the furthest, {fmt_num(found[-1][0])})")
        elif None not in sizes and sum(sizes) > p.traded + EPS:
            checks.append("these limit orders add up to more contracts than the trade had, so one replaced "
                          "another: check the Take profit")
    if columns:
        head = "from " + ", ".join(f"{o.label}, row {o.line}" for s in found for o in s[1])
        return targets, hit, ". ".join([head] + notes), ". ".join(checks)
    if len(found) == 1 and len(nearest[1]) == 1:
        o = nearest[1][0]
        how = "filled: target hit" if o.status == FILLED else f"timed {fmt_clock(book.stamp(pi, o))}"
        head = f"from your {_name(o)} order at {fmt_num(nearest[0])} ({_number(o)}{how})"
    else:
        listed = " · ".join(fmt_num(s[0]) + (" (filled)" if s[0] in hit else "") for s in found)
        head = f"from your limit orders at {listed}; the furthest from the entry is the Take profit"
    return targets, hit, ". ".join([head] + notes) + ". " + CAVEAT_TARGET, ". ".join(checks)


def _protect(book: _Book, pi: int) -> Protection:
    p, source = book.positions[pi], book.source
    skipped = _skip(p, source)
    if skipped:
        return Protection(stop_state=skipped[0], stop_note=skipped[1], target_note=skipped[1], risk_note=NO_RISK)
    f = _gather(book, pi)
    if f.broken:
        rows = row_words(f.broken + f.bound_lines)
        if rows.startswith("rows"):
            why = (f"{rows} overlap in time and were rebuilt as different trades, so their stop loss / take "
                   "profit columns can’t be assigned")
        else:
            why = (f"{rows} overlaps another row in time and was rebuilt as different trades, so its stop loss "
                   "/ take profit columns can’t be assigned")
        return Protection(stop_state=UNCLEAR, stop_note=why, target_note=why, risk_note=NO_RISK)
    stop, state, note, covered = _stop(book, pi, f)
    targets, hit, target_note, check = _targets(book, pi, f)
    target = targets[-1] if targets else None   # the furthest: see Protection.targets
    exact = p.entry_price if p.exact_entry is None else p.exact_entry
    risk, risk_note, _rr = risk_and_rr(p.root, exact, stop, target, p.contracts, p.traded, covered)
    rr = risk_and_rr(p.root, p.entry_price, stop, target, p.contracts, p.traded)[2]   # as the trade page works it out
    return Protection(stop=stop, stop_state=state, stop_note=note, targets=targets, targets_hit=hit,
                      target_note=target_note, target_check=check, risk=risk, risk_note=risk_note, rr=rr,
                      orders=tuple(_as_tracked(o, source) for o in f.stops + f.limits))


# ---- public ----------------------------------------------------------------------------------------------------

def match(positions, orders, source: OrderSource) -> list[Protection]:
    """One Protection per position, in order.

    Pass ALL positions of the file (open, doubtful, already in the journal) so neighbours can contest each
    other, and every OrderRecord of the file. Nothing is assigned on a guess: see the module text."""
    positions = list(positions)
    if source.kind == "none":
        return [Protection(stop_state=NO_SOURCE, stop_note=source.none_reason, target_note=source.none_reason,
                           risk_note=NO_RISK) for _ in positions]
    book = _Book(positions, orders, source)
    return [_protect(book, pi) for pi in range(len(positions))]


# ---- clocks (what trade_import asks before it trusts an Orders file's times) -------------------------------------

def _median(values: list[float]) -> float:
    values = sorted(values)
    mid = len(values) // 2
    return values[mid] if len(values) % 2 else (values[mid - 1] + values[mid]) / 2


def _resting(filled) -> list[float]:
    return [float(d) for kind, d in filled if kind in (STOP, LIMIT)]


def clock_check(filled) -> tuple[str, str]:
    """Are an Orders report's Timestamp and Fill Time columns on one clock?

    `filled`: one `(kind, seconds)` per FILLED order that has both cells, where kind is the OrderRecord kind and
    seconds = Fill Time − Timestamp exactly as the two cells are written on the order's row (for an order with
    several rows: its last row). Returns (SAME | DIFFERENT | UNKNOWN, sentence); the sentence is "" for SAME and
    otherwise the warning to show, and the report must then not be used for stops or targets."""
    filled = [(kind, float(d)) for kind, d in filled]
    market = [d for kind, d in filled if kind == MARKET]
    if market:
        m = _median(market)
        if -5 <= m <= 60:
            return SAME, ""
        gap = apart_words(abs(m)) if abs(m) >= 60 else f"{abs(m):g} seconds"
        return DIFFERENT, (f"The Orders report’s Timestamp and Fill Time columns are on different clocks ({gap} "
                           "apart), so order times can’t be trusted. No stop loss or take profit was read.")
    if filled and -5 <= min(d for _, d in filled) < 900:
        return SAME, ""
    why = ("an order’s Fill Time is earlier than its Timestamp" if filled and min(d for _, d in filled) < -5 else
           "no order filled within 15 minutes of its Timestamp")
    return UNKNOWN, ("The Orders report’s Timestamp column couldn’t be checked against its Fill Time column "
                     f"({why}), so order times can’t be trusted. No stop loss or take profit was read.")


def timing_of(filled) -> tuple[str, str]:
    """What an order's Timestamp means in this report: (T_LAST_CHANGE | T_UNKNOWN, the routine note).

    `filled`: the same `(kind, seconds)` list clock_check takes. Last change is proved by three filled STOP orders:
    they rested before filling, so a Timestamp equal to their fill time can only be their last change. A LIMIT
    order can fill the second it is placed, so it never proves it, but one that did rest can disprove it.
    T_PLACEMENT is never reported: an early Timestamp on a filled order proves nothing about a cancelled one."""
    resting = _resting(filled)
    if sum(1 for kind, _ in filled if kind == STOP) >= 3 and all(abs(d) <= 5 for d in resting):
        return T_LAST_CHANGE, ("Order times: Timestamp is each order’s last change (it equals the fill time on "
                               f"{len(resting)} resting orders).")
    note = ("Order times: the file doesn’t settle whether Timestamp is when an order was placed or when it last "
            "changed, so an order timed where two trades meet is left unassigned.")
    early = sum(1 for d in resting if d > 60)
    if early:
        note += (f" ({early} resting order{'s show' if early != 1 else ' shows'} a Timestamp well before "
                 f"{'their' if early != 1 else 'its'} fill)")
    return T_UNKNOWN, note


@dataclass(frozen=True)
class Anchors:
    """How an Orders file's clock sits against the journal's, proved by the orders both files hold."""
    refusal: str = ""                                        # non-empty: the Orders file can't be placed in time
    offsets: tuple[int, ...] = ()                            # seconds, Orders clock − journal clock (one or two)
    anchors: tuple[tuple[datetime, int, str], ...] = ()      # (Fill Time as written, offset, order id), by time

    @property
    def ok(self) -> bool:
        return not self.refusal

    def to_journal(self, stamp: datetime) -> tuple[datetime, datetime | None]:
        """A time as the Orders file writes it -> (journal time, the other reading or None).

        The offset is that of the nearest anchor at or before and at or after `stamp`. When the two differ (the
        clock changed in between) the first value is under the nearer anchor and the second under the other:
        they go in OrderRecord.times and OrderRecord.alt_times."""
        before = [a for a in self.anchors if a[0] <= stamp]
        after = [a for a in self.anchors if a[0] >= stamp]
        if not before and not after:
            raise ValueError("no anchors: this Orders file was refused")
        first = before[-1] if before else after[0]
        second = after[0] if after else before[-1]
        if first[1] == second[1]:
            return stamp - timedelta(seconds=first[1]), None
        if stamp - first[0] > second[0] - stamp:
            first, second = second, first
        return stamp - timedelta(seconds=first[1]), stamp - timedelta(seconds=second[1])


def anchor_offsets(shared) -> Anchors:
    """Work out an Orders file's clock from the orders that are also in the Fills file.

    `shared`: one `(order_id, written, journal)` per fill of every order present in both files, where `written`
    is the order's Fill Time exactly as the Orders file writes it (a naive datetime, no conversion) and `journal`
    is the journal time of that fill from the Fills file. A difference counts when it is within 2 seconds of a
    whole number of quarter hours; the files must agree on one offset, or on two exactly an hour apart (a
    daylight-saving change). An order is an anchor when it points at exactly one agreed offset."""
    by_order: dict[str, dict[int, datetime]] = {}
    for order_id, written, journal in shared:
        raw = (written - journal).total_seconds()
        snapped = round(raw / QUARTER_HOUR) * QUARTER_HOUR
        found = by_order.setdefault(order_id, {})
        if abs(raw - snapped) <= SNAP_SECONDS:
            found[snapped] = min(written, found.get(snapped, written))
    agreed = sorted({value for found in by_order.values() if len(found) == 1 for value in found})
    if not agreed:
        return Anchors(refusal="The Orders file’s times don’t line up with the Fills file, so its orders can’t "
                               "be placed in time. No stop loss or take profit was read.")
    if len(agreed) > 2 or (len(agreed) == 2 and agreed[1] - agreed[0] != 3600):
        return Anchors(refusal="The Orders file’s and the Fills file’s clocks don’t match. Download both again on the "
                               "same day. No stop loss or take profit was read.")
    anchors = []
    for order_id, found in by_order.items():
        usable = [value for value in found if value in agreed]
        if len(usable) == 1:
            anchors.append((found[usable[0]], usable[0], order_id))
    return Anchors(offsets=tuple(agreed), anchors=tuple(sorted(anchors)))
