"""The "Orders" section of the trade page: the stops, targets and exits kept with a trade (tracking.Track), one line
each. What the orders couldn't prove is said in plain words on its own line.

order_rows() decides what is said and OrdersPanel only shows it. Nothing here can be edited or is ever saved.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime, time

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QGridLayout, QLabel, QWidget

import recovery
import tracking
import trade_exits
from config import fmt_clock, fmt_num, money
from style import M, XS, caps
from widgets import clear_layout

ENTER_IT = "Not found: enter it yourself"
MAY_HAVE_MOVED = "Last price: may have been moved"
HEADINGS = ("", "Price", "Contracts", "P/L", "R", "")


@dataclass(frozen=True)
class Row:
    name: str
    price: float | None = None
    qty: float | None = None
    pnl: float | None = None
    r: float | None = None
    note: str = ""
    flag: bool = False          # the note is about something that isn't proved, or is missing


def _sentence(text: str) -> str:
    return text[:1].upper() + text[1:]


def _total(values: list[float | None]) -> float | None:
    return None if not values or None in values else sum(values)


def _numbered(name: str, n: int, count: int) -> str:
    return f"{name} {n}" if count > 1 else name


def _not_found(entered: bool, why: str = "") -> str:
    """`entered`: the trade has a value of its own all the same (yours, or from the chart picture)."""
    return (("Not found in the orders" if entered else ENTER_IT) + (f". {_sentence(why)}" if why else "")).rstrip(".")


def _prices_text(prices: list[float | None]) -> list[str | None]:
    """A column of prices with as many decimals each, so the digits line up. An average can have any number of them."""
    real = [p for p in prices if p is not None]
    most = 2 if all(p >= 1000 for p in real) else 5
    places = max((len(fmt_num(round(p, most)).partition(".")[2]) for p in real), default=0)
    return [None if p is None else f"{p:.{places}f}" for p in prices]


def flag_text(prices: list[float], as_text=fmt_num) -> str:
    """What is said under a box left empty, given what the orders show of it."""
    return f"The orders show {', '.join(map(as_text, prices))}" if prices else ENTER_IT


def _by_price(legs: tuple[tracking.Leg, ...]) -> list[Row]:
    """One line for each price: two stops at the same one are one stop to you."""
    return [Row("", price, _total([leg.qty for leg in legs if tracking.same(leg.price, price)]))
            for price in tracking.distinct(leg.price for leg in legs)]


def _stop_rows(track: tracking.Track, is_open: bool, entered: bool, clock, last_seen: datetime | None) -> list[Row]:
    if track.stop is None:
        first = Row("Initial stop", note=_not_found(entered, track.method), flag=True)
    else:
        legs = _by_price(track.initial)
        said = [MAY_HAVE_MOVED if track.state == tracking.LAST else _sentence(tracking.METHODS[track.state])
                if track.state == tracking.SEEN else ""]
        if len(legs) > 1:
            said.insert(0, "Average of " + ", ".join(f"{fmt_num(leg.price)} × {fmt_num(leg.qty)}" for leg in legs))
        first = Row("Initial stop", track.stop, _total([leg.qty for leg in track.initial]),
                    note=". ".join(s for s in said if s), flag=track.state == tracking.LAST)
    name = "Stop now" if is_open else "Last stop seen" if last_seen else "Final stop"
    last = [replace(row, name=name if n == 0 else "") for n, row in enumerate(_by_price(track.final))]
    if not last:
        if track.stop is None and not track.moved:   # nothing is known of any stop: said once
            return [first]
        last = [Row(name, note="Not found", flag=True)]
    moved = _moved(track, clock)
    if last_seen and not track.moved:
        moved = f"Seen at {clock(last_seen)}"
    unsure = track.moved is None and track.state != tracking.LAST
    if moved or unsure:
        note = ". ".join(s for s in (last[0].note, moved or "Not known whether it was moved") if s)
        last[0] = replace(last[0], note=note, flag=last[0].flag or unsure)
    return [first, *last]


def _moved(track: tracking.Track, clock) -> str:
    if track.moved is None:
        return ""
    if not track.moved:
        return "Not moved"
    since, at = (clock(t) if t else "" for t in (track.moved_from, track.moved_at))
    if since and at and since != at:
        return f"Moved between {since} and {at}"
    return f"Moved at {at}" if at else f"Moved after {since}" if since else "Moved, time not known"


def _target_rows(track: tracking.Track, entered: bool, unknown: bool, contracts: float | None = None) -> list[Row]:
    """`unknown`: the exits were never seen, so one that hadn't filled may have since."""
    if not track.targets:
        return [Row("Target", note=_not_found(entered), flag=True)]
    rows = [Row("Cancelled target", t.price, t.qty, note="Cancelled while the trade was open")
            for t in track.targets if t.dropped]
    track = replace(track, targets=tuple(t for t in track.targets if not t.dropped))   # what the trade had in the end
    for n, t in enumerate(track.targets, 1):
        unsure = t.filled is None or unknown and not t.filled
        by_hand = any(x.how == trade_exits.HAND and x.order_id and x.order_id == t.order_id for x in track.exits)
        note = ("Not known whether it filled" if unsure else "Not filled" if not t.filled else
                "Filled to close by hand, not as a target" if by_hand else
                "Filled" if t.qty is None or t.filled >= t.qty else f"{fmt_num(t.filled)} of {fmt_num(t.qty)} filled")
        rows.append(Row(_numbered("Target", n, len(track.targets)), t.price, t.qty, note=note, flag=unsure))
    short = recovery.targets_short(track, contracts)
    if short:
        rows[-1] = replace(rows[-1], note=f"{rows[-1].note}. {short}")
    return rows


def _exit_rows(track: tracking.Track, is_open: bool, clock) -> list[Row]:
    exits = track.exits
    rows = [Row(_numbered("Exit", n, len(exits)), x.price, x.qty, x.pnl, x.r, clock(x.at))
            for n, x in enumerate(exits, 1)]
    if not rows:
        return []
    if len(rows) > 1:
        rows.append(Row("Total so far" if is_open else "Total", None, sum(x.qty for x in exits), track.pnl, track.r))
    missing = ("P/L not known: this contract’s value isn’t set" if track.pnl is None else
               "R not known: enter the risk" if track.r is None else "")
    if missing and rows[-1].note:   # its time is known all the same
        return [*rows, Row("", note=missing, flag=True)]
    rows[-1] = replace(rows[-1], note=" · ".join(s for s in (rows[-1].note, missing or "before commissions") if s),
                       flag=bool(missing))
    return rows


def order_rows(track: tracking.Track, day: date, is_open: bool = False, stop: float | None = None,
               target: float | None = None, risk: float | None = None, last_seen: datetime | None = None,
               contracts: float | None = None) -> list[Row]:
    """`stop`, `target`, `risk`: what the trade itself has. R is worked out from its own risk, as everywhere else.
    `last_seen`: for a trade closed by hand, whose last exits no screenshot has seen (fill_review.last_seen_open)."""
    track = track.with_risk(risk or None)
    # A file that gives no times has its fills at midnight: that isn't a time to show.
    untimed = bool(track.exits) and all(x.key.startswith("csv:") and x.at.time() == time() for x in track.exits)

    def clock(at: datetime) -> str:
        return "" if untimed else fmt_clock(at) if at.date() == day else f"{at.day} {at:%b} {fmt_clock(at)}"

    return (_stop_rows(track, is_open, stop is not None, clock, last_seen)
            + _target_rows(track, target is not None, last_seen is not None, contracts)
            + _exit_rows(track, is_open, clock))


class OrdersPanel(QWidget):
    """The lines as a small table: figures line up on the right, what is said about them follows."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.rows: list[Row] = []
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setHorizontalSpacing(M + XS)
        self.grid.setVerticalSpacing(XS)
        self.grid.setColumnStretch(len(HEADINGS) - 1, 1)

    def show_rows(self, rows: list[Row]):
        if rows == self.rows:
            return
        self.rows = rows
        clear_layout(self.grid)
        used = {c for row in rows for c, value in enumerate((row.price, row.qty, row.pnl, row.r), 1)
                if value is not None}
        for c, text in enumerate(HEADINGS):
            if c in used:
                self.grid.addWidget(QLabel(caps(text), objectName="fieldLabel"), 0, c, Qt.AlignRight)
        prices = _prices_text([row.price for row in rows])
        for n, row in enumerate(rows, 1):
            name = QLabel(row.name, objectName="muted")
            self.grid.addWidget(name, n, 0, Qt.AlignTop)
            figures = (prices[n - 1], None if row.qty is None else fmt_num(row.qty),
                       None if row.pnl is None else money(row.pnl), None if row.r is None else f"{row.r:+.2f}R")
            for c, text in enumerate(figures, 1):
                if text is None:
                    continue
                label = QLabel(text, objectName="orderNum")
                if c > 2 and row.pnl:
                    label.setProperty("tone", "pos" if row.pnl > 0 else "neg")
                self.grid.addWidget(label, n, c, Qt.AlignRight | Qt.AlignTop)
                line = name.sizeHint().height()
                if label.sizeHint().height() > line:   # its minus sign comes from a taller font: keep it on the line
                    label.setFixedHeight(line)
                    label.setAlignment(Qt.AlignRight | Qt.AlignBottom)
            if row.note:
                note = QLabel(row.note, objectName="fieldFlag" if row.flag else "caption")
                note.setWordWrap(True)
                self.grid.addWidget(note, n, len(HEADINGS) - 1)
