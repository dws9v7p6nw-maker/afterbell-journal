"""The trade review: FillReviewDialog shows what the fills read from your Orders screenshots (a pasted picture, or
File > Import from Orders screenshot) match in the journal, and every change, before anything is saved.
"""
from __future__ import annotations

import base64
import binascii
import sys
import textwrap
from datetime import datetime
from functools import partial

from PySide6.QtCore import QRect, Qt, QTimer
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QFrame, QHBoxLayout, QLabel, QMessageBox, QPushButton, QScrollArea,
    QVBoxLayout, QWidget,
)

import closing
import fill_review as fs
import price_reader
import recovery
from app_log import log, log_error
from config import direction, fmt_clock, fmt_num, fmt_time, money
from db import Database, Trade
from style import L, LOOK, M, S, XS, caps
from trade_exits import shown, story
from widgets import ImageViewer, as_written, card, clear_layout

# ---- the review dialog -----------------------------------------------------------------------------------

def bring_to_front(w: QWidget):
    """Puts a window in front of the others. Windows doesn't always let a window take the focus, so a plain raise()
    can leave it hidden. Briefly making it 'always on top' (then normal again) shows it above everything; the taskbar
    button also flashes."""
    w.raise_()
    w.activateWindow()
    QApplication.alert(w, 0)
    if sys.platform != "win32":
        return
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND] + [ctypes.c_int] * 4 + [ctypes.c_uint]
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        hwnd = wintypes.HWND(int(w.winId()))
        flags = 0x0001 | 0x0002 | 0x0040  # SWP_NOSIZE | SWP_NOMOVE | SWP_SHOWWINDOW
        user32.SetWindowPos(hwnd, wintypes.HWND(-1), 0, 0, 0, 0, flags)  # HWND_TOPMOST
        user32.SetWindowPos(hwnd, wintypes.HWND(-2), 0, 0, 0, 0, flags)  # HWND_NOTOPMOST: stays in front, not pinned
        user32.SetForegroundWindow(hwnd)
    except Exception:  # never let window juggling break the review
        pass


def _value_text(change: fs.FieldChange, value) -> str:
    if value in (None, ""):
        return "empty"
    if change.field in ("trade_time", "exit_time"):
        return fmt_time(value)
    if change.field == "trade_date":
        try:
            return datetime.strptime(str(value), "%Y-%m-%d").strftime("%a %d %b %Y")
        except ValueError:
            return str(value)
    if change.field == "risk_amount":
        return money(float(value), signed=False)
    return fmt_num(float(value))


def _trade_label(t: Trade) -> str:
    when = f"{t.trade_date}  {fmt_time(t.trade_time) or 'no time'}"
    side = direction(t.entry_price, t.stop_price, t.opened)
    result = ("Open" if t.is_open else "Breakeven" if t.is_breakeven else
              f"{'Win' if t.is_win else 'Loss'} {money(t.pnl)}")
    bits = [when, t.symbol or "no symbol", side, t.strategy_label, result]
    return "  ·  ".join(b for b in bits if b)


LINE = 125  # characters of a tick box that fit across the review window
NEW_TRADE = -1  # the "Create a new trade from these fills" choice
TITLE = "Review trade"  # the review window's title, and the title of its messages


def chart_part(img: QImage, area) -> QImage:
    """The chart (candles + its right-hand price axis) cut out of the picture, when `area` says where it is (CSS
    pixels, scaled to the picture). The whole picture if the area is missing or doesn't make sense."""
    try:
        vw = float(area["viewportWidth"])
        x, y, w, h = (float(area[k]) for k in ("x", "y", "width", "height"))
    except (TypeError, KeyError, ValueError):
        return img
    if vw <= 0 or w <= 0 or h <= 0:
        return img
    scale = img.width() / vw  # screen scaling × browser zoom
    rect = QRect(round(x * scale), round(y * scale), round(w * scale), round(h * scale)).intersected(img.rect())
    if rect.width() < 200 or rect.height() < 200:
        return img
    return img.copy(rect)


def read_screenshot(payload: dict) -> tuple[fs.ShotRead | None, str]:
    """The picture that came with the fills (a PNG data URL) -> (ShotRead, problem)."""
    data = payload.get("screenshot")
    if not isinstance(data, str) or not data:
        return None, ""
    try:
        png = base64.b64decode(data.split(",", 1)[1] if data.startswith("data:") else data, validate=True)
    except (ValueError, binascii.Error, IndexError):
        return None, "The chart picture that came with the fills couldn't be read."
    img = QImage.fromData(png)
    if img.isNull():
        return None, "The chart picture that came with the fills couldn't be opened."
    return fs.ShotRead(png, img.width(), img.height()), ""


def read_labels(shot: fs.ShotRead, area) -> recovery.Reading:
    """The price labels on the chart picture, read on this PC by price_reader: the same reader as screenshots pasted
    into a trade. The whole picture is attached; only the chart (`area`, with its price axis) is read."""
    QApplication.setOverrideCursor(Qt.WaitCursor)
    try:
        result = price_reader.read_prices(chart_part(QImage.fromData(shot.png), area))
    finally:
        QApplication.restoreOverrideCursor()
    shot.read = result.error != price_reader.TESSERACT_MISSING
    log(f"chart picture {shot.width}x{shot.height}: read {result.values}, unreadable {result.unreadable} "
        f"{result.error}")
    return recovery.screenshot_reading(result.values, result.unreadable, result.error)


class _TripCard(QWidget):
    """One position from the fills: which trade it goes to, and the tick boxes for what to fill in.
    The latest position also gets the chart picture (`shot`), to attach.
    `create_default`: this is the one position set to "Create a new trade" without you choosing it
    (fs.latest_position), or the other half of its flip (fs.turned_from).
    `older`: it is listed apart, below the others (fs.older_unmatched)."""

    def __init__(self, proposal: fs.Proposal, trades: dict[int, Trade], busy_id: int | None,
                 known_symbols: list[str] = (), account_name: str = "", shot: fs.ShotRead | None = None,
                 planned: fs.Planned | None = None, create_default: bool = False, older: bool = False,
                 fills_decide=None, parent=None, *, asks_more):
        super().__init__(parent)
        self.p, self.trades, self.busy_id = proposal, trades, busy_id
        self.known_symbols, self.account_name = list(known_symbols), account_name
        self.shot = shot
        self.fills_decide = fills_decide   # (a trade) -> what this position does to it by itself, or None: you choose
        self.asks_more = asks_more         # (a trade) -> whether something new is to be asked on it (fs.asks_more)
        self.planned = planned if planned is not None else fs.planned_prices(proposal.trip, [proposal.trip], None)
        self._shot_pix = QPixmap.fromImage(QImage.fromData(shot.png)) if shot is not None else None
        self.boxes: dict[str, QCheckBox] = {}
        trip = proposal.trip
        frame, lay = card(None, spacing=S, padding=16)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(frame)

        head = QHBoxLayout()
        end = f"{fmt_clock(trip.exit_at)}" if trip.complete else "still open in these fills"
        title = (f"{trip.contract or trip.root}  ·  {trip.direction.title()}  ·  {fmt_num(trip.contracts)} contract"
                 f"{'s' * (trip.contracts != 1)}  ·  {trip.entry_at.strftime('%a %d %b')}  "
                 f"{fmt_clock(trip.entry_at)} → {end}")
        head.addWidget(QLabel(title, objectName="muted" if older else "rowTitle", textFormat=Qt.PlainText))
        head.addStretch()
        status_text = {fs.CLEAR: "Clear match", fs.CONFIRM: "Please confirm",
                       fs.UNMATCHED: "Older, not in your journal" if older else "Not in your journal yet",
                       fs.IN_JOURNAL: "Already in your journal"}[proposal.status]
        settled = proposal.status in (fs.CLEAR, fs.IN_JOURNAL)
        status = QLabel(status_text, objectName="pillWin" if settled and LOOK == "classic" else "chip")
        if not settled:
            status.setProperty("review", True)
        head.addWidget(status)
        lay.addLayout(head)

        fills = QLabel("   ".join(f.describe() for f in trip.fills), objectName="caption", textFormat=Qt.PlainText)
        fills.setWordWrap(True)
        lay.addWidget(fills)
        self.story: QLabel | None = None
        if trip.whole and (how := story(self.planned.track, trip.contracts)):   # how it went, worked out as it is saved
            self.story = QLabel(how, objectName="muted" if older else "rowTitle")
            self.story.setWordWrap(True)
            lay.addWidget(self.story)
        if proposal.reasons:
            reasons = "\n".join(f"• {r}" for r in proposal.reasons)
            if not trip.complete:   # as the list below calls it
                reasons = reasons.replace("“Create a new trade”", "“Create as open”")
            why = QLabel(reasons, objectName="overrideMark")
            why.setWordWrap(True)
            lay.addWidget(why)

        pick = QHBoxLayout()
        pick.addWidget(QLabel("Apply to", objectName="fieldLabel"))
        self.combo = QComboBox()
        self.combo.addItem("Don't apply these fills", None)
        # A position can become a trade of its own (an open one while it is still open), unless its fills already
        # belong to a trade: then that trade is the only choice, so a second copy of it can't be made from the same
        # fills. Nor can one whose fills can't be relied on (fs.validate): the reason is shown where it would be.
        can_create = (trip.complete or trip.only_open) and proposal.linked is None and not proposal.blocked
        if can_create:
            self.combo.addItem("+  Create a new trade from these fills" if trip.complete else "+  Create as open",
                               NEW_TRADE)
        for tid in ([proposal.linked] if proposal.linked is not None else proposal.candidates):
            if tid in trades:
                self.combo.addItem(_trade_label(trades[tid]), tid)
        if proposal.trade_id is not None:
            self.combo.setCurrentIndex(max(0, self.combo.findData(proposal.trade_id)))
        elif create_default and can_create:
            # only ever the latest trade, and only when no trade of that day could be it (else you pick)
            self.combo.setCurrentIndex(self.combo.findData(NEW_TRADE))
        self.combo.currentIndexChanged.connect(self._rebuild)
        pick.addWidget(self.combo, 1)
        lay.addLayout(pick)
        self.no_create: QLabel | None = None
        if proposal.linked is None and proposal.trade_id is None and fs.plainly_open(proposal):
            # the everyday case: said, not warned about
            self.no_create = QLabel(fs.PROVED_OPEN if trip.protected else fs.ASK_OPEN,
                                    objectName="caption" if trip.protected else "fieldFlag")
        elif proposal.linked is None and proposal.blocked:
            # What holds for the whole screenshot is said once, in the note at the top: here, only what is this card's own.
            own = fs.own_blocks(proposal)
            unsaid = [why for why in own if why not in proposal.reasons]
            where = [w for w, there in (("above", own and not unsaid), ("the note at the top", proposal.shot_blocks))
                     if there]
            if unsaid:
                listed = unsaid + ([f"See {' and '.join(where)}"] if where else [])
                said = ":\n" + "\n".join(f"• {why}" for why in listed)
            else:
                said = f" (see {' and '.join(where)})."
            self.no_create = QLabel(f"⚠  A new trade can't be created from these fills{said}",
                                    objectName="overrideMark")
        if self.no_create is not None:
            self.no_create.setWordWrap(True)
            lay.addWidget(self.no_create)
        self.fields = QVBoxLayout()
        self.fields.setSpacing(XS)
        lay.addLayout(self.fields)
        self._rebuild()

    def trade_id(self) -> int | None:
        return self.combo.currentData()

    def chosen_fields(self) -> set[str]:
        return {name for name, box in self.boxes.items() if box.isChecked() and box.isEnabled()}

    def _rebuild(self, *_):
        clear_layout(self.fields)
        self.boxes = {}
        tid = self.trade_id()
        if tid is None:
            return
        if tid == NEW_TRADE:
            self.fields.addWidget(self._new_trade_preview())
            self._add_shot_section(Trade())  # a new trade has nothing typed yet
            self._add_prices(Trade())
            self._add_risk(Trade())
            return
        if tid == self.busy_id:
            note = QLabel("This trade is open in the editor with unsaved changes — save or discard them, then import "
                          "the screenshot again.", objectName="overrideMark")
            note.setWordWrap(True)
            self.fields.addWidget(note)
            return
        decided = self.fills_decide(self.trades[tid]) if self.fills_decide else None
        if decided is not None:   # nothing to tick: what the fill review wrote is brought up to date, the rest stays
            t, does = self.trades[tid], bool(decided) and self.p.status != fs.IN_JOURNAL
            if does:
                what = "update this trade" if not t.is_open else (
                    "close this trade" if self.p.trip.complete else "update this open trade")
                self.fields.addWidget(QLabel(f"Apply will {what}:", objectName="muted"))
            for n, text in enumerate(decided or ["Nothing has changed: this trade is still open."]):
                note = QLabel(text, objectName="rowTitle" if does and not n else "caption", textFormat=Qt.PlainText)
                note.setWordWrap(True)
                self.fields.addWidget(note)
            self._add_suggestions(t)
            self._add_shot_section(t)
            return
        for c in fs.field_changes(self.p.trip, self.trades[tid]):
            self._add_change(c)
        self._add_shot_section(self.trades[tid])
        self._add_prices(self.trades[tid])
        self._add_risk(self.trades[tid])
        self._add_ending(self.trades[tid])

    def _add_ending(self, t: Trade):
        """How it ended, for a trade that doesn't say all of it yet."""
        what, why = fs.ending_change(self.p.trip, t, self.planned)
        if what:
            self.fields.addSpacing(XS)
            self.fields.addWidget(QLabel(caps("How it ended"), objectName="section"))
            box = QCheckBox(f"Fill in {what}")
            box.setChecked(True)
            self.boxes[fs.ENDING] = box
            self.fields.addWidget(box)
        elif why:
            note = QLabel(f"How it ended is left empty: {why}.", objectName="caption")
            note.setWordWrap(True)
            self.fields.addWidget(note)

    def _add_risk(self, t: Trade):
        """Dollar risk = |entry − stop| ÷ tick size × tick value × contracts (CONTRACT_SPECS in config.py).
        Ticked when the trade has no risk yet; a risk you typed is only replaced if you tick it."""
        trip = self.p.trip
        self.fields.addSpacing(XS)
        self.fields.addWidget(QLabel(caps("Risk"), objectName="section"))
        change, why = fs.risk_change(trip, t, self.planned)
        if change is None:
            if t.risk_amount is not None:  # the one you typed is kept, not blank
                note = QLabel(f"✓  Risk stays {money(t.risk_amount, signed=False)} (yours): {why}.",
                              objectName="caption")
            else:
                note = QLabel(f"⚠  Risk left blank: {why}.", objectName="overrideMark")
            note.setWordWrap(True)
            self.fields.addWidget(note)
            return
        self._add_change(change)
        self.fields.addWidget(QLabel(fs.contract_line(trip.root), objectName="caption"))
        pnl = fs.gross_pnl(trip) if trip.complete else None
        if pnl is not None:
            self.fields.addWidget(QLabel(
                f"Result from the fills: {money(pnl)} = {pnl / change.new:+.2f}R  (before commissions)",
                objectName="caption"))
        if "risk_amount" in self.boxes:
            self.boxes["risk_amount"].setToolTip(
                "Worked out from the entry, stop loss and contracts the trade ends up with after Apply. "
                "Untick a stop loss above and the trade's own stop is used instead.")

    def _add_change(self, c: fs.FieldChange):
        """A tick box for one value: empty fields are ticked to fill in; something you typed is only replaced if
        you tick it; a value that already matches is just listed."""
        # an entry / exit time's detail is the time to the second; any other is where the value came from
        exact = "" if not c.detail else (f"  (exact {c.detail})" if c.field in ("trade_time", "exit_time") else
                                         f"  ({c.detail})")
        if c.state == fs.SAME:
            there = QLabel(f"✓  {c.label} already {_value_text(c, c.old)}{exact}", objectName="caption")
            there.setWordWrap(True)
            self.fields.addWidget(there)
            return
        if c.state in (fs.FILL, fs.LEFT):
            text = f"Fill in {c.label.lower()}: {_value_text(c, c.new)}{exact}"
        else:
            text = f"Replace {c.label.lower()} you entered ({_value_text(c, c.old)}) with {_value_text(c, c.new)}{exact}"
        box = QCheckBox(textwrap.fill(text, LINE, break_long_words=False))   # a tick box doesn't wrap by itself
        box.setChecked(c.state == fs.FILL)  # never replace what you typed unless you tick it
        if c.state == fs.DIFFERS:
            box.setToolTip("You already entered something different here. Tick to replace it.")
        elif c.state == fs.LEFT:
            box.setToolTip("You left this blank. Tick to fill it in.")
        self.boxes[c.field] = box
        self.fields.addWidget(box)

    def _add_prices(self, t: Trade):
        """Stop loss and take profit from the orders that protected this position (the prices you really set). One that
        is only suggested is said, never ticked. Anything that couldn't be found is listed in amber and left blank."""
        self.fields.addSpacing(XS)
        self.fields.addWidget(QLabel(caps("Stop loss / take profit"), objectName="section"))
        for c in fs.price_changes(self.planned, t):
            self._add_change(c)
        kept = fs.kept_stop_note(self.planned, t)
        if kept:
            note = QLabel(f"✓  {kept}", objectName="caption")
            note.setWordWrap(True)
            self.fields.addWidget(note)
        self._add_suggestions(t)
        for name, why in self.planned.blank.items():
            mine = getattr(t, name)
            if fs.suggestion_text(self.planned, name, t):
                continue
            if mine is not None:  # nothing found, but the trade already has one you entered: it's kept, not blank
                note = QLabel(f"✓  {fs.FIELD_LABELS[name]} stays {fmt_num(mine)} (yours) — nothing found to compare: "
                              f"{why}.", objectName="caption")
            else:
                note = QLabel(f"⚠  {fs.FIELD_LABELS[name]} left blank: {why}.", objectName="overrideMark")
            note.setWordWrap(True)
            self.fields.addWidget(note)
        for text in fs.notes_on(self.planned, t):
            note = QLabel(f"⚠  {text}", objectName="overrideMark")
            note.setWordWrap(True)
            self.fields.addWidget(note)

    def _add_suggestions(self, t: Trade):
        """What was read from the chart picture: it is asked on the trade, where its picture can be looked at."""
        for name in (*fs.SHOT_KINDS, recovery.MORE):
            text = fs.suggestion_text(self.planned, name, t)
            if text:
                self.fields.addWidget(QLabel(f"{text} on the trade after you press Apply", objectName="fieldFlag"))
                because = self.planned.blank.get(name, "your targets don’t cover the whole position")
                why = QLabel(f"Only a suggestion: {because}.", objectName="caption")
                why.setWordWrap(True)
                self.fields.addWidget(why)

    def _add_shot_section(self, t: Trade):
        """The chart picture: a thumbnail and the box to attach it.
        Ticked for a new trade or a trade with no pictures yet, and when a price read from it is to be checked. Else a
        trade that already has pictures only gets another one if you tick it (a second screenshot used to add the same chart
        again, or another contract's chart)."""
        if self.shot is None:
            return
        shot = self.shot
        self.fields.addSpacing(XS)
        self.fields.addWidget(QLabel(caps("From the chart picture"), objectName="section"))
        row = QHBoxLayout()
        row.setSpacing(M)
        thumb = QLabel()
        thumb.setPixmap(self._shot_pix.scaledToWidth(min(320, self._shot_pix.width()), Qt.SmoothTransformation))
        row.addWidget(thumb, 0, Qt.AlignTop)
        side = QVBoxLayout()
        side.setSpacing(XS)
        has, asks = len(t.images), self.asks_more(t)
        box = QCheckBox("Attach this chart picture to the trade" +
                        (f" (it already has {has} picture{'s' * (has != 1)})" if has else ""))
        box.setChecked(asks or not has)
        box.setToolTip("Saved with the trade's screenshots, like one you pasted in")
        self.boxes[fs.SCREENSHOT] = box
        side.addWidget(box)
        if asks:
            side.addWidget(QLabel("Without it, the prices read from it aren’t suggested", objectName="caption"))
        side.addWidget(QLabel(f"{shot.width} × {shot.height} px", objectName="caption"))
        view = QPushButton("View full size", objectName="link")
        view.setAutoDefault(False)   # never the Enter button: that is Apply
        view.clicked.connect(lambda: ImageViewer(self._shot_pix, "Chart picture", "", self).exec())
        side.addWidget(view)
        side.addStretch()
        row.addLayout(side, 1)
        self.fields.addLayout(row)

    def _new_trade_preview(self) -> QLabel:
        """What 'Create a new trade' will save, so nothing about it is a surprise."""
        trip = self.p.trip
        t = fs.new_trade(trip, self.known_symbols)
        if t.is_open:
            return self._preview([f"New open trade:  {self._traded(t)}",
                                  f"Entry {fmt_clock(trip.entry_at)} @ {shown(trip.entry_price)}",
                                  "Left out of your stats until it closes"])
        pnl = fs.gross_pnl(trip)
        result = ("Breakeven" if t.is_breakeven else
                  f"{t.outcome.title()} {money(pnl)} (from the fills, before commissions)" if pnl is not None else
                  f"{t.outcome.title()} — amount $0, type it in ({trip.root} has no $ per point in config.py)")
        lines = [
            f"New trade:  {self._traded(t)}",
            f"Entry {fmt_clock(trip.entry_at)} @ {shown(trip.entry_price)}   →   "
            f"exit {fmt_clock(trip.exit_at)} @ {shown(trip.exit_price)}",
            f"Result: {result}",
            fs.contract_line(trip.root),
        ]
        return self._preview(lines)

    def _traded(self, t: Trade) -> str:
        trip = self.p.trip
        return (f"{t.symbol}  ·  {trip.direction}  ·  {fmt_num(trip.contracts)} contract"
                f"{'s' * (trip.contracts != 1)}  ·  {trip.entry_at.strftime('%a %d %b')}")

    def _preview(self, lines: list[str]) -> QLabel:
        lines.append(f"Account: {self.account_name or 'your last-used account'}  ·  flagged “Needs review” so you add "
                     "the strategy (and anything left blank below)")
        label = QLabel("\n".join(lines), objectName="caption")
        label.setWordWrap(True)
        return label


class FillReviewDialog(QDialog):
    """Shows what the fills match and what they'd fill in. Nothing is saved until you press Apply."""

    def __init__(self, db: Database, payload: dict, busy_id: int | None = None, parent=None):
        super().__init__(parent)
        self.db = db
        self.applied: set[int] = set()  # trade ids changed, for the caller to refresh
        self.blank_prices: dict[int, dict[str, str]] = {}  # trade id -> {field: why} left blank
        self.setWindowTitle(TITLE)
        room = QApplication.primaryScreen().availableGeometry()   # never taller than the screen (a laptop, or 150 %)
        self.resize(min(900, room.width() - 40), min(820, room.height() - 60))
        parsed = fs.parse_payload(payload)
        trades = {t.id: t for t in db.trades(open_too=True)}
        # Every fill already on a journal trade, by its key and by its order number: a trade that came from a CSV
        # import (or was read while an order was only partly filled) is recognised as the same trade.
        stored_keys, order_links = fs.journal_links(db)
        proposals = fs.propose(fs.round_trips(parsed.fills, parsed.orders, fs.known_positions(db)),
                               list(trades.values()), stored_keys, order_links)
        self.proposals = proposals
        # Only the latest whole position (closed, or shown to be open) is set to "Create a new trade". Older ones that
        # aren't in the journal are listed apart, set to "Don't apply"; one that can't be relied on can't be created.
        fs.validate(proposals, parsed, list(trades.values()))
        latest, no_latest = fs.latest_position(proposals)
        creating = {id(p) for p in (latest, fs.turned_from(proposals)) if p is not None}   # both halves of a flip
        older_ids = {id(p) for p in fs.older_unmatched(proposals)}
        # What the chart shows belongs to the position with the most recent fill (the trade you just closed or opened),
        # and only to one in the contract the chart shows (its title, when one is given).
        shot, shot_problem = read_screenshot(payload)
        shot_for, shot_note = (fs.picture_position(proposals, str(payload.get("chartTitle") or ""))
                               if shot is not None else (None, ""))
        if shot is not None:
            log(f"chart title {str(payload.get('chartTitle') or '(not sent)')[:60]!r} -> picture for "
                f"{shot_for.trip.root + ' ' + format(shot_for.trip.entry_at, '%H:%M:%S') if shot_for else 'none'}"
                f"{' (' + shot_note + ')' if shot_note else ''}")
        # Stop loss / take profit per position, from the orders that protected it.
        trips = [p.trip for p in proposals]
        # A stop trailed after the entry shows its last price in the Orders table. What earlier screenshots saw of the orders
        # (usually while the trade was open) shows where it started.
        planned = {id(p): fs.planned_prices(p.trip, trips, parsed.orders, db.sightings(fs.sighted_as(p.trip)))
                   for p in proposals}
        labels = fs.order_labels(payload)
        log(f"order labels the chart had as text: {[v.price for v in labels.values] or 'none'}")
        for p in proposals:   # only what is still missing is looked for further, on the chart the picture shows
            others = [] if p is not shot_for else [partial(read_labels, shot, payload.get("chartArea"))]
            if others and not p.trip.complete:   # (an order still has its label while it is working)
                others.insert(0, lambda: labels)
            fs.recover(planned[id(p)], p.trip, trades.get(p.trade_id), others,
                       fs.known_track(db, p.trade_id) if p.trade_id in trades else None)
            if p.trade_id in trades:
                planned[id(p)].readings = fs.still_to_ask(db, trades[p.trade_id], planned[id(p)].readings)
        if parsed.orders is None:
            log("no orders sent")
        else:
            log(f"{len(parsed.orders)} order(s): " + "; ".join(f"{o.root} {o.describe()}" for o in parsed.orders[:40]))
        for p in proposals:
            pl = planned[id(p)]
            log(f"stop/target for {p.trip.root} {p.trip.entry_at:%H:%M:%S}: "
                f"{ {k: v[0] for k, v in pl.prices.items()} } {pl.prices and [v[1] for v in pl.prices.values()]} "
                f"blank {pl.blank} {pl.notes or ''}")
        for p in proposals:   # a trade that is still open is kept up to date, whatever it is that changed (but not
            # from fills that may be missing: apply refuses those, so the card isn't set up for it)
            if (p.status == fs.IN_JOURNAL and not p.missing and p.trip.only_open
                    and fs.decides(db, trades[p.trade_id], p.trip)
                    and fs.has_news(db, trades[p.trade_id], p.trip, planned[id(p)])):
                p.status = fs.CLEAR
        # Positions already read are shown again only when their orders have a stop or target the trade is still
        # missing, or the chart picture has one or is for a trade that has no picture yet. So a repeat screenshot says
        # "nothing new" when nothing is, and an old trade doesn't come back just because a new picture was taken.
        def news(p) -> bool:
            t, plan = trades.get(p.trade_id), planned[id(p)]
            return t is not None and (any(c.state == fs.FILL for c in fs.price_changes(plan, t))
                                      or fs.asks_more(db, t, plan) or (p is shot_for and not t.images)
                                      or fs.ending_news(db, p.trip, t, plan))
        shown = [p for p in proposals if p.status != fs.IN_JOURNAL or news(p)]
        shown_ids = {id(p) for p in shown}
        in_journal = sum(p.status == fs.IN_JOURNAL and id(p) not in shown_ids for p in proposals)
        log(f"review: {len(parsed.fills)} usable fill(s) -> " + ("; ".join(
            f"{p.trip.root} {p.trip.direction} {fmt_num(p.trip.contracts)} {p.trip.entry_at:%Y-%m-%d %H:%M:%S}"
            f"{' -> ' + format(p.trip.exit_at, '%H:%M:%S') if p.trip.complete else ' (open)'}: {p.status}"
            f"{' trade #' + str(p.trade_id) if p.trade_id else ''}"
            f"{' (latest: set to create)' if id(p) in creating else ' (older)' if id(p) in older_ids else ''}"
            f"{' [no new trade: ' + ' / '.join(p.blocked) + ']' if p.blocked else ''}"
            for p in proposals) or "no positions") +
            (f" | problems: {parsed.problems}" if parsed.problems else "") +
            (f" | warnings: {parsed.warnings}" if parsed.warnings else "") + f" | {parsed.zone_note}")

        root = QVBoxLayout(self)
        root.setContentsMargins(L, L, L, L)
        root.setSpacing(M)
        root.addWidget(QLabel("Fills from TradingView", objectName="h2"))
        counts = {s: sum(p.status == s and id(p) not in older_ids for p in shown)
                  for s in (fs.CLEAR, fs.CONFIRM, fs.UNMATCHED)}
        summary = [f"{len(parsed.fills)} fill{'s' * (len(parsed.fills) != 1)} → {len(proposals)} position"
                   f"{'s' * (len(proposals) != 1)}",
                   f"{counts[fs.CLEAR]} clear", f"{counts[fs.CONFIRM]} to confirm",
                   f"{counts[fs.UNMATCHED]} with no matching trade"]
        if older_ids:
            summary.append(f"{len(older_ids)} older, not in your journal")
        if in_journal:
            summary.append(f"{in_journal} already in your journal")
        root.addWidget(QLabel("  ·  ".join(summary), objectName="muted"))
        self.no_latest: QLabel | None = None
        if no_latest:  # why nothing is set to be created, before anything else
            self.no_latest = QLabel(f"⚠  {no_latest}", objectName="overrideMark")
            self.no_latest.setWordWrap(True)
            self.no_latest.setTextInteractionFlags(Qt.TextSelectableByMouse)
            root.addWidget(self.no_latest)
        self.still_open: QLabel | None = None
        if fs.still_open(proposals):  # the latest trade is simply still open: said plainly, it is no fault
            self.still_open = QLabel(fs.still_open(proposals), objectName="caption")
            self.still_open.setWordWrap(True)
            root.addWidget(self.still_open)
        # What stops every position of this screenshot becoming a new trade (the table hadn't finished loading, rows
        # were skipped, the time zone is unknown…): said here, once, even when every card is hidden as already
        # in the journal.
        self.blocking: QLabel | None = None
        unsaid = parsed.blocks.get("", [])
        if unsaid:
            self.blocking = QLabel("⚠  No new trade can be created from these fills:\n"
                                   + "\n".join(f"• {why}" for why in unsaid), objectName="overrideMark")
            self.blocking.setWordWrap(True)
            self.blocking.setTextInteractionFlags(Qt.TextSelectableByMouse)
            root.addWidget(self.blocking)
        info = [parsed.zone_note, *(f"{why}." for why in parsed.warnings),
                "Ticked boxes fill in empty fields. Anything you already entered is only replaced if you tick it."]
        if shot is None and not shot_problem:
            info.append("Read from your pictures of the Orders table, so there is no chart picture to attach.")
        if shot_problem:
            info.append(shot_problem)
        elif shot is not None and shot_for is None:
            info.append(shot_note or "The chart picture wasn't used: there's no position in these fills to attach it to.")
        elif shot is not None and id(shot_for) not in shown_ids:
            info.append(f"The chart picture is for your latest position ({shot_for.trip.root} "
                        f"{fmt_clock(shot_for.trip.entry_at)}), which is already in your journal and has pictures, so "
                        "it wasn't offered again.")
        problems = "Problems reading the Orders table:\n" + "\n".join(f"• {p}" for p in parsed.problems)
        if parsed.problems and len(parsed.problems) <= self.PROBLEMS_INLINE:
            info.append(problems)
        note = QLabel("\n".join(info), objectName="caption")
        note.setWordWrap(True)
        root.addWidget(note)
        self.problems: QLabel | None = None
        if len(parsed.problems) > self.PROBLEMS_INLINE:  # every one of them, in a list that scrolls
            self.problems = QLabel(problems, objectName="caption")
            self.problems.setWordWrap(True)
            self.problems.setTextInteractionFlags(Qt.TextSelectableByMouse)
            holder = QWidget(objectName="page")
            hl = QVBoxLayout(holder)
            hl.setContentsMargins(0, 0, S, 0)
            hl.addWidget(self.problems)
            hl.addStretch()
            listing = QScrollArea()
            listing.setWidgetResizable(True)
            listing.setFrameShape(QFrame.NoFrame)
            listing.setFixedHeight(120)
            listing.setWidget(holder)
            root.addWidget(listing)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        body = QWidget(objectName="page")
        bl = QVBoxLayout(body)
        bl.setContentsMargins(0, 0, S, 0)
        bl.setSpacing(S)
        known_symbols = db.symbols(active_only=False) + db.traded_symbols()
        account = db.accounts_by_id().get(db.sticky_account_id())

        def decided(p, t: Trade) -> list[str] | None:
            return fs.found_notes(db, t, p.trip, planned[id(p)]) if fs.decides(db, t, p.trip) else None

        self.cards = [_TripCard(p, trades, busy_id, known_symbols, account.name if account else "",
                                shot if p is shot_for else None, planned[id(p)], create_default=id(p) in creating,
                                older=id(p) in older_ids, fills_decide=partial(decided, p),
                                asks_more=partial(fs.asks_more, db, planned=planned[id(p)])) for p in shown]
        self.older_cards = [c for c in self.cards if id(c.p) in older_ids]
        for c in self.cards:
            if c not in self.older_cards:
                bl.addWidget(c)
        if len(self.cards) == len(self.older_cards):
            empty = QLabel("No usable fills were received." if not proposals else
                           "Nothing new to apply — your latest fills are already in your journal." if self.cards else
                           "Nothing new to apply — these fills are already in your journal.", objectName="empty")
            empty.setAlignment(Qt.AlignCenter)
            bl.addWidget(empty)
        if self.older_cards:  # apart and below: never set to create, only if you choose it on one yourself
            bl.addWidget(QLabel(caps("Older trades in the Orders table that aren't in your journal"),
                                objectName="section"))
            every = all(c.combo.findData(NEW_TRADE) >= 0 for c in self.older_cards)
            apart = QLabel("Only your latest trade is set to be created. These are left alone "
                           "unless you choose a trade, or “Create a new trade”, on one of them yourself."
                           + ("" if every else " Where a card has no “Create a new trade”, it says why."),
                           objectName="caption")
            apart.setWordWrap(True)
            bl.addWidget(apart)
            for c in self.older_cards:
                bl.addWidget(c)
        self.open_trade_id: int | None = None  # set by an "Open trade" link; the main window opens it
        done = [p for p in proposals if p.status == fs.IN_JOURNAL and p.trade_id in trades and id(p) not in shown_ids]
        if done:  # say where the already saved positions went, so "nothing new" never looks like "nothing happened"
            bl.addWidget(QLabel(caps("Already in your journal"), objectName="section"))
            for p in done:
                row = QHBoxLayout()
                row.setSpacing(M)
                row.addWidget(QLabel(
                    f"✓  {p.trip.root} {p.trip.direction} {fmt_num(p.trip.contracts)}  "
                    f"{fmt_clock(p.trip.entry_at)} → {fmt_clock(p.trip.exit_at) if p.trip.complete else 'open'}   "
                    f"→  {_trade_label(trades[p.trade_id])}", objectName="caption", textFormat=Qt.PlainText))
                link = QPushButton("Open trade", objectName="link")
                link.setAutoDefault(False)   # never the Enter button: that is Apply
                link.setToolTip("Close this window and show that trade in the journal")
                link.clicked.connect(lambda _=False, tid=p.trade_id: self._open(tid))
                row.addWidget(link)
                row.addStretch()
                bl.addLayout(row)
        bl.addStretch()
        scroll.setWidget(body)
        root.addWidget(scroll, 1)

        buttons = QHBoxLayout()
        buttons.addStretch()
        if self.cards:
            cancel = QPushButton("Cancel")
            cancel.setAutoDefault(False)
            cancel.clicked.connect(self.reject)
            self.apply_btn = QPushButton("Apply", objectName="primary")
            # Enter is Apply. (Otherwise Qt makes the first button that can take the focus the Enter button: an
            # "Open trade" link or Cancel, which closed the review and left the latest trade uncreated.)
            self.apply_btn.setDefault(True)
            self.apply_btn.clicked.connect(self._apply)
            buttons.addWidget(cancel)
            buttons.addWidget(self.apply_btn)
        else:  # nothing to apply: no Apply button that looks clickable but isn't
            self.apply_btn = QPushButton("Apply")
            self.apply_btn.setEnabled(False)
            self.apply_btn.hide()
            close = QPushButton("Close", objectName="primary")
            close.setDefault(True)
            close.clicked.connect(self.reject)
            buttons.addWidget(close)
        root.addLayout(buttons)

    PROBLEMS_INLINE = 6  # up to this many problems sit with the notes at the top; more get their own scrolling list
    def _open(self, trade_id: int):
        """An "Open trade" link. When a card is set to save something, that is asked about first, so a trade set to be
        created is never dropped without a word."""
        if any(c.trade_id() is not None and c.trade_id() != c.busy_id for c in self.cards):
            choice = QMessageBox.question(
                self, TITLE,
                "What this window is set to do isn't saved yet.\n\nApply: save it, then open that trade.\n"
                "Discard: open that trade and save nothing from these fills.\nCancel: stay here.",
                QMessageBox.Apply | QMessageBox.Discard | QMessageBox.Cancel, QMessageBox.Apply)
            if choice == QMessageBox.Apply:
                if self._apply():
                    self.open_trade_id = trade_id   # the one you clicked, rather than the trade just created
                return
            if choice != QMessageBox.Discard:
                return
        self.open_trade_id = trade_id
        self.reject()  # nothing was applied

    def showEvent(self, event):
        super().showEvent(event)
        QTimer.singleShot(0, lambda: bring_to_front(self))

    def reject(self):
        log("review closed without applying" if not self.applied else "review closed")
        super().reject()

    def _apply(self) -> bool:
        """Saves what the cards are set to. True when that closed the window (False: it is still open, after saying
        why nothing was saved)."""
        chosen = [(c, c.trade_id()) for c in self.cards if c.trade_id() is not None and c.trade_id() != c.busy_id
                  # fills already read: only worth applying if something was ticked, or is to be asked on the trade
                  and not (c.p.status == fs.IN_JOURNAL and c.trade_id() != NEW_TRADE and not c.chosen_fields()
                           and not c.planned.readings)]
        for c in self.cards:   # nothing to write there, but what you left unticked isn't ticked again next time
            if c.p.status == fs.IN_JOURNAL and c.trade_id() not in (None, NEW_TRADE, c.busy_id) and not c.chosen_fields():
                self.db.set_offered(c.trade_id(), c.boxes.keys() & closing.LABELS.keys())
        log("Apply pressed: " + ("; ".join(
            f"{c.p.trip.root} {c.p.trip.entry_at:%H:%M:%S} -> {'NEW TRADE' if tid == NEW_TRADE else '#' + str(tid)}"
            f" fields {sorted(c.chosen_fields())}" for c, tid in chosen) or "nothing chosen"))
        ids = [tid for _c, tid in chosen if tid != NEW_TRADE]
        if len(ids) != len(set(ids)):
            QMessageBox.information(self, TITLE, "Two positions are set to the same trade. "
                                                        "Choose “Don't apply” for one of them.")
            return False
        if not chosen:
            self.reject()
            return True
        # A trade another position of this screenshot is already on is never in a card's list; refused here too, at the
        # point of writing, so two trades can't end up merged into one.
        for c, tid in chosen:
            if c.p.linked is None and any(p.linked == tid for p in self.proposals):
                QMessageBox.information(self, TITLE, as_written(
                    f"{_trade_label(self.db.trade(tid))} already holds the fills of another position here, so it "
                    "can't be this one's trade too. Choose another trade or “Don't apply” for it."))
                return False
        notes, failed, created = [], [], []
        for c, tid in chosen:
            try:
                if tid == NEW_TRADE:
                    if c.p.blocked:  # never offered on such a card; refused here too, at the point of writing
                        raise ValueError("a new trade can't be created from these fills: " + "; ".join(c.p.blocked))
                    tid, new_notes = fs.create(self.db, c.p.trip, c.shot, c.chosen_fields(), c.planned)
                    created.append(tid)
                else:
                    new_notes = fs.apply(self.db, tid, c.p.trip, c.chosen_fields(), c.shot, c.planned, c.p.missing)
                for n in new_notes:
                    notes.append(f"{_trade_label(self.db.trade(tid))}: {n}")
                self.applied.add(tid)
                asked = {s.field for s in self.db.readings(tid) if not s.answer}
                # Outline the take profit / stop loss left blank when the trade opens (only empty boxes).
                self.blank_prices[tid] = {n: why for n, why in c.planned.blank.items() if n not in asked}
            except Exception as e:  # one bad row shouldn't lose the others
                log_error(f"applying {c.p.trip.root} {c.p.trip.entry_at:%H:%M:%S}")
                failed.append(f"{c.p.trip.root} {fs.moment(c.p.trip.entry_at, False)}: {e}")
        log(f"result: created {created}, updated {sorted(self.applied - set(created))}, failed {failed}")
        if created:
            self.open_trade_id = created[0]  # show the new trade so you can finish it
        updated = len(self.applied) - len(created)
        parts = ([f"Created {len(created)} new trade{'s' * (len(created) != 1)}"] if created else []) + \
                ([f"updated {updated} trade{'s' * (updated != 1)}"] if updated else [])
        message = (" and ".join(parts) or "Nothing was changed") + "."
        message = message[0].upper() + message[1:]
        if notes:
            message += "\n\n" + "\n".join(notes)
        if failed:
            message += "\n\nCouldn't apply:\n" + "\n".join(failed)
        QMessageBox.information(self, TITLE, as_written(message))   # (it names trades: their symbols and strategies)
        self.accept()
        return True
