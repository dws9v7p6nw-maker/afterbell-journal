"""Open trades: bringing one up to date with its fills, and closing it. One place, so a trade closes the same way
whether the fill review or a CSV import brings its exits.

Only what the fill review or an import itself wrote is replaced (Database.written remembers it): what you typed, cleared or
left unticked stays, and is said. That goes for the result too: a trade closed from a file that didn't have all of it is
put right by the next screenshot that does, as long as the result is still the one written then.
The fills are the record of every exit. How the trade ended is filled in from them in one place too (put_ending), for a
trade made, filled in or closed by the fill review or an import: its partials when there were two exits or more, else its
Outcome. What counts as one exit, and what it is called, is decided in trade_exits.py.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import time

import tracking
import trade_exits
from config import fmt_clock, fmt_num, fmt_time, money, risk_reward
from positions import EPS

LABELS = {"entry_price": "Entry price", "contracts": "Contracts", "stop_price": "Stop loss",
          "target_price": "Take profit", "risk_amount": "Risk"}


PART_CLOSED = ("This trade is still open in these fills. Your journal has it as closed, with the result of the part that "
               "had closed when its file was made: a screenshot taken after the rest closes puts that right.")


@dataclass(frozen=True)
class Found:
    """What the fills and orders show of a trade now."""
    entry_price: float
    contracts: float
    stop_price: float | None
    target_price: float | None
    risk: Callable                       # (entry, stop, contracts) -> (dollars at risk or None, how or why not)
    track: tracking.Track
    closed: bool = False
    exit_price: float | None = None
    exit_time: str = ""
    result: str = ""                     # "win" / "loss" / "breakeven"
    pnl: float | None = None             # before commissions; None when the contract's value isn't known
    exit_days: int = 0                   # how many days after the entry's date it closed (db.Trade.exit_days)


def ending(t) -> str:
    """How a trade (a db.Trade) says it ended, in one line to compare: its partials, or its Outcome. "" for neither."""
    return t.exit_outcome + "".join(f"|{x.kind} {x.size} at {x.price}: {x.pnl} {x.result}" for x in t.exits)


def from_fills(t, track: tracking.Track) -> bool:
    """Whether a trade's partials are the exits these fills show, as any route writes them. Its P/L then depends on
    nothing else. (A file without orders can't say what closed each, so it can have told them apart differently.)"""
    bare = replace(track, exits=tuple(replace(x, how="") for x in track.exits))
    shape = lambda exits: [(x.kind, x.price, x.size, x.pnl, x.pnl_typed) for x in exits]
    return bool(t.exits) and any(shape(t.exits) == shape(partials(t, one)[0]) for one in (track, bare))


def told_better(t, track: tracking.Track) -> tuple:
    """(a closed trade with how it ended filled in, or said more exactly than the file it came from could; why nothing
    can be). None when these fills add nothing."""
    after = replace(t)
    why = put_ending(after, track)
    return after if ending(after) != ending(t) else None, why


def _left_empty(t, made: list[trade_exits.Part]) -> str:
    """Why these exits can't be how a trade ended (trade_exits.left_empty)."""
    # A win or loss with no amount is one whose amount you haven't entered.
    return trade_exits.left_empty(made, t.contracts, t.pnl if t.amount or t.is_breakeven else None, t.outcome)


def partials(t, track: tracking.Track) -> tuple[list, str]:
    """(the exits that happened as a trade's own list has them, why there are none). None and no reason for a trade
    closed in one go."""
    from db import TradeExit  # here, so the modules that use this one still import without the database
    made = trade_exits.parts(track)
    why = _left_empty(t, made) if len(made) > 1 else ""
    if why or len(made) < 2:
        return [], why
    last = len(made) - 1
    return [TradeExit("runner" if n == last else "partial", p.price, p.qty, dollars, True,
                      trade_exits.OUTCOMES[p.how] if n == last else "")
            for n, (p, dollars) in enumerate(zip(made, trade_exits.dollars(made)))], ""


def so_far(track: tracking.Track) -> list:
    """The exits these fills show, each as a partial. None for a contract with no known value."""
    from db import TradeExit
    made = trade_exits.parts(track)
    return [] if not made or any(p.pnl is None for p in made) else [
        TradeExit("partial", p.price, p.qty, dollars, True) for p, dollars in zip(made, trade_exits.dollars(made))]


@dataclass(frozen=True)
class Known:
    """What the fills say of one of a trade's partials, to show beside it."""
    price: float
    size: float
    pnl: float
    words: str                           # when it was and what closed it
    source: str                          # "Screenshot" / "Imported"; "" for one that was typed


def known(t, track: tracking.Track) -> list[Known]:
    """The exits behind a trade's partials. One that was written by a screenshot, not typed, has its source."""
    wrote = [line.split(" ", 1)[1] for line in t.filled_ending.split("|")[1:]]
    untimed = all(x.key.startswith("csv:") and x.at.time() == time() for x in track.exits)   # (a file without times)
    out = []
    for p, x in zip(trade_exits.parts(track), so_far(track)):
        day = "" if p.at.date().isoformat() == t.trade_date else f"{p.at.day} {p.at:%b} "
        said = trade_exits.words(p) or "take profit or stop not known"
        ours = any(line.startswith(f"{x.size} at {x.price}: {x.pnl} ") for line in wrote)
        out.append(Known(x.price, x.size, x.pnl, "  ·  ".join(filter(None, (
            "" if untimed else day + fmt_clock(p.at, seconds=False), said[0].upper() + said[1:]))), p.source * ours))
    return out


def _added(t, made: list) -> list:
    """An open trade's own partials and the exits it doesn't have yet. One you changed, typed or took out stays so: what
    was written before, or typed ahead of the fills, isn't written again."""
    return [*t.exits, *made[max(t.filled_ending.count("|"), len(t.exits)):]]


def _changed(t) -> bool:
    return ending(t) != t.filled_ending


def put_so_far(t, track: tracking.Track) -> str:
    """Writes the partials taken so far on an open trade -> what to say ("" when there is nothing new)."""
    made, had = so_far(track), len(t.exits)
    if not made or len(made) < t.filled_ending.count("|"):   # (a table that shows less than one before it)
        return ""
    before = ending(t)
    if not _changed(t):
        t.exits = made
    elif t.exits:
        t.exits = _added(t, made)
    t.filled_ending = ending(replace(t, exits=made))
    new = t.exits[had:]
    if not new:
        return "Partials brought up to date." if ending(t) != before else ""
    return "Partials taken so far: " + ", ".join(
        f"{fmt_num(x.size)} at {trade_exits.shown(x.price)} ({money(x.pnl)})" for x in new) + "."


def _close_yours(out, track: tracking.Track) -> str:
    """Closes a trade whose partials you changed while it was open: yours stay, and the exits since are added. The P/L is
    the total of them, as always. Returns what to check ("" when they cover the whole trade)."""
    parts, rows = trade_exits.parts(track), _added(out, so_far(track))
    made = partials(replace(out, contracts=None, outcome="", amount=0.0), track)[0]
    if not so_far(track):
        out.exits = rows
        return "this contract’s value isn’t set, so add how the rest closed"
    ended = trade_exits.OUTCOMES[parts[-1].how]
    pnl = round(sum(x.pnl for x in rows), 2)
    out.outcome, out.amount = trade_exits.result(pnl), abs(pnl)
    if len(rows) < 2:   # it all closed in one exit after all
        out.exits, out.exit_outcome, out.pnl_override = [], ended, bool(ended)
        return "it closed in one exit, so your P/L was kept without partials"
    out.exits = [*rows[:-1], replace(rows[-1], kind="runner", result=ended)]
    out.filled_ending = ending(replace(out, exits=made)) if made else out.filled_ending
    closed, yours = sum(p.qty for p in parts), [x.size for x in rows]
    if None in yours or abs(sum(yours) - closed) <= EPS:
        return ""
    return f"they come to {fmt_num(sum(yours))} contracts and the fills closed {fmt_num(closed)}"


def put_ending(t, track: tracking.Track) -> str:
    """Fills in how a closed trade ended from the exits that happened: its partials, or for one exit its Outcome. Only
    on a trade that has neither (what you took out stays out), or the partials of a file that couldn't say how the
    runner ended, and only when it adds up. Returns why nothing was filled in ("" when there is nothing to say). With an
    Outcome the P/L is marked as typed (pnl_override): it is the fills', never worked out from the planned stop and
    target."""
    unsaid = t.exits and not t.exits[-1].result and from_fills(t, track)
    if t.is_open or not track.exits or (ending(t) and not unsaid) or (t.filled_ending and not ending(t)):
        return ""
    made = trade_exits.parts(track)
    if len(made) == 1 and (made[0].pnl is None or not made[0].how):
        return ""
    why = _left_empty(t, made)
    if why:
        return why
    t.exits, t.exit_outcome = partials(t, track)[0], trade_exits.OUTCOMES[made[0].how] if len(made) == 1 else ""
    t.pnl_override = bool(t.exit_outcome)
    t.amount = t.amount or abs(round(sum(p.pnl for p in made), 2))
    t.filled_ending = ending(t)
    return ""


def _same(a, b) -> bool:
    return a is not None and b is not None and tracking.same(float(a), float(b))


def follows_fills(t, written: dict[str, float]) -> bool:
    """Whether its fills decide how a trade (a db.Trade) ended: it is open, or it has the result they gave it. Saying
    how it ended where they couldn't changes none of that."""
    unsaid = replace(t, exit_outcome="", exits=[*t.exits[:-1], *(replace(x, result="") for x in t.exits[-1:])])
    return t.is_open or ((ending(t) in ("", t.filled_ending) or ending(unsaid) == t.filled_ending)
                         and (bool(t.exit_outcome) or not t.pnl_override)
                         and _same(t.exit_price, written.get("exit_price")) and _same(t.pnl, written.get("pnl")))


def brought_up_to_date(t, found: Found, written: dict[str, float]) -> tuple:
    """A trade that follows its fills as it would be saved -> (it, what of it you didn't type, what to say)."""
    out, mine, notes = replace(t), dict(written), []

    def put(name: str, value: float | None):
        old = getattr(t, name)
        if value is None or _same(old, value):
            return
        if old is None and name in written:
            notes.append(f"{LABELS[name]} stays blank, as you left it: the fills and orders show {fmt_num(value)}.")
            return
        if old is not None and not _same(old, written.get(name)):
            notes.append(f"{LABELS[name]} stays {fmt_num(old)} (yours): the fills and orders show {fmt_num(value)}.")
            return
        setattr(out, name, value)
        mine[name] = value
        notes.append(f"{LABELS[name]} {fmt_num(old)} → {fmt_num(value)}." if old is not None else
                     f"{LABELS[name]} filled in: {fmt_num(value)}.")

    put("entry_price", found.entry_price)
    put("contracts", found.contracts)
    # A stop closer to the entry than the one known from before is that stop after it was moved.
    nearer = (found.stop_price is not None and _same(t.stop_price, written.get("stop_price"))
              and abs(found.stop_price - found.entry_price) < abs(t.stop_price - found.entry_price))
    put("stop_price", None if nearer else found.stop_price)
    put("target_price", found.target_price)
    risk, why = found.risk(out.entry_price, out.stop_price, out.contracts)
    if risk is not None:
        put("risk_amount", risk)
    elif _same(t.risk_amount, written.get("risk_amount")) and (
            (out.entry_price, out.stop_price, out.contracts) != (t.entry_price, t.stop_price, t.contracts)):
        out.risk_amount = None          # worked out for what was held then
        mine.pop("risk_amount")
        notes.append(f"Risk left blank: {why}.")
    if not t.rr_manual:
        out.rr = risk_reward(out.entry_price, out.stop_price, out.target_price)[0]
    if not found.closed:
        if not t.is_open:
            notes.insert(0, PART_CLOSED)
        elif said := put_so_far(out, found.track):
            notes.insert(0, said)
        return out, mine, notes
    out.is_open = False
    out.exit_price, out.exit_time = found.exit_price, found.exit_time
    out.exit_days = found.exit_days if found.exit_time else 0
    out.outcome, out.amount = found.result, abs(found.pnl or 0.0)
    yours, why, check = t.is_open and bool(t.exits) and _changed(t), "", ""
    if yours:
        check = _close_yours(out, found.track)
        out.needs_review = out.needs_review or bool(check)
    else:
        out.exits, out.exit_outcome, out.pnl_override = [], "", False
        out.filled_ending = "" if ending(t) else t.filled_ending   # (what you took out stays out)
        why = "" if found.pnl is None else put_ending(out, found.track)
    mine.pop("pnl", None)
    if found.pnl is not None:
        mine |= {"exit_price": found.exit_price, "pnl": found.pnl}
    made = "amount not known, type it in" if found.pnl is None else f"{money(found.pnl)} before commissions"
    made_in = len(trade_exits.parts(found.track))
    parts = f" in {made_in} exits" if made_in > 1 else ""
    notes.insert(0, f"Closed{parts} at {trade_exits.shown(found.exit_price)}"
                    f"{', ' + fmt_time(found.exit_time) if found.exit_time else ''}: {made}.")
    if why:
        notes.insert(1, f"Partials left empty: {why}.")
    if yours:
        notes.insert(1, "The partials you changed stay as they are." + f" Check them: {check}." * bool(check))
    return out, mine, notes


def save(db, t, found: Found, link: Callable[[], list[str]]) -> list[str]:
    """Brings a trade up to date, and closes it when its fills do: the trade, its fills (`link` saves those and
    returns what to say about them) and the record of its stops and exits are saved together, or nothing is."""
    with db.transaction():
        out, mine, notes = brought_up_to_date(t, found, db.written(t.id))
        (db.close_trade if t.is_open and not out.is_open else db.save_trade)(out)
        notes += link()
        track = found.track
        db.save_track(t.id, track.with_risk(
            None if track.stop is None else found.risk(found.entry_price, track.stop, found.contracts)[0]))
        db.set_written(t.id, mine)
    return notes
