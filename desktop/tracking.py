"""Order tracking: which stops and targets a position had, from the orders that protected it. The fill review and the CSV
imports both ask here, so the same orders give the same stop loss whichever way they came in.

Pure: no Qt, no database, no file. Which orders belong to a position is decided by each source (a picture of a table and a
file show different things), and so is the wording. What the orders then prove is decided here, once:
- the initial stop is the one in place when the position opened. Something has to say so: the order came with the entry,
  its number follows the entry's, or the first screenshot of the open position saw it. One known to have come later never is.
- a table shows each order's LAST price, so a price nobody saw earlier is only "the last price".
- what can't be proved stays blank.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

from config import FILL_POINT_VALUES, fmt_num
from positions import EPS, Position, average

STOP, LIMIT = "stop", "limit"
PROVED, SEEN, LAST, UNCLEAR = "proved", "seen", "last price", "unclear"        # how certain a value is, best first
CERTAINTY = {PROVED: 3, SEEN: 2, LAST: 1, UNCLEAR: 0}
# What the stops say (StopRead.code)
FOUND, NONE, TRAILING, SEVERAL, AT_ENTRY, BETWEEN, WINNING, PAST, LATER, ABSENT = \
    "found", "none", "trailing", "several", "at entry", "between", "winning", "past", "later", "absent"
LOOK = "entry"                       # Sighting.kind of a position's own row: a screenshot saw it open, every order listed
UNKNOWN_END = "last seen working"    # Order.status of one that isn't listed any more: what became of it isn't known
LEAD = timedelta(seconds=5)          # a bracket can show a time a few seconds after the entry it came with
END = timedelta(seconds=2)           # what is cancelled because the position closed is cancelled within this
BY_HAND = timedelta(seconds=10)      # orders cancelled one after another, just before closing by hand
LONG_DIGITS, NEXT_NUMBERS = 8, 2     # a broker's own order numbers; a bracket's two orders take the next two


# ---- shapes ----------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Sighting:
    """One order as one screenshot saw it. `position`: the open position it protected then, "" for none."""
    account: str
    contract: str
    order_id: str
    seen_at: datetime            # when the screenshot arrived (journal time)
    side: str
    type_text: str
    kind: str
    status: str
    price: float | None
    qty: float | None
    filled: float | None
    at: datetime | None          # the row's own time: the order's last change
    position: str = ""

    @property
    def working(self) -> bool:
        return bool(re.search(r"working|pending", self.status, re.I))


@dataclass(frozen=True)
class Order:
    """A stop or limit order that closes the position, as the source last showed it."""
    kind: str
    prices: tuple[float, ...]        # every price it is known to have had; the last is where it ended
    qty: float | None = None
    status: str = ""                 # "filled" / "cancelled" / "working" / UNKNOWN_END / "stated" (a CSV file's cell)
    at: datetime | None = None       # its last change; None when the source doesn't say
    order_id: str = ""
    filled: float | None = None
    bracket: bool = False            # a bracket's Take Profit / Stop Loss, not a plain order
    entry_id: str = ""               # (bracket) the entry order it came with; "" when that isn't listed
    trailing: bool = False
    stop_limit: bool = False
    seen: tuple[Sighting, ...] = ()  # what screenshots saw of it while the position was open, oldest first
    ref: object = field(default=None, compare=False)   # the source's own record

    @property
    def price(self) -> float | None:
        return self.prices[-1] if self.prices else None

    @property
    def sighting(self) -> Sighting | None:
        """The earliest one that shows it in place."""
        return next((s for s in self.seen if s.working and s.price), None)


@dataclass(frozen=True)
class Base:
    """What the stops are judged against."""
    long: bool
    entry_prices: tuple[float, ...]              # oldest first
    opened: tuple[tuple[str, float | None], ...]   # (order, quantity) of each entry order, "" when not known
    contracts: float
    exits: tuple[tuple[float, str, datetime | None], ...]    # (price, order, time) of each exit
    entry_at: datetime | None = None
    exit_at: datetime | None = None
    first_look: datetime | None = None           # the first screenshot that saw it open, with every order listed

    @property
    def entry_qty(self) -> float | None:
        """What the first entry order opened."""
        return self.opened[0][1]


@dataclass(frozen=True)
class Leg:
    price: float
    qty: float | None
    order_id: str = ""


@dataclass(frozen=True)
class Target:
    price: float
    qty: float | None
    filled: float | None             # None: the source doesn't say
    order_id: str = ""
    # Cancelled while the trade was still on, unless that was only to close it (trade_exits.told settles that). None: it
    # can't be said, or it was no target.
    dropped: bool | None = field(default=False, compare=False)


@dataclass(frozen=True)
class Exit:
    key: str                         # the fill's key
    price: float
    qty: float
    at: datetime
    pnl: float | None                # before commissions; None for a contract with no known value
    r: float | None = None
    side: str = field(default="", compare=False)   # "buy" / "sell"; not kept with the trade
    order_id: str = field(default="", compare=False)
    how: str = field(default="", compare=False)    # what closed it (trade_exits.told); "" when nothing says


@dataclass
class StopRead:
    """The stop loss the position was entered with, or why it isn't known."""
    code: str = NONE
    price: float | None = None       # the quantity-weighted average of `legs`
    legs: tuple[Leg, ...] = ()
    state: str = UNCLEAR
    covered: float | None = None     # how many contracts the stops covered at the start; None: not known
    orders: tuple[Order, ...] = ()   # the orders it was read from
    past: float | None = None        # (PAST) where the position was closed
    prices: tuple[float, ...] = ()   # (SEVERAL) every price
    with_entry: bool = False         # something ties it to the entry; False: it is simply the only stop there was


@dataclass
class Track:
    """All that the orders and fills show of one position."""
    initial: tuple[Leg, ...] = ()
    stop: float | None = None        # the initial stop loss
    state: str = UNCLEAR
    method: str = ""                 # how the initial stop is known, or why it isn't
    final: tuple[Leg, ...] = ()
    moved: bool | None = None        # None: can't be told
    moved_from: datetime | None = None   # set when only "between two times" is known
    moved_at: datetime | None = None
    targets: tuple[Target, ...] = ()
    exits: tuple[Exit, ...] = ()
    risk: float | None = None
    size: str = ""                   # what was held, "2 from 4100": a risk worked out for another size is no use
    later: tuple[float, ...] = ()    # stops known not to be where it started: set later, or moved there
    read: StopRead = field(default_factory=StopRead, repr=False, compare=False)   # what the stops said, for the wording

    @property
    def pnl(self) -> float | None:
        return _total([x.pnl for x in self.exits])

    @property
    def not_first(self) -> list[float]:
        """Where its stop has been that isn't where it started."""
        first = [leg.price for leg in self.initial]
        return [p for p in (*(leg.price for leg in self.final), *self.later) if not any(same(p, at) for at in first)]

    @property
    def r(self) -> float | None:
        return None if not self.risk or self.pnl is None else self.pnl / self.risk

    def with_risk(self, risk: float | None) -> Track:
        """The same with the dollars at risk, and so each exit's R."""
        return replace(self, risk=risk, exits=tuple(
            replace(x, r=x.pnl / risk if risk and x.pnl is not None else None) for x in self.exits))


def _total(values: list) -> float | None:
    return None if not values or None in values else round(sum(values), 2)


def same(a: float, b: float) -> bool:
    """Two prices are the same when they differ by no more than float noise."""
    return abs(a - b) <= EPS * max(1.0, abs(a))


def distinct(prices) -> list[float]:
    out: list[float] = []
    for v in prices:
        if not any(same(v, seen) for seen in out):
            out.append(v)
    return out


def base(p: Position, first_look: datetime | None = None) -> Base:
    opened: dict[str, float] = {}
    for f in p.entries if p.entries[0].order_id else p.entries[:1]:
        opened[f.order_id] = opened.get(f.order_id, 0) + f.qty
    return Base(p.direction == "long", tuple(f.price for f in p.entries), tuple(opened.items()), p.contracts,
                tuple((f.price, f.order_id, f.at) for f in p.exits), p.entries[0].at,
                p.exits[-1].at if p.complete and p.exits else None, first_look)


# ---- the stop the position was entered with ----------------------------------------------------------------------

def _number(order_id: str) -> int | None:
    return int(order_id) if order_id.isdigit() and len(order_id) >= LONG_DIGITS else None


def follows(order_id: str, entry_id: str) -> bool:
    """Is it numbered straight after an entry order, as the two orders of its bracket are?"""
    number, entry = _number(order_id), _number(entry_id)
    return number is not None and entry is not None and 0 < number - entry <= NEXT_NUMBERS


def _came_with(p: Base, o: Order) -> int | None:
    """Which of the entries the order was placed with (0 = the first); None when nothing says."""
    ids = [order_id for order_id, _qty in p.opened]
    if o.entry_id:
        return ids.index(o.entry_id) if o.entry_id in ids else None
    if o.bracket and len(p.entry_prices) == 1 and _number(o.order_id) is None:
        return 0
    return next((n for n, entry in enumerate(ids) if follows(o.order_id, entry)), None)


def began_at(entry_at: datetime | None, o: Order) -> tuple[float | None, str]:
    """(the earliest price known, how certain). A row last changed at the entry shows the price the order had then."""
    s = o.sighting
    if s is None:
        return o.price, LAST
    return s.price, PROVED if entry_at is not None and s.at is not None and s.at <= entry_at + LEAD else SEEN


def _came_later(p: Base, o: Order) -> bool:
    """Wasn't it listed yet when a screenshot first saw the position open?"""
    return p.first_look is not None and not any(s.seen_at <= p.first_look for s in o.seen)


def _ended_early(p: Base, o: Order) -> bool:
    """Was it cancelled while the position was still open?"""
    return o.status == "cancelled" and o.at is not None and (p.exit_at is None or o.at < p.exit_at - END)


def stood(p: Base, o: Order) -> bool:
    """Did a target fill, or was it still in place when the position closed (or is it now)? One that isn't listed any more
    wasn't: what the close cancelled is listed with it."""
    if o.status == "filled" or o.filled or (o.order_id and any(o.order_id == hit for _price, hit, _at in p.exits)):
        return True
    return not _ended_early(p, o) and (o.status != UNKNOWN_END or p.exit_at is None)


def lasting(p: Base, limits: list[Order]) -> list[Order]:
    """The targets that count: those that stood. When all were deleted first, the last ones to go: one deleted before
    those had been replaced."""
    if kept := [o for o in limits if stood(p, o)]:
        return kept
    ends = [o.at for o in limits if _ended_early(p, o)]
    return [o for o in limits if _ended_early(p, o) and o.at >= max(ends) - BY_HAND] or limits


def _covering(p: Base, stops: list[Order]) -> list[float]:
    """How many contracts the stops covered side by side. Those cancelled at one moment mid-trade were in place
    together, and so were those that lasted; the two can have followed one another."""
    together: dict[datetime | None, float] = {}
    for o in stops:
        ended = o.at if _ended_early(p, o) else None
        ended = next((t for t in together if t and ended and abs(t - ended) <= END), ended)
        together[ended] = together.get(ended, 0) + (o.qty or 0)
    return list(together.values())


def _quantity(p: Base, o: Order, alone: bool) -> float | None:
    """What it covered at the start. An order's last quantity can be more (the position grew) or less. `alone`: no other
    bracket came with the entry, so it covered all of that; less is left once part of the position has closed, or has
    been given a stop of its own."""
    s = o.sighting
    qty = s.qty if s is not None and s.qty else o.qty
    if p.entry_qty is None:
        return qty
    if alone and o.bracket:
        return p.entry_qty
    return None if qty is None else min(qty, p.entry_qty)


def _from_the_start(p: Base, stops: list[Order]) -> list[Order]:
    """The stops that something shows were in place when the position opened; none when nothing does. `stops`: those
    that can have been."""
    full = lambda found: p.entry_qty is not None and sum(o.sighting.qty or 0 for o in found) >= p.entry_qty - EPS
    proved = [o for o in stops if began_at(p.entry_at, o)[1] == PROVED]
    if proved and (len(proved) == len(stops) or full(proved)):
        return proved
    if all(o.sighting for o in stops):   # else one had ended before any screenshot: what was seen can have replaced it
        if came := [o for o in stops if o.bracket and _came_with(p, o) == 0]:
            return came                  # a plain one beside it came later
        # Plain ones at different prices: one can have been added later, by making the other smaller.
        return stops if len(distinct(o.sighting.price for o in stops)) == 1 else []
    entry = _number(p.opened[0][0])
    numbered = sorted((o for o in stops if entry and (_number(o.order_id) or 0) > entry),
                      key=lambda o: _number(o.order_id))
    if not numbered:
        return [o for o in stops if o.bracket and _came_with(p, o) == 0]
    first = numbered[0]                  # whatever was placed after it can have replaced it
    if _came_with(p, first) != 0:
        return []
    beside = [o for n, o in enumerate(numbered) if o.bracket == first.bracket and _came_with(p, o) == 0
              and _number(o.order_id) == _number(first.order_id) + n]
    followed = len(_covering(p, beside)) > 1      # one outlived another, so it can have been alone at first
    covered = _quantity(p, first, followed or len(beside) == 1)
    return [first] if covered is None or p.entry_qty is None or covered >= p.entry_qty - EPS else beside


def _side_by_side(p: Base, stops: list[Order], legs: tuple[Leg, ...]) -> bool:
    """Were stops at different prices in place together? One screenshot saw them all, or they are one entry's brackets that
    share what it opened between them and none outlived another. Otherwise one can have followed the other."""
    if any(leg.qty is None for leg in legs):
        return False
    total, opened = sum(leg.qty for leg in legs), p.entry_qty or p.contracts
    if all(o.sighting for o in stops):
        return total <= opened + EPS
    return (all(o.bracket and _number(o.order_id) for o in stops) and abs(total - opened) <= EPS
            and len(_covering(p, stops)) == 1)


def _closed_past(p: Base, stops: list[Order], price: float) -> float | None:
    """The price a fill closed at beyond the stop, when that wasn't the stop itself filling (which can slip): then the
    stop wasn't in place for the whole trade. A stop limit can be jumped over, and a file's cell isn't an order."""
    if any(o.stop_limit or o.status == "stated" for o in stops):
        return None
    for x, order_id, _at in p.exits:
        stopped = any(o.order_id == order_id if o.order_id and order_id else o.status != "cancelled" for o in stops)
        if not stopped and not same(x, price) and (x < price) == p.long:
            return x
    return None


def _side(p: Base, price: float, known: bool) -> str:
    """FOUND when the price can be the stop the position was entered with, else what is wrong with it. One known to have
    been in place at the start only has to be beyond the first entry."""
    entries = p.entry_prices[:1] if known else p.entry_prices
    lo, hi = min(entries), max(entries)
    if (price < lo if p.long else price > hi) and not same(price, lo if p.long else hi):
        return FOUND
    between = (price > lo or same(price, lo)) and (price < hi or same(price, hi))
    return WINNING if not between else AT_ENTRY if same(lo, hi) else BETWEEN


def initial_stop(p: Base, stops: list[Order], stated: float | None = None) -> StopRead:
    """The stop loss the position was entered with. `stated`: the Stop Loss column of the order that opened it. That
    column shows where the bracket's stop is now: it follows the stop when it is dragged (seen in a real table). So it
    proves nothing about the start, and only stands in when no stop order is known, as a last price that covers what
    the first entry order opened (its bracket says nothing of what later entries added)."""
    stops = [o for o in stops if o.price or o.trailing]
    if not stops:
        if stated is None:
            return StopRead()
        return StopRead(FOUND, stated, (Leg(stated, p.entry_qty),), LAST, p.entry_qty, with_entry=True)
    added = [o for o in stops if _came_with(p, o)]                 # came with a later entry
    own = [o for o in stops if o not in added]
    can_be = [o for o in own if not _came_later(p, o)]
    if not can_be:
        return StopRead(ABSENT if own else LATER, orders=tuple(own or added))
    first = _from_the_start(p, can_be)
    used = first or can_be
    if any(o.trailing and not o.sighting for o in used):
        return StopRead(TRAILING, orders=tuple(o for o in used if o.trailing))
    began = [began_at(p.entry_at, o) for o in used]
    prices = distinct(v for o, (price, state) in zip(used, began) for v in (o.prices if state == LAST else (price,)))
    legs = tuple(Leg(price, _quantity(p, o, len(first) == 1), o.order_id) for o, (price, _state) in zip(used, began))
    state = min((state for _price, state in began), key=CERTAINTY.get)
    price = prices[0]
    if len(prices) > 1:
        if not first or not _side_by_side(p, used, legs):
            return StopRead(SEVERAL, orders=tuple(used), prices=tuple(prices))
        price = round(sum(leg.price * leg.qty for leg in legs) / sum(leg.qty for leg in legs), 6)
    read = StopRead(_side(p, price, state == PROVED), price, legs, state, _covered(p, stops, used, legs, price),
                    tuple(used), with_entry=bool(first))
    if read.code == FOUND and state == LAST and len(used) == len(stops) \
            and (past := _closed_past(p, stops, price)) is not None:
        read.code, read.past = PAST, past
    return read


def _covered(p: Base, stops: list[Order], used: list[Order], legs: tuple[Leg, ...], price: float) -> float | None:
    """How many contracts were protected at the initial stop's price; None when that isn't known. What it covered at the
    start counts. When the position then grew, so do the same order made bigger and others at that price."""
    if any(leg.qty is None for leg in legs):
        return None
    together = len(distinct(leg.price for leg in legs)) > 1 or all(o.sighting for o in used)
    start = (sum(leg.qty for leg in legs) if together else
             max(_covering(p, [replace(o, qty=leg.qty) for o, leg in zip(used, legs)])))
    if p.entry_qty is None or p.contracts <= p.entry_qty + EPS or start < p.entry_qty - EPS:
        return start
    if any(o.status == UNKNOWN_END for o in used):
        return None
    there = [o for o in stops if o in used or (o.price and same(o.price, price))]
    later = sum(o.qty or 0 for o in there if _came_with(p, o))
    return max(start + later, *_covering(p, there))


# ---- what became of it -------------------------------------------------------------------------------------------

def _final(p: Base, stops: list[Order]) -> list[Order]:
    """The stops that filled, or were still in place when the position closed (or are now). One cancelled earlier was
    replaced, or went with a target that filled."""
    hit = {order_id for _price, order_id, _at in p.exits if order_id}
    if len(stops) == 1 and stops[0].at is None:
        return stops
    return [o for o in stops if o.status in ("filled", "working") or (o.order_id and o.order_id in hit)
            or (o.status != UNKNOWN_END and p.exit_at is not None and o.at is not None and o.at >= p.exit_at - END)]


def _dragged(p: Base, o: Order) -> tuple[datetime | None, datetime | None] | None:
    """When the order was first dragged to another price, as _moved gives it; None when nothing shows that it was."""
    last = None
    for s in o.seen:
        if not s.price:
            continue
        if last is not None and not same(s.price, last.price):   # a row's time is also that of a changed quantity
            exact = s.working and s.at is not None and s.qty == last.qty
            return None if exact else last.seen_at, s.at or s.seen_at
        last = s
    if last is not None and o.price and not same(o.price, last.price):
        return last.seen_at, o.at or p.exit_at
    return None


def _own_stop(p: Base, o: Order, entries: list) -> bool | None:
    """Was it placed with a later entry, for what that added and no more? None: its number allows it, but it can have
    been placed by hand at any time since."""
    n = _came_with(p, o)
    if not n or (o.qty is not None and o.qty > p.opened[n][1] + EPS):
        return False
    added = next(f.at for f in entries if f.order_id == p.opened[n][0])
    then = any(t is not None and t <= added + LEAD for t in (o.at, *(s.at for s in o.seen)))
    return True if o.bracket or then else None


def _uncovered(p: Position, at: Base, o: Order, stops: list[Order]) -> bool:
    """Was some of the position left without a stop when this one was cancelled?"""
    if not _ended_early(at, o):
        return False
    held = sum(f.qty for f in p.entries if f.at <= o.at) - sum(f.qty for f in p.exits if f.at <= o.at + END)
    over = lambda x: x.at is not None and x.at <= o.at + END and (x.status == "filled" or _ended_early(at, x))
    left = [x for x in stops if x.status != UNKNOWN_END and not over(x)]
    return sum(x.qty or 0 for x in left) < held - EPS


def _moved(p: Base, read: StopRead, stops: list[Order],
           position: Position) -> tuple[bool | None, datetime | None, datetime | None]:
    """(was the stop moved, and when: between two times, or exactly at the second when the first is None)."""
    if read.code in (AT_ENTRY, WINNING):
        return True, p.entry_at, read.orders[0].at
    if read.code != FOUND:
        return (True if read.code == TRAILING else None), None, None
    for o in read.orders:
        if (when := _dragged(p, o)) is not None:
            return True, *when
    began: dict[float, float] = {}
    for leg in read.legs:
        began[leg.price] = began.get(leg.price, 0) + (leg.qty or 0)
    # Another order at another price, or (two stops at first) one that took over the other's contracts as well.
    own = {id(o): _own_stop(p, o, position.entries) for o in stops}
    elsewhere = [o for o in stops if o not in read.orders and o.price and not own[id(o)]
                 and (not any(same(o.price, v) for v in began)
                      or (len(began) > 1 and o.qty and o.qty > began.get(o.price, 0) + EPS))]
    if (elsewhere and all(own[id(o)] is None for o in elsewhere)
            and not any(_ended_early(p, o) or o.status == UNKNOWN_END for o in read.orders)):
        return None, None, None   # the first stop stayed: these can be for what was added
    if elsewhere:   # it replaced the first stop: some time after that was cancelled, as it can have been dragged too
        by = min((o.at for o in elsewhere if o.at), default=p.exit_at)
        ended = [o.at for o in read.orders if _ended_early(p, o) and (by is None or o.at <= by)]
        return True, min(ended, default=p.entry_at), by
    kept = read.orders or stops
    stayed = kept and not any(o.status == UNKNOWN_END or _uncovered(position, p, o, stops) for o in kept)
    return (False if read.state == PROVED and stayed else None), None, None


def _targets(p: Position, at: Base, limits: list[Order]) -> tuple[Target, ...]:
    hit: dict[str, float] = {}
    for f in p.exits:
        if f.order_id:
            hit[f.order_id] = hit.get(f.order_id, 0) + f.qty
    out = []
    for n, o in enumerate(limits):
        if o.price is None or (o.status == "stated" and any(x.price and same(x.price, o.price) for x in limits[:n])):
            continue                     # (each row of a file says its trade's target again)
        filled = hit.get(o.order_id) if o.order_id else None
        if filled is None and o.status != "stated":
            filled = 0.0 if o.order_id else o.filled if o.filled is not None else o.qty if o.status == "filled" else 0.0
        out.append(Target(o.price, o.qty, filled, o.order_id, not filled and _ended_early(at, o)))
    way = 1 if p.direction == "long" else -1
    return tuple(sorted(out, key=lambda t: t.price * way))   # nearest first


def _exits(p: Position) -> tuple[Exit, ...]:
    """Each exit fill and what it made: its own distance from the average entry. They add up to the trade's P/L."""
    value, entry = FILL_POINT_VALUES.get(p.root), average(p.entries)
    way = 1 if p.direction == "long" else -1
    return tuple(Exit(f.key, f.price, f.qty, f.at, None if value is None or entry is None else
                      round((f.price - entry) * way * f.qty * value, 6), side=f.side, order_id=f.order_id)
                 for f in p.exits)


METHODS = {PROVED: "in place when the trade opened", SEEN: "seen while the trade was open",
           LAST: "placed with the entry, at its last price"}
ONLY_STOP = "the only stop there was, at its last price"
COLUMN = "the Stop Loss column of the entry order, at its price then"
WHY_NOT = {NONE: "no stop order", TRAILING: "a trailing stop: only where it ended is shown",
           SEVERAL: "several stops, and nothing says which was there at the start",
           AT_ENTRY: "the stop ended at the entry: it was moved",
           BETWEEN: "the stop is between the entry prices",
           WINNING: "the stop ended on the winning side of the entry: it was moved",
           PAST: "the trade closed past the stop, so it wasn’t in place all along",
           LATER: "the only stop came with a later entry",
           ABSENT: "there was no stop yet when the trade was first seen"}


def track(p: Position, orders, stated: float | None = None, unclear: str = "",
          first_look: datetime | None = None) -> Track:
    """What `orders` (the stops and limits that protected it, chosen by the source) prove about a position. `unclear`:
    why the source can't vouch for the stops; then no stop is recorded at all. `first_look`: as Base.first_look."""
    if not p.entries:
        return Track(exits=_exits(p), method="the fills that opened the trade aren’t known")
    at = base(p, first_look)
    orders = list(orders)
    stops = [o for o in orders if o.kind == STOP]
    out = Track(targets=_targets(p, at, [o for o in orders if o.kind == LIMIT]), exits=_exits(p), method=unclear,
                size=f"{fmt_num(p.traded)} from {fmt_num(round(average(p.entries), 4))}")
    if unclear:
        return out
    read = out.read = initial_stop(at, stops, stated)
    if read.code == FOUND:
        out.initial, out.stop, out.state = read.legs, read.price, read.state
        out.method = (COLUMN if not read.orders else
                      METHODS[read.state] if read.with_entry or read.state != LAST else ONLY_STOP)
        if len(distinct(leg.price for leg in read.legs)) > 1:
            out.method = f"average of {len(read.legs)} stops; {out.method}"
    else:
        out.method = WHY_NOT[read.code]
        if read.code != SEVERAL:         # (then one of them is where it started)
            out.later = tuple(o.price for o in read.orders if o.price)
    out.final = tuple(Leg(o.price, o.qty, o.order_id) for o in _final(at, stops) if o.price)
    out.moved, out.moved_from, out.moved_at = _moved(at, read, stops, p)
    return out


def under_stored_keys(track: Track, stored) -> Track:
    """The same with each exit named by the key its fill has on the trade: the same fill gets another key from a file
    than from a screenshot. `stored`: the trade's fills, with fill_key, side, qty and price."""
    free = {r["fill_key"]: r for r in stored}
    exits = {n: x for n, x in enumerate(track.exits)}
    for n, x in exits.items():
        free.pop(x.key, None)
    for n, x in exits.items():
        if x.side and not any(r["fill_key"] == x.key for r in stored):
            key = next((k for k, r in free.items() if r["side"] == x.side and abs(r["qty"] - x.qty) <= EPS
                        and same(r["price"], x.price)), None)
            if key is not None:
                del free[key]
                exits[n] = replace(x, key=key)
    return replace(track, exits=tuple(exits.values()))


def keep_best(old: Track | None, new: Track) -> Track:
    """What to store when a trade is read again. A table or file that shows less than before (its orders have scrolled
    away) never takes away what was already known, as long as it is still true."""
    if old is None:
        return new
    out = replace(new)
    size = lambda t: sum(x.qty for x in t.exits)
    known = lambda t: (bool(t.initial), CERTAINTY[t.state], t.method != ONLY_STOP)
    if known(old) > known(new):
        out.initial, out.stop, out.state, out.method = old.initial, old.stop, old.state, old.method
        out.risk = old.risk if old.size == new.size else None
    current = size(new) <= size(old) + EPS     # else more has closed since, and the stop can have been moved meanwhile
    if current and not new.final:
        out.final = old.final
    out.later = new.later or old.later
    if new.moved is None and (old.moved or current):
        out.moved, out.moved_from, out.moved_at = old.moved, old.moved_from, old.moved_at
    if len(old.targets) > len(new.targets):
        hit = lambda t: sum(x.qty for x in new.exits if t.order_id and x.order_id == t.order_id) or None
        # What has closed since can have hit one: only its order number tells.
        out.targets = old.targets if current else tuple(
            t if t.filled else replace(t, filled=hit(t)) for t in old.targets)
    else:   # a file can't always say whether a target was cancelled early: a screenshot that could has
        was = {t.order_id: t.dropped for t in old.targets if t.order_id and (current or t.dropped)}
        out.targets = tuple(replace(t, dropped=was.get(t.order_id)) if t.dropped is None else t for t in new.targets)
    worth = lambda t: sum(x.qty * x.price for x in t.exits)
    # The same fills stay under the keys they have.
    if size(old) > size(new) + EPS or (abs(size(old) - size(new)) <= EPS and same(worth(old), worth(new))):
        out.exits = tuple(x if x.how else replace(x, how=next(
            (y.how for y in new.exits if y.how and y.qty == x.qty and same(y.price, x.price)), "")) for x in old.exits)
    return out.with_risk(out.risk)
