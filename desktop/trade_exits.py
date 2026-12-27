"""How a trade went: what its exits were, told the way a trader would. One place for every route (the fill review, the CSV
imports, the trade page), so the same fills always give the same partials, outcome and words.

Pure: no Qt, no database, no file. It only knows exits that really happened. Planned targets are never exits: those that
weren't reached are named as such.

What counts as ONE exit:
- everything one order closed, in however many pieces it filled;
- stops placed at one price that filled at the same moment (the position was stopped out), whatever each slipped to;
- what you closed by hand at the same moment;
- take profits next to each other at one price.
Anything else is an exit of its own. Where nothing says what closed it, the same moment at about the same price is one.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

import tracking
from config import fmt_num, money
from positions import EPS, Position, average

TARGET, STOP, EVEN, HAND = "target", "stop", "even", "hand"      # tracking.Exit.how; "" when nothing says
OUTCOMES = {TARGET: "tp", STOP: "sl", EVEN: "be", HAND: "manual", "": ""}        # -> a key of config.EXIT_OUTCOMES
SLIP = 0.0001                        # of the price: 0.4 in gold, 2.5 in the Nasdaq. Closer than that is the same level
CLOSING = timedelta(minutes=1)       # targets taken off this shortly before the last exit went with it


def _near(a: float, b: float) -> bool:
    return abs(a - b) <= SLIP * abs(a)


def _winning(p: Position, price: float) -> bool:
    entry = average(p.entries)
    return not tracking.same(price, entry) and (price > entry) == (p.direction == "long")


def _how(p: Position, f, orders: list[tracking.Order]) -> str:
    """What closed this fill, from the order that did."""
    own = [o for o in orders if (o.order_id == f.order_id if f.order_id else
                                 not o.order_id and o.status == "filled" and o.at == f.at)]
    if not own or len({o.kind for o in own}) > 1:
        return ""
    o = own[0]
    if o.kind == tracking.LIMIT:     # one that made nothing, a bracket's too, was moved there to get out
        return TARGET if _winning(p, f.price) else HAND
    if o.kind == tracking.STOP:      # where it was placed counts, not how far it slipped
        return EVEN if _near(o.price or f.price, average(p.entries)) else STOP
    return HAND if o.kind == "market" else ""


def _targets(p: Position, targets, exits, orders: list[tracking.Order]) -> tuple[tracking.Target, ...]:
    """The targets in the order a trader counts them: those hit, as they were hit, then the rest, nearest first. Whether
    each was still meant at the end is in `dropped`; None when that can't be said, or it was no target at all (last)."""
    hit = [x.order_id for x in exits]
    own = {o.order_id: o for o in orders if o.order_id and any(o.order_id == t.order_id for t in targets)}
    out = []
    for t in targets:
        o, dropped = own.get(t.order_id), t.dropped
        if not _winning(p, t.price) or (not t.filled and o and o.status == "cancelled" and o.at is None):
            dropped = None
        elif dropped and o and p.complete and o.at >= p.exits[-1].at - CLOSING:
            dropped = any(x.at and x.at > o.at + tracking.END for x in own.values())     # another took its place
        out.append(replace(t, dropped=dropped))
    counted = iter(sorted((t for t in out if t.dropped is False),
                          key=lambda t: hit.index(t.order_id) if t.order_id and t.order_id in hit else len(hit)))
    return (*(next(counted) if t.dropped is False else t for t in out if t.dropped is not None),
            *(t for t in out if t.dropped is None))


def told(track: tracking.Track, p: Position, orders) -> tracking.Track:
    """The same with what closed each exit. `orders`: every order that can have closed some of it, market orders too."""
    if not p.entries:
        return track
    orders = list(orders)
    hows = {f.key: _how(p, f, orders) for f in p.exits}
    # In one second, a target is reached before the stop: what closes a position is the last of it.
    exits = tuple(sorted((replace(x, how=hows.get(x.key, "")) for x in track.exits),
                         key=lambda x: (x.at, x.how != TARGET)))
    return replace(track, exits=exits, targets=_targets(p, track.targets, exits, orders))


@dataclass(frozen=True)
class Part:
    """One exit, as a trader would count it."""
    price: float
    qty: float
    pnl: float | None                # before commissions; None for a contract with no known value
    at: datetime
    how: str
    target: int = 0                  # which take profit it was, when there were several
    source: str = field(default="", compare=False)   # "Screenshot" / "Imported": where its fills came from


def planned(track: tracking.Track) -> list[float]:
    """The take-profit prices that stood, in the order they count: what "take profit 1" and "2" are."""
    return tracking.distinct(t.price for t in track.targets if t.dropped is False)


@dataclass(frozen=True)
class PlannedTarget:
    """One take profit of a trade that had several: the plan for its partials, whether or not it was followed."""
    name: str                    # "Take profit 1", "Take profit 2"… as story() numbers them
    price: float
    qty: float | None            # None: not every order at this price said its size
    state: str                   # "Hit", "Not hit", "1 of 2 filled", …


def plan(track: tracking.Track) -> list[PlannedTarget]:
    """The take profits that stood, when there were several (a cancelled one is never part of the plan): each one's
    price, contracts and whether it was hit. Empty for a trade with one take profit or none."""
    levels = planned(track)
    if len(levels) < 2:
        return []
    out = []
    for n, level in enumerate(levels, 1):
        orders = [t for t in track.targets if t.dropped is False and tracking.same(t.price, level)]
        qty = None if any(t.qty is None for t in orders) else sum(t.qty for t in orders)
        by_hand = any(x.how == HAND and x.order_id and x.order_id in {t.order_id for t in orders} for x in track.exits)
        if any(t.filled is None for t in orders):
            state = "Not known whether it was hit"
        elif (filled := sum(t.filled for t in orders)) <= EPS:
            state = "Not hit"
        elif by_hand:
            state = "Filled to close by hand, not as a take profit"
        elif qty is None or filled >= qty - EPS:
            state = "Hit"
        else:
            state = f"{fmt_num(filled)} of {fmt_num(qty)} filled"
        out.append(PlannedTarget(_target_name(n).capitalize(), level, qty, state))
    return out


def parts(track: tracking.Track) -> list[Part]:
    """The exits that happened, in the order they were finished."""
    placed = {o.order_id: o.price for o in (*track.final, *track.targets) if o.order_id}
    level = lambda x: placed.get(x.order_id, x.price)     # where its order was, not how far that slipped

    def one_exit(a: tracking.Exit, b: tracking.Exit) -> bool:
        if a.how == b.how == TARGET:
            return tracking.same(a.price, b.price)
        alike = a.how == b.how or {a.how, b.how} <= {STOP, EVEN}
        return alike and abs(b.at - a.at) <= tracking.END and (a.how == HAND or _near(level(a), level(b)))

    groups: list[list[tracking.Exit]] = []
    for x in track.exits:
        group = next((g for g in groups if x.order_id and any(y.order_id == x.order_id for y in g)), None)
        if group is None and groups and one_exit(groups[-1][-1], x):
            group = groups[-1]
        if group is None:
            groups.append([x])
        else:
            group.append(x)
    levels, out = planned(track), []
    for g in sorted(groups, key=lambda g: g[-1].at):
        hows = {x.how for x in g}
        how = hows.pop() if len(hows) == 1 else STOP
        number = next((n for n, v in enumerate(levels, 1) if tracking.same(v, level(g[0]))), 0)
        out.append(Part(round(average(g), 6), sum(x.qty for x in g),
                        None if any(x.pnl is None for x in g) else sum(x.pnl for x in g), g[-1].at, how,
                        number if how == TARGET and len(levels) > 1 else 0,
                        "Imported" if all(x.key.startswith("csv:") for x in g) else "Screenshot"))
    return out


def _target_name(n: int) -> str:
    return f"take profit {n}" if n else "take profit"


def words(p: Part) -> str:
    """What closed it."""
    won = p.how == STOP and (p.pnl or 0) > 0
    return {TARGET: _target_name(p.target), STOP: "stop, in profit" if won else "stop", EVEN: "stop, break-even",
            HAND: "closed by hand", "": ""}[p.how]


def shown(price: float) -> str:
    """A price in words: an average that never traded is said as "about"."""
    return fmt_num(price) if tracking.same(price, round(price, 3)) else f"about {fmt_num(round(price, 2))}"


def story(track: tracking.Track, contracts: float | None = None) -> str:
    """One plain line on how a closed trade went: "3 contracts: 1 at 4105 (take profit 1), 2 at 4100 (stop,
    break-even)." and the targets that weren't hit. `contracts`: the trade's own. When more than that was closed, as
    some was added back, no size is given."""
    made = parts(track)
    if not made:
        return ""
    total = sum(p.qty for p in made)
    size = f"{fmt_num(total)} contract{'s' * (total != 1)}"
    if len(made) == 1:
        (p,) = made
        won = p.how == STOP and (p.pnl or 0) > 0
        lead = {TARGET: "Take profit hit", STOP: "Stopped out in profit" if won else "Stopped out",
                EVEN: "Stopped out at break-even", HAND: "Closed by hand", "": "Closed in one go"}[p.how]
        text = f"{lead}: {'all ' * (total != 1)}{size} at {shown(p.price)}."
    else:
        whole = contracts is None or abs(total - contracts) <= EPS
        text = f"{size}: " * whole + ", ".join(f"{fmt_num(p.qty)} at {shown(p.price)}"
                                       + (f" ({w})" if (w := words(p)) else "") for p in made) + "."
    levels = planned(track)
    missed = [f"{_target_name(n if len(levels) > 1 else 0)} ({fmt_num(v)})" for n, v in enumerate(levels, 1)
              if all(t.filled == 0 for t in track.targets if tracking.same(t.price, v))]
    return text + (f" Not hit: {', '.join(missed)}." if missed else "")


def result(pnl: float) -> str:
    """A P/L as a trade's result (Trade.outcome)."""
    return "breakeven" if round(pnl, 2) == 0 else "win" if pnl > 0 else "loss"


def left_empty(made: list[Part], contracts: float | None, pnl: float | None, outcome: str = "") -> str:
    """Why these exits can't be written as how a trade ended; "" when they add up to it exactly. `contracts`, `pnl` and
    `outcome` (win / loss / breakeven): the trade's own. `pnl` is None while its amount was never entered."""
    total = sum(p.qty for p in made)
    if contracts is not None and abs(total - contracts) > EPS:
        return (f"the fills closed {fmt_num(total)} contracts and the trade is for {fmt_num(contracts)}"
                + (" (as when some is added back)" if total > contracts else ""))
    if any(p.pnl is None for p in made):
        return "what this contract is worth a point isn’t set, so the exits have no P/L"
    made_pnl = round(sum(p.pnl for p in made), 2)
    if pnl is not None and abs(made_pnl - pnl) >= 0.005:
        return f"the exits come to {money(made_pnl)} before commissions and the trade’s P/L is {money(pnl)}"
    if pnl is None and outcome not in ("", result(made_pnl)):
        return f"the exits come to {money(made_pnl)} before commissions and the trade’s result is {outcome.title()}"
    return ""


def dollars(made: list[Part]) -> list[float]:
    """What each exit made, to the cent, so that they add up to the total exactly."""
    out = [round(p.pnl, 2) for p in made[:-1]]
    return out + [round(round(sum(p.pnl for p in made), 2) - sum(out), 2)]
