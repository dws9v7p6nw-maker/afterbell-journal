"""Review › Calendar: a month grid of daily P&L. Each day drops down its trades."""
from __future__ import annotations

import calendar
from datetime import date

from PySide6.QtCore import QPoint, QSize, Qt, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QScrollArea, QSizePolicy, QToolButton, QVBoxLayout,
    QWidget,
)

import home_zone
from config import money
from db import Database, Trade
from style import BORDER_STRONG, LOSS_TINT, M, PHONE, S, SURFACE_2, WIN_TINT, XL, XS, L, asset, caps
from widgets import Card

WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
DAY_HEIGHT = 108
POPUP_MIN_WIDTH = 360

# Day tints: (fill, border, border on hover)
if PHONE:  # soft green / red like the phone; the edge shows on hover
    PROFIT_DAY = (WIN_TINT, WIN_TINT, "#1d5a2b")
    LOSS_DAY = (LOSS_TINT, LOSS_TINT, "#6a2420")
else:
    PROFIT_DAY = (WIN_TINT, "#1f3a2c", "#2d5640")
    LOSS_DAY = (LOSS_TINT, "#432428", "#5e3237")
import style as _style  # noqa: E402

_LAB = _style.LAB
if _LAB:  # design-lab looks bring their own day colours (style_lab_*.py)
    PROFIT_DAY, LOSS_DAY = _style.CAL_PROFIT_DAY, _style.CAL_LOSS_DAY


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'s' * (n != 1)}"


class TradeRow(QFrame):
    """One trade in a day's dropdown. Click to open its full review."""

    clicked = Signal()

    def __init__(self, t: Trade, parent=None):
        super().__init__(parent, objectName="popRow")
        self.setAttribute(Qt.WA_Hover)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip("Open the full trade review")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(M, S, M, S)
        lay.setSpacing(S)
        if t.needs_review:
            flag = QLabel("⚑", objectName="flagMark")
            flag.setToolTip("Needs review")
            lay.addWidget(flag)
        col = QVBoxLayout()
        col.setSpacing(2)
        # the symbol, account and strategy are shown as written, never as HTML (they can come from a file or a backup)
        col.addWidget(QLabel("  ·  ".join(b for b in (t.times_label, t.symbol or "—") if b), objectName="rowTitle",
                             textFormat=Qt.PlainText))
        sub = [t.account_name, t.strategy_label, " / ".join(t.sessions), t.duration_label]
        col.addWidget(QLabel("  ·  ".join(b for b in sub if b) or " ", objectName="caption", textFormat=Qt.PlainText))
        lay.addLayout(col, 1)
        lay.addWidget(QLabel("Breakeven" if t.is_breakeven else money(t.pnl),
                             objectName="muted" if t.is_breakeven else "pnlPos" if t.is_win else "pnlNeg"))
        lay.addWidget(QLabel("→", objectName="caption"))

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()
        super().mouseReleaseEvent(event)


class DayPopup(QWidget):
    """The dropdown under a day: every trade taken that day."""

    def __init__(self, day: date, trades: list[Trade], on_open, on_close, parent=None):
        super().__init__(parent, Qt.Popup | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self._on_close = on_close
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        panel = Card(padding=S)
        if PHONE or _LAB:
            panel.set_colors(SURFACE_2, BORDER_STRONG, shadow=True)  # floats over the calendar
        outer.addWidget(panel)
        lay = QVBoxLayout(panel)
        lay.setSpacing(2)
        head = QHBoxLayout()
        head.setContentsMargins(XS, XS, XS, XS)
        net = sum(t.pnl for t in trades)
        head.addWidget(QLabel(day.strftime("%A %d %B").replace(" 0", " "), objectName="rowTitle"))
        head.addStretch()
        head.addWidget(QLabel(f"{_plural(len(trades), 'trade')}  ·  ", objectName="caption"))
        head.addWidget(QLabel(money(net), objectName="pnlPos" if net >= 0 else "pnlNeg"))
        lay.addLayout(head)
        scroll = QScrollArea()   # a busy day is longer than the screen
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        body = QWidget()
        rows = QVBoxLayout(body)
        rows.setContentsMargins(0, 0, 0, 0)
        rows.setSpacing(2)
        for t in sorted(trades, key=lambda t: (t.trade_time or "99", t.id)):
            row = TradeRow(t)
            row.clicked.connect(lambda tid=t.id: (self.close(), on_open(tid)))
            rows.addWidget(row)
        scroll.setWidget(body)
        body.setAutoFillBackground(False)   # (the panel shows through)
        lay.addWidget(scroll)

    def hideEvent(self, event):
        self._on_close()
        super().hideEvent(event)


class DayCell(Card):
    """One square of the month grid."""

    def __init__(self, day: date, trades: list[Trade], in_month: bool, on_open, parent=None):
        super().__init__(padding=M, hoverable=bool(trades), parent=parent)
        self.day, self.trades, self._on_open = day, trades, on_open
        self.setFixedHeight(DAY_HEIGHT)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        lay = QVBoxLayout(self)
        lay.setSpacing(2)

        top = QHBoxLayout()
        top.setSpacing(XS)
        num = QLabel(str(day.day), objectName="dayNum")
        num.setProperty("muted", not in_month)
        num.setProperty("today", day == home_zone.today())
        if day == home_zone.today():
            num.setToolTip("Today")
        top.addWidget(num)
        top.addStretch()
        self.toggle = None
        if trades:
            self.toggle = QToolButton(objectName="dayToggle")
            self.toggle.setIcon(QIcon(asset("chevron")))
            self.toggle.setIconSize(QSize(16, 16))
            self.toggle.setToolTip("Show this day's trades")
            self.toggle.clicked.connect(self.open_popup)
            top.addWidget(self.toggle)
        lay.addLayout(top)
        lay.addStretch()

        if trades:
            net = sum(t.pnl for t in trades)
            tone = "pos" if net > 0 else "neg" if net < 0 else ""
            pnl = QLabel(money(net), objectName="dayPnl")
            pnl.setProperty("tone", tone)
            lay.addWidget(pnl)
            flagged = sum(t.needs_review for t in trades)
            meta = _plural(len(trades), "trade") + (f"  ·  ⚑ {flagged}" if flagged else "")
            lay.addWidget(QLabel(meta, objectName="caption"))
            if tone == "pos":
                self.set_colors(*PROFIT_DAY)
            elif tone == "neg":
                self.set_colors(*LOSS_DAY)
            if _LAB and _style.CAL_BAR and tone:
                self.set_bar(_style.WIN if tone == "pos" else _style.LOSS)
            self.setCursor(Qt.PointingHandCursor)
            self.setToolTip("Click to list this day's trades")
        if not in_month:
            # days from the neighbouring months recede (new look: hairline only, their numbers fade)
            if PHONE:
                self.set_colors(None)
            elif _LAB:
                self.set_colors(*_style.CAL_OUTSIDE)
                self.set_bar(None)
            else:
                self.set_colors("#11141a", "#1b1f27", "#1b1f27")

    def mouseReleaseEvent(self, event):
        if self.trades and event.button() == Qt.LeftButton:
            self.open_popup()
        super().mouseReleaseEvent(event)

    def open_popup(self):
        if self.toggle is not None:
            self.toggle.setIcon(QIcon(asset("chevron_up")))
        popup = DayPopup(self.day, self.trades, self._on_open, self._popup_closed, self)
        popup.setFixedWidth(max(self.width(), POPUP_MIN_WIDTH))
        popup.adjustSize()
        below = self.mapToGlobal(QPoint(0, self.height() - Card.SHADOW[3]))
        screen = self.screen().availableGeometry()
        x = min(below.x(), screen.right() - popup.width())
        y = below.y() if below.y() + popup.height() <= screen.bottom() else \
            self.mapToGlobal(QPoint(0, 0)).y() - popup.height()  # no room below: open upwards
        popup.move(x, max(y, screen.top()))
        popup.show()

    def _popup_closed(self):
        if self.toggle is not None:
            self.toggle.setIcon(QIcon(asset("chevron")))


class CalendarView(QWidget):
    openTrade = Signal(int)

    def __init__(self, db: Database, parent=None):
        super().__init__(parent)
        self.db = db
        self.account_id: int | None = None  # set by the Review tab's account filter (None = all)
        today = home_zone.today()
        self.year, self.month = today.year, today.month

        root = QVBoxLayout(self)
        root.setContentsMargins(XL, M, XL, 0)
        root.setSpacing(L + XS)

        bar = QHBoxLayout()
        bar.setSpacing(S)
        titles = QVBoxLayout()
        titles.setSpacing(2)
        self.title = QLabel(objectName="h1")
        self.summary = QLabel(objectName="muted")
        titles.addWidget(self.title)
        titles.addWidget(self.summary)
        bar.addLayout(titles)
        bar.addStretch()
        self.prev_btn = QPushButton("‹", objectName="nav")
        self.prev_btn.setToolTip("Previous month")
        self.next_btn = QPushButton("›", objectName="nav")
        self.next_btn.setToolTip("Next month")
        for b in (self.prev_btn, self.next_btn):
            b.setFixedWidth(40)
        self.prev_btn.clicked.connect(lambda: self.step(-1))
        self.next_btn.clicked.connect(lambda: self.step(1))
        today_btn = QPushButton("Today")
        today_btn.clicked.connect(self.go_today)
        bar.addWidget(today_btn)
        bar.addSpacing(XS)
        bar.addWidget(self.prev_btn)
        bar.addWidget(self.next_btn)
        root.addLayout(bar)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        body = QWidget(objectName="page")
        self.grid = QGridLayout(body)
        self.grid.setContentsMargins(0, 0, M, XL - 6)
        self.grid.setHorizontalSpacing(Card.GRID_HGAP - 4)
        self.grid.setVerticalSpacing(Card.STACK_GAP - 4)
        for c, name in enumerate(WEEKDAYS):
            lbl = QLabel(caps(name), objectName="section")
            lbl.setContentsMargins(M + 2, 0, 0, XS)
            self.grid.addWidget(lbl, 0, c)
            self.grid.setColumnStretch(c, 1)
        self.grid.setRowStretch(7, 1)
        scroll.setWidget(body)
        root.addWidget(scroll, 1)
        self._cells: list[DayCell] = []

    def step(self, months: int):
        index = self.year * 12 + (self.month - 1) + months
        self.year, self.month = divmod(index, 12)
        self.month += 1
        self.refresh()

    def go_today(self):
        today = home_zone.today()
        self.year, self.month = today.year, today.month
        self.refresh()

    def show_month(self, year: int, month: int):
        self.year, self.month = year, month
        self.refresh()

    def refresh(self):
        y, m = self.year, self.month
        weeks = calendar.Calendar(firstweekday=0).monthdatescalendar(y, m)
        first, last = weeks[0][0], weeks[-1][-1]
        by_day: dict[str, list[Trade]] = {}
        for t in self.db.trades("WHERE trade_date BETWEEN ? AND ?", (first.isoformat(), last.isoformat())):
            if self.account_id is None or t.account_id == self.account_id:
                by_day.setdefault(t.trade_date, []).append(t)

        for cell in self._cells:
            self.grid.removeWidget(cell)
            cell.hide()
            cell.deleteLater()
        self._cells = []
        for r, week in enumerate(weeks, start=1):
            for c, day in enumerate(week):
                cell = DayCell(day, by_day.get(day.isoformat(), []), day.month == m, self.openTrade.emit)
                self.grid.addWidget(cell, r, c)
                self._cells.append(cell)

        month_trades = [t for d, ts in by_day.items() if d[:7] == f"{y:04d}-{m:02d}" for t in ts]
        self.title.setText(date(y, m, 1).strftime("%B %Y"))
        if month_trades:
            days = {}
            for t in month_trades:
                days[t.trade_date] = days.get(t.trade_date, 0) + t.pnl
            green = sum(v > 0 for v in days.values())
            red = sum(v < 0 for v in days.values())
            net = sum(days.values())
            self.summary.setText(
                f"{_plural(len(month_trades), 'trade')}  ·  {_plural(len(days), 'trading day')}  ·  "
                f"{green} green / {red} red  ·  {money(net)}"
            )
        else:
            self.summary.setText("No trades this month")
