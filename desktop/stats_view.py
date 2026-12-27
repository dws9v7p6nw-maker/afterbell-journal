"""Stats tab: headline tiles, equity curve and breakdowns, all filterable by every trade field."""
from __future__ import annotations

from datetime import date

from PySide6.QtCore import QPointF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QAbstractItemView, QButtonGroup, QComboBox, QFrame, QGridLayout, QHBoxLayout, QHeaderView, QLabel, QPushButton, QScrollArea,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

import home_zone
from config import (
    OTHER_STRATEGY, OUTSIDE_SESSIONS, RR_THRESHOLDS, SESSIONS, account_label, fmt_hour, money, session_opens_today,
)
from db import Database
from questions import Question
from stats import (
    MIN_REPORT_TRADES, NO_STRATEGY, PARTIALS_METHOD, PERIOD_NOUN, SHARPE_METHOD, STATS, account_breakdown,
    answer_breakdown, best_by_net, filter_trades, focus_sentence, risk_size_breakdown, stat_partials, stat_sharpe, stat_sharpe_rules,
    hour_breakdown, in_period, mistake_costs, period_label, period_start, periods_spanned, rating_groups, replies, report_numbers,
    rules_split, session_breakdown, shift_period, split_by_answer, stat_avg_r, stat_expectancy, stat_net,
    stat_profit_factor, stat_top_mistake, stat_trades, stat_win_rate, strategy_breakdown, summarize, symbol_breakdown,
    tag_breakdown,
)
from style import ANSWER_COLOURS, BORDER, CAPTION, CONTROL_H, FONT, LOSS, MUTED, WIN, L, M, S, XL, XS, caps
import style as _style

_LAB_PAINT_EQUITY = getattr(_style, "paint_equity", None)  # design-lab looks draw the chart their own way
from widgets import (
    GROUP_LABEL_WIDTH, Card, FlowLayout, TagButton, add_tag_groups, as_written, card, clear_layout, repolish,
    toggle_pill,
)

TILE_COLUMNS = 4
DOUBLE_CLICK_HINT = "Double-click a row to filter by it. Click a column header to sort."


class StatTile(Card):
    def __init__(self, title: str, parent=None):
        super().__init__(padding=L + 2, parent=parent)
        lay = QVBoxLayout(self)
        lay.setSpacing(XS)
        lay.addWidget(QLabel(caps(title), objectName="section"))
        lay.addSpacing(2)
        self.value = QLabel(objectName="statValue", textFormat=Qt.PlainText)   # (can be a tag's name: as written)
        self.value.setWordWrap(True)
        self.sub = QLabel(objectName="caption")
        self.sub.setWordWrap(True)
        lay.addWidget(self.value)
        lay.addWidget(self.sub)

    def set_result(self, r):
        self.value.setText(r.value)
        self.value.setProperty("tone", r.tone)
        repolish(self.value)
        self.sub.setText(as_written(r.sub))   # (the review report puts its own HTML here: see _compare)


def answer_pens(question: Question) -> dict[int | None, QPen]:
    """How each answer to a question is drawn: solid in each of the colours, then dashed, then dotted."""
    pens = {}
    for n, (answer, _label) in enumerate(replies(question)):
        turn, colour = divmod(n, len(ANSWER_COLOURS))
        pens[answer] = QPen(QColor(ANSWER_COLOURS[colour]), 2, (Qt.SolidLine, Qt.DashLine, Qt.DotLine)[turn % 3],
                            Qt.RoundCap, Qt.RoundJoin)
    pens[None] = QPen(QColor(MUTED), 2, Qt.DashLine, Qt.RoundCap, Qt.RoundJoin)
    return pens


def _scale(p: QPainter, lo: float, hi: float, n: int, left: float, top: float, w: float, h: float):
    """The running P/L chart's scale and its dashed zero line. Returns pt(i, v), where the total `v` after trade `i`
    is drawn, and the top and bottom of the scale (spread out when every value is the same)."""
    if hi == lo:
        hi, lo = hi + 1, lo - 1

    def pt(i, v):
        return QPointF(left + w * i / n, top + h * (hi - v) / (hi - lo))

    zero_y = pt(0, 0).y()
    p.setPen(QPen(QColor(BORDER), 1, Qt.DashLine))
    p.drawLine(QPointF(left, zero_y), QPointF(left + w, zero_y))
    return pt, hi, lo


def _axis_labels(p: QPainter, pt, hi: float, lo: float, n: int, dates: tuple[str, str], left: float, w: float,
                 height: int):
    """The money at zero, the top and the bottom (one that would collide with a label already drawn is left out),
    then the first and last dates and the number of trades along the bottom."""
    p.setPen(QColor(MUTED))
    drawn: list[float] = []
    for v in (0.0, hi, lo):
        y = pt(0, v).y()
        if any(abs(y - d) < 18 for d in drawn):
            continue
        drawn.append(y)
        p.drawText(0, int(y) - 9, left - 12, 18, Qt.AlignRight | Qt.AlignVCenter, money(v))
    p.drawText(left, height - 18, w, 16, Qt.AlignLeft, dates[0])
    p.drawText(left, height - 18, w, 16, Qt.AlignRight, f"{dates[1]}  ·  {n} trades")


class EquityCurve(QWidget):
    """Cumulative P&L, trade by trade."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(220)
        self._values: list[float] = []
        self._dates: tuple[str, str] = ("", "")
        # split by a question: answer -> cumulative P&L of that answer's trades, on the same trade-by-trade timeline
        # as the total (flat where a trade belongs to another answer)
        self._question: Question | None = None
        self._series: dict[int | None, list[float]] = {}
        self._counts: dict[int | None, int] = {}

    def set_trades(self, trades, split: Question | None = None):
        ordered = sorted(trades, key=lambda t: (t.trade_date, t.trade_time, t.id))
        total, self._values = 0.0, [0.0]
        for t in ordered:
            total += t.pnl
            self._values.append(total)
        self._dates = (ordered[0].trade_date, ordered[-1].trade_date) if ordered else ("", "")
        self._question, self._series, self._counts = split, {}, {}
        for answer, _label in replies(split) if split else ():
            count = sum(t.checklist.get(split.key) == answer for t in ordered)
            if count:
                run, line = 0.0, [0.0]
                for t in ordered:
                    run += t.pnl if t.checklist.get(split.key) == answer else 0.0
                    line.append(run)
                self._series[answer], self._counts[answer] = line, count
        self.update()

    def paintEvent(self, _event):
        if self._series and len(self._values) >= 2:
            self._paint_split()
            return
        if _LAB_PAINT_EQUITY is not None:
            _LAB_PAINT_EQUITY(self, self._values, self._dates)
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        font = QFont(FONT)
        font.setPointSizeF(CAPTION)
        p.setFont(font)
        left, right, top, bottom = 84, 8, 10, 26
        w, h = self.width() - left - right, self.height() - top - bottom
        if len(self._values) < 2:
            p.setPen(QColor(MUTED))
            p.drawText(self.rect(), Qt.AlignCenter, "No trades match — log some trades or loosen the filters")
            p.end()
            return
        n = len(self._values) - 1
        pt, hi, lo = _scale(p, min(self._values), max(self._values), n, left, top, w, h)
        zero_y = pt(0, 0).y()

        line = QPainterPath(pt(0, self._values[0]))
        for i, v in enumerate(self._values[1:], 1):
            line.lineTo(pt(i, v))
        colour = QColor(WIN if self._values[-1] >= 0 else LOSS)
        fill = QPainterPath(line)
        fill.lineTo(QPointF(left + w, zero_y))
        fill.lineTo(QPointF(left, zero_y))
        fill.closeSubpath()
        shade = QColor(colour)
        shade.setAlpha(26)
        p.fillPath(fill, shade)
        p.setPen(QPen(colour, 2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawPath(line)

        _axis_labels(p, pt, hi, lo, n, self._dates, left, w, self.height())
        p.end()

    def _paint_split(self):
        """One line per answer to the question, each in its own colour and dashes, with a legend on top (answer,
        trades and P&L). Same axes and labels as the single curve."""
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        font = QFont(FONT)
        font.setPointSizeF(CAPTION)
        try:
            font.setFeature(QFont.Tag("tnum"), 1)  # figures line up
        except Exception:
            pass
        p.setFont(font)
        left, right, bottom = 84, 8, 26
        w = self.width() - left - right

        # legend: the question, then a short line and "Yes  ·  12 trades  ·  +$840.00" for each answer, on as many lines
        # as it takes
        fm, pens = p.fontMetrics(), answer_pens(self._question)
        title = fm.elidedText(self._question.text, Qt.ElideRight, w)
        p.setPen(QColor(MUTED))
        p.drawText(left, 2, w, 18, Qt.AlignLeft | Qt.AlignVCenter, title)
        x, y = left + fm.horizontalAdvance(title) + L, 2
        for answer, line in self._series.items():
            k = self._counts[answer]
            text = (f"{self._question.answer_text(answer)}  ·  {k} trade{'s' * (k != 1)}  ·  {money(line[-1])}")
            tw = min(fm.horizontalAdvance(text) + 2, w - 16 - XS)
            if x > left and x + 16 + XS + tw > left + w:
                x, y = left, y + 20
            p.setPen(pens[answer])
            p.drawLine(QPointF(x, y + 9), QPointF(x + 16, y + 9))
            x += 16 + XS + 2
            p.drawText(x, y, tw, 18, Qt.AlignLeft | Qt.AlignVCenter, fm.elidedText(text, Qt.ElideRight, tw))
            x += tw + L

        top = y + 28
        h = self.height() - top - bottom
        every = [v for line in self._series.values() for v in line]
        n = len(self._values) - 1
        pt, hi, lo = _scale(p, min(every), max(every), n, left, top, w, h)
        for answer, line in self._series.items():
            path = QPainterPath(pt(0, line[0]))
            for i, v in enumerate(line[1:], 1):
                path.lineTo(pt(i, v))
            p.setPen(pens[answer])
            p.drawPath(path)

        _axis_labels(p, pt, hi, lo, n, self._dates, left, w, self.height())
        p.end()


class SortItem(QTableWidgetItem):
    """Table cell that shows formatted text but sorts by a numeric key."""

    def __init__(self, text: str, key: float):
        super().__init__(text)
        self.key = key
        self.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)

    def __lt__(self, other):
        return self.key < getattr(other, "key", 0)


# Metric columns shared by every breakdown table: header -> (format, colour rule)
def _signed(v):
    return QColor(WIN if v >= 0 else LOSS)


METRICS = {
    "Trades": ("trades", lambda s: (str(s["trades"]), s["trades"], None)),
    "Win rate": ("win_rate", lambda s: ("—", -1, None) if s["win_rate"] is None else (
        f"{s['win_rate'] * 100:.0f}%", s["win_rate"], QColor(WIN if s["win_rate"] >= 0.5 else LOSS))),
    "Avg win": ("avg_win", lambda s: (money(s["avg_win"]) if s["avg_win"] else "—", s["avg_win"], None)),
    "Avg loss": ("avg_loss", lambda s: (money(-s["avg_loss"]) if s["avg_loss"] else "—", -s["avg_loss"], None)),
    "Avg RR": ("avg_rr", lambda s: (f"{s['avg_rr']:.2f}R" if s["avg_rr"] is not None else "—",
                                    s["avg_rr"] if s["avg_rr"] is not None else -1, None)),
    "Expectancy": ("expectancy", lambda s: (money(s["expectancy"]), s["expectancy"], _signed(s["expectancy"]))),
    "Net P&L": ("net", lambda s: (money(s["net"]), s["net"], _signed(s["net"]))),
    "Avg R": ("avg_r", lambda s: ("—", -1e9, None) if s["avg_r"] is None else (
        f"{s['avg_r']:+.2f}R", s["avg_r"], _signed(s["avg_r"]))),
    "Avg quality": ("avg_quality", lambda s: ("—", -1, None) if s["avg_quality"] is None else (
        f"{s['avg_quality']:.1f}", s["avg_quality"], None)),
    "Avg risk": ("avg_risk", lambda s: (
        "—" if s["avg_risk"] is None else money(s["avg_risk"], signed=False)
        + (f"  ·  {s['avg_risk_pct']:.2f}%" if s["avg_risk_pct"] is not None else ""),
        s["avg_risk"] if s["avg_risk"] is not None else -1, None)),
    "Return": ("return_pct", lambda s: (
        "—" if s["return_pct"] is None else f"{s['return_pct']:+.2f}%",
        s["return_pct"] if s["return_pct"] is not None else -1e9,
        None if s["return_pct"] is None else _signed(s["return_pct"]))),
}


class BreakdownTable(QTableWidget):
    """Sortable table: some text columns, then metric columns from METRICS. The last text column is "Answer", shown
    while the rows are split by a question (its answers in their own colours)."""

    def __init__(self, text_headers: list[str], metrics: list[str], parent=None):
        text_headers = [*text_headers, "Answer"]
        super().__init__(0, len(text_headers) + len(metrics), parent)
        self.text_cols = len(text_headers)
        self.answer_col = self.text_cols - 1
        self._colours: dict[str, QColor] = {}  # an answer's text -> its colour
        self.metrics = metrics
        self.setHorizontalHeaderLabels([*text_headers, *metrics])
        self.verticalHeader().setVisible(False)
        self.verticalHeader().setDefaultSectionSize(CONTROL_H)
        self.setFocusPolicy(Qt.NoFocus)
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.setAlternatingRowColors(True)
        self.setShowGrid(False)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        header = self.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.Stretch)
        header.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        header.setSortIndicator(-1, Qt.AscendingOrder)  # keep the natural row order until a header is clicked
        for c in range(self.text_cols, self.columnCount()):  # numeric headers align with the numbers
            self.horizontalHeaderItem(c).setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.split_by(None)

    def split_by(self, question: Question | None):
        """Shows or hides the "Answer" column. While shown, the text columns fit their text so nothing is cut off in
        narrow cards; hidden, every column shares the width as before."""
        self._colours = {question.answer_text(a): pen.color() for a, pen in answer_pens(question).items()} if question else {}
        self.setColumnHidden(self.answer_col, question is None)
        self.horizontalHeader().setSectionResizeMode(QHeaderView.Fixed if question else QHeaderView.Stretch)
        self._fit_columns()

    def _fit_columns(self):
        """With the answer column showing: every column gets the width its text needs, and the room left over is
        shared equally (if there isn't enough, the first column gives way and ends in "…")."""
        if self.isColumnHidden(self.answer_col):
            return
        header = self.horizontalHeader()
        cols = range(self.columnCount())
        fm = header.fontMetrics()
        need = [max(self.sizeHintForColumn(c), fm.horizontalAdvance(self.horizontalHeaderItem(c).text()) + 20) + 8
                for c in cols]
        spare = self.viewport().width() - sum(need)
        if spare >= 0:
            need = [w + spare // len(need) for w in need]
        else:
            need[0] = max(60, need[0] + spare)
        for c, w in zip(cols, need):
            header.resizeSection(c, w)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_columns()

    def set_rows(self, rows: list[tuple[list[str], object, dict]]):
        """rows: (text cells, payload for double-click, summary dict)."""
        self.setSortingEnabled(False)
        self.setRowCount(len(rows))
        for r, (texts, payload, summary) in enumerate(rows):
            for c, text in enumerate(texts):
                item = QTableWidgetItem(text)
                if c == 0:
                    item.setData(Qt.UserRole, payload)
                if c == self.answer_col and text in self._colours:
                    item.setForeground(self._colours[text])
                self.setItem(r, c, item)
            for c, metric in enumerate(self.metrics, self.text_cols):
                text, key, colour = METRICS[metric][1](summary)
                item = SortItem(text, key)
                if colour is not None:
                    item.setForeground(colour)
                self.setItem(r, c, item)
        self.setSortingEnabled(True)
        self._fit_columns()
        self.setFixedHeight(self.horizontalHeader().height()
                            + self.verticalHeader().defaultSectionSize() * max(len(rows), 1) + 6)

    def payload(self, row: int):
        item = self.item(row, 0)
        return item.data(Qt.UserRole) if item else None


def _labelled_row(label: str, widget: QWidget) -> QHBoxLayout:
    """Same label column as the tag groups, so every filter row lines up."""
    row = QHBoxLayout()
    row.setSpacing(M)
    lbl = QLabel(label, objectName="caption")
    lbl.setFixedWidth(GROUP_LABEL_WIDTH)
    lbl.setContentsMargins(0, 6, 0, 0)
    row.addWidget(lbl, 0, Qt.AlignTop)
    row.addWidget(widget, 1)
    return row


def _pct(v):
    return f"{v * 100:.1f}%"


def _pf(v):
    return "No losses" if v == float("inf") else f"{v:.2f}"


class ReviewReport(QWidget):
    """Weekly / monthly / all-time review of the trades the Stats filters let through.
    Every number comes from the same functions as the tiles and breakdowns below."""

    KINDS = (("week", "Weekly Review"), ("month", "Monthly Review"), ("all", "All Time"))
    periodChanged = Signal()
    # title, tile function, report_numbers key, how to show the all-time figure, compare as a per-period average
    SUMMARY = (
        ("Trades", stat_trades, "trades", lambda v: f"{v:.1f}", True),
        ("Win rate", stat_win_rate, "win_rate", _pct, False),
        ("Net P&L", stat_net, "net", money, True),
        ("Average R", stat_avg_r, "avg_r", lambda v: f"{v:+.2f}R", False),
        ("Profit factor", stat_profit_factor, "profit_factor", _pf, False),
        ("Expectancy", stat_expectancy, "expectancy", money, False),
    )

    def __init__(self, parent=None):
        super().__init__(parent)
        self._kind = "week"
        self._start = period_start("week", home_zone.today())
        self._trades: list = []
        self._tags: dict = {}
        self._split: Question | None = None  # split the tables by its answers

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(Card.STACK_GAP)

        head = QHBoxLayout()
        head.setSpacing(S)
        titles = QVBoxLayout()
        titles.setSpacing(2)
        titles.addWidget(QLabel("Review report", objectName="h2"))
        self.scope = QLabel(objectName="caption")  # "3 trades in 19 – 25 Oct 2026 · uses …"
        titles.addWidget(self.scope)
        head.addLayout(titles)
        head.addSpacing(L)
        self.kind_group = QButtonGroup(self)
        self.kind_group.setExclusive(True)
        for i, (kind, label) in enumerate(self.KINDS):
            b = QPushButton(label, objectName="choice", checkable=True)
            b.setChecked(kind == self._kind)
            self.kind_group.addButton(b, i)
            head.addWidget(b)
        self.kind_group.idClicked.connect(self._kind_clicked)
        head.addStretch()
        self.today_btn = QPushButton("Today")
        self.today_btn.clicked.connect(self._go_today)
        self.prev_btn = QPushButton("‹", objectName="nav")
        self.next_btn = QPushButton("›", objectName="nav")
        for b, step in ((self.prev_btn, -1), (self.next_btn, 1)):
            b.setFixedWidth(40)
            b.clicked.connect(lambda _=False, s=step: self._step(s))
        self.period = QLabel(objectName="rowTitle", alignment=Qt.AlignCenter)
        self.period.setMinimumWidth(170)
        head.addWidget(self.today_btn)
        head.addSpacing(XS)
        head.addWidget(self.prev_btn)
        head.addWidget(self.period)
        head.addWidget(self.next_btn)
        root.addLayout(head)

        self.note = QLabel(objectName="reportNote")
        self.note.setWordWrap(True)
        root.addWidget(self.note)

        # 1. summary against the all-time average
        self.tiles = []
        grid = QGridLayout()
        grid.setHorizontalSpacing(Card.GRID_HGAP)
        grid.setVerticalSpacing(Card.STACK_GAP)
        for i, spec in enumerate(self.SUMMARY):
            tile = StatTile(spec[0])
            self.tiles.append((tile, spec))
            grid.addWidget(tile, i // 3, i % 3)
        for c in range(3):
            grid.setColumnStretch(c, 1)
        root.addLayout(grid)

        # 2. what's costing you the most · 3. most frequent mistake
        row = self._row(root)
        c, lay = card("What's costing you the most")
        lay.addWidget(QLabel("Mistake tags ranked by the net P&L of the trades they're on", objectName="caption"))
        self.cost_empty = QLabel(objectName="muted")
        self.cost_table = BreakdownTable(["Mistake"], ["Trades", "Net P&L"])
        lay.addWidget(self.cost_empty)
        lay.addWidget(self.cost_table)
        row.addWidget(c, 2, Qt.AlignTop)
        c, lay = card("Most frequent mistake")
        self.frequent = QLabel(objectName="statValue", textFormat=Qt.PlainText)   # a tag's name: shown as written
        self.frequent.setWordWrap(True)
        self.frequent_sub = QLabel(objectName="caption")
        self.frequent_sub.setWordWrap(True)
        lay.addWidget(self.frequent)
        lay.addWidget(self.frequent_sub)
        row.addWidget(c, 1, Qt.AlignTop)

        # 4. what's working · 5. ratings check
        row = self._row(root)
        c, lay = card("What's working")
        lay.addWidget(QLabel("Best by net P&L", objectName="caption"))
        best = QGridLayout()
        best.setHorizontalSpacing(M)
        best.setVerticalSpacing(S)
        self.best = {}
        for r, name in enumerate(("Strategy", "Symbol", "Session")):
            labels = (QLabel(name, objectName="caption"), QLabel(objectName="rowTitle", textFormat=Qt.PlainText),
                      QLabel(objectName="caption"), QLabel(alignment=Qt.AlignRight | Qt.AlignVCenter))
            for col, lbl in enumerate(labels):
                best.addWidget(lbl, r, col)
            self.best[name] = labels
        best.setColumnStretch(1, 1)
        lay.addLayout(best)
        row.addWidget(c, 1, Qt.AlignTop)
        c, lay = card("Ratings check")
        lay.addWidget(QLabel("Low versus high setup quality", objectName="caption"))
        self.rating_table = BreakdownTable(["Setup quality"], ["Trades", "Win rate", "Avg R", "Net P&L"])
        lay.addWidget(self.rating_table)
        row.addWidget(c, 1, Qt.AlignTop)

        # 6. rules followed vs broken · 7. focus for next period
        row = self._row(root)
        c, lay = card("Rules followed vs rules broken")
        lay.addWidget(QLabel("Trades with no mistake tags against trades with at least one", objectName="caption"))
        self.rules_table = BreakdownTable(["Group"], ["Trades", "Win rate", "Avg R", "Net P&L"])
        lay.addWidget(self.rules_table)
        row.addWidget(c, 1, Qt.AlignTop)
        c, lay = card("Focus for next period")
        self.focus = QLabel(objectName="focus", textFormat=Qt.PlainText)   # names a mistake tag: shown as written
        self.focus.setWordWrap(True)
        lay.addWidget(self.focus)
        row.addWidget(c, 1, Qt.AlignTop)
        self._update_nav()

    @staticmethod
    def _row(root) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(Card.GRID_HGAP)
        root.addLayout(row)
        return row

    # ---- period selector -------------------------------------------------------

    def _kind_clicked(self, i: int):
        # Each mode opens on the current week / month. (Snapping the old start instead let it drift
        # back: a month starts on the 1st, whose week can begin in the previous month, and so on.)
        self._kind = self.KINDS[i][0]
        self._start = period_start(self._kind, home_zone.today())
        self._changed()

    def _step(self, step: int):
        self._start = shift_period(self._kind, self._start, step)
        self._changed()

    def _go_today(self):
        self._start = period_start(self._kind, home_zone.today())
        self._changed()

    def _changed(self):
        self._render()
        self.periodChanged.emit()  # the Stats page below follows the same week / month

    def current_period(self) -> tuple[str, date]:
        return self._kind, self._start

    def _update_nav(self):
        dated = self._kind != "all"
        for w in (self.today_btn, self.prev_btn, self.next_btn):
            w.setVisible(dated)
        current = period_start(self._kind, home_zone.today()) if dated else None
        self.next_btn.setEnabled(dated and shift_period(self._kind, self._start, 1) <= home_zone.today())
        self.today_btn.setEnabled(dated and self._start != current)
        self.period.setText(period_label(self._kind, self._start))

    # ---- content -----------------------------------------------------------------

    def set_trades(self, trades, tags, split: Question | None = None):
        self._trades, self._tags, self._split = trades, tags, split
        self._render()

    def _compare(self, value, avg, fmt, per_period, higher_better) -> str:
        unit = f" / {self._kind}" if per_period else ""
        if avg is None:
            return "All-time avg —"
        shown = fmt(avg) + unit
        if value is None:
            return f"All-time avg {shown}"
        if value == avg or abs(value - avg) < 1e-9:
            return f"Level with all-time avg {shown}"
        up = value > avg
        colour = MUTED if not higher_better else WIN if up else LOSS
        return (f'<span style="color:{colour}; font-weight:600">{"▲ Above" if up else "▼ Below"}</span>'
                f" all-time avg {shown}")

    def _render(self):
        self._update_nav()
        tags, everything = self._tags, self._trades
        ts = in_period(everything, self._kind, self._start)
        noun = PERIOD_NOUN[self._kind]
        where = "in total" if self._kind == "all" else f"in {self.period.text()}"
        self.scope.setText(f"{len(ts)} trade{'s' * (len(ts) != 1)} {where}  ·  "
                           + ("uses the account and every filter below" if self._kind != "all" else
                              "uses the account and every filter below, except the year"))

        if len(ts) < MIN_REPORT_TRADES:
            self.note.setText(f"No trades {noun} — nothing to review yet." if not ts else
                              f"Only {len(ts)} trade{'s' * (len(ts) != 1)} {noun} — results aren't meaningful "
                              f"yet (at least {MIN_REPORT_TRADES} needed).")
        self.note.setVisible(len(ts) < MIN_REPORT_TRADES)

        # 1. summary
        now, overall = report_numbers(ts), report_numbers(everything)
        periods = periods_spanned(everything, self._kind, home_zone.today()) if self._kind != "all" else 0
        for tile, (_title, fn, key, fmt, per_period) in self.tiles:
            tile.set_result(fn(ts, tags))
            if self._kind == "all":
                continue
            avg = (overall[key] / periods if periods else None) if per_period else overall[key]
            tile.sub.setText(self._compare(now[key], avg, fmt, per_period, key != "trades"))

        # 2. what's costing you the most
        costs = mistake_costs(ts, tags)
        self.cost_empty.setText(f"No mistakes logged {noun}.")
        self.cost_empty.setVisible(not costs)
        self.cost_table.setVisible(bool(costs))
        self.cost_table.split_by(self._split)
        if self._split:  # each mistake (costliest first), then its trades by answer
            parts = {}
            for answer, label in replies(self._split):
                for tag, n, net in mistake_costs([t for t in ts if t.checklist.get(self._split.key) == answer], tags):
                    parts.setdefault(tag.id, []).append(([tag.name, label], tag.id, {"trades": n, "net": net}))
            self.cost_table.set_rows([row for tag, _n, _net in costs for row in parts.get(tag.id, [])])
        else:
            self.cost_table.set_rows([([tag.name], tag.id, {"trades": n, "net": net}) for tag, n, net in costs])

        # 3. most frequent mistake
        top = stat_top_mistake(ts, tags)
        self.frequent.setText(top.value)
        self.frequent.setProperty("tone", top.tone)
        repolish(self.frequent)
        self.frequent_sub.setText(as_written(top.sub))

        # 4. what's working
        for name, rows in (("Strategy", strategy_breakdown(ts)), ("Symbol", symbol_breakdown(ts)),
                           ("Session", session_breakdown(ts))):
            _cap, value, count, pnl = self.best[name]
            found = best_by_net(rows)
            if found is None:
                value.setText("—")
                count.setText("")
                pnl.setText("—")
                pnl.setObjectName("muted")
            else:
                label, s = found
                value.setText(label)
                count.setText(f"{s['trades']} trade{'s' * (s['trades'] != 1)}")
                pnl.setText(money(s["net"]))
                pnl.setObjectName("pnlPos" if s["net"] >= 0 else "pnlNeg")
            repolish(pnl)

        # 5. ratings check · 6. rules followed vs broken
        clean, broken = rules_split(ts, tags)
        for table, groups in ((self.rating_table, rating_groups(ts)),
                              (self.rules_table, [("Rules followed", clean), ("Rules broken", broken)])):
            table.split_by(self._split)
            if not self._split:
                self._fill(table, [([label], summarize(group)) for label, group in groups])
                continue
            rows = []
            for label, group in groups:  # each group's trades by answer; an empty group keeps one row
                split = [([label, text], summarize(sub)) for answer, text in replies(self._split)
                         if (sub := [t for t in group if t.checklist.get(self._split.key) == answer])]
                rows += split or [([label, "—"], summarize([]))]
            self._fill(table, rows)

        # 7. focus for next period
        self.focus.setText(focus_sentence(ts, tags, self._kind))

    @staticmethod
    def _fill(table: BreakdownTable, rows):
        """Rows with no trades show a dash in every column but Trades. rows: (text cells, summary)."""
        table.set_rows([(texts, None, s) for texts, s in rows])
        empty = {texts[0] for texts, s in rows if not s["trades"]}
        for r in range(table.rowCount()):  # by label, since a sorted table may have reordered the rows
            if table.item(r, 0).text() in empty:
                for c in range(table.text_cols + 1, table.columnCount()):
                    item = table.item(r, c)
                    item.setText("—")
                    item.setData(Qt.ForegroundRole, None)


class StatsView(QWidget):
    def __init__(self, db: Database, parent=None):
        super().__init__(parent)
        self.db = db
        self._selected: set[int] = set()
        self._strategies: set[str] = set()
        self._symbols: set[str] = set()
        self._sessions: set[str] = set()
        self._buttons: dict[int, TagButton] = {}
        self._pills: dict[str, dict[str, QPushButton]] = {}

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        page = QWidget(objectName="page")
        scroll.setWidget(page)
        outer.addWidget(scroll)
        root = QVBoxLayout(page)
        root.setContentsMargins(XL, L + XS, XL, XL)
        root.setSpacing(Card.STACK_GAP)

        head = QHBoxLayout()
        head.setSpacing(S)
        titles = QVBoxLayout()
        titles.setSpacing(2)
        titles.addWidget(QLabel("Stats", objectName="h1"))
        self.summary = QLabel(objectName="muted")  # shown under "All-time stats", further down
        self.summary.setWordWrap(True)
        head.addLayout(titles, 1)
        # Account switch: every number on this page is for the chosen account (or all combined)
        self._account: int | None = None
        self.account_group = QButtonGroup(self)
        self.account_group.setExclusive(True)
        self.account_group.idClicked.connect(self._account_clicked)
        self.account_bar = QHBoxLayout()
        self.account_bar.setSpacing(S)
        head.addLayout(self.account_bar)
        head.addSpacing(M)
        self.year = QComboBox()
        self.year.currentIndexChanged.connect(self._recompute)
        head.addWidget(self.year, 0, Qt.AlignTop)
        root.addLayout(head)
        root.addSpacing(L + XS - Card.STACK_GAP)

        # ---- review report ----
        self.report = ReviewReport()
        self.report.periodChanged.connect(self._recompute)
        root.addWidget(self.report)
        root.addSpacing(L + XS)
        # everything from here down covers the year picked at the top (or all time), not the report's period
        self.overall_title = QLabel(objectName="h2")
        overall = QVBoxLayout()
        overall.setSpacing(2)
        overall.addWidget(self.overall_title)
        overall.addWidget(self.summary)
        root.addLayout(overall)

        # ---- filters ----
        filt, fl = card(None, spacing=S)
        frow = QHBoxLayout()
        frow.setSpacing(S)
        frow.addWidget(QLabel(caps("Filters"), objectName="section"))
        frow.addStretch()
        self.match = QComboBox()
        self.match.addItem("Tags: trades with ALL selected", True)
        self.match.addItem("Tags: trades with ANY selected", False)
        self.match.currentIndexChanged.connect(self._recompute)
        frow.addWidget(self.match)
        clear_btn = QPushButton("Clear all")
        clear_btn.clicked.connect(self._clear_filter)
        frow.addWidget(clear_btn)
        fl.addLayout(frow)
        fl.addSpacing(XS)

        fl.addWidget(QLabel(caps("Trade"), objectName="section"))
        self._pill_boxes: dict[str, FlowLayout] = {}
        for key, label in (("strategy", "Strategy"), ("symbol", "Symbol"), ("session", "Session")):
            holder = QWidget()
            self._pill_boxes[key] = FlowLayout(holder, S, S)
            fl.addLayout(_labelled_row(label, holder))

        time_w = QWidget()
        time_lay = QHBoxLayout(time_w)
        time_lay.setContentsMargins(0, 0, 0, 0)
        time_lay.setSpacing(S)
        self.time_from, self.time_to = QComboBox(), QComboBox()
        self.time_from.addItem("Any time", None)
        self.time_to.addItem("Any time", None)
        for h in range(24):
            self.time_from.addItem(f"From {fmt_hour(h)}", h * 60)
            self.time_to.addItem(f"Until {fmt_hour(h + 1)}", (h + 1) * 60)
        for combo in (self.time_from, self.time_to):
            combo.setMinimumWidth(140)
            combo.currentIndexChanged.connect(self._recompute)
            time_lay.addWidget(combo)
        time_lay.addStretch()
        fl.addLayout(_labelled_row("Time of day", time_w))

        self.min_rr = QComboBox()
        self.min_rr.addItem("Any RR", None)
        for v in RR_THRESHOLDS:
            self.min_rr.addItem(f"RR at least {v:g}R", v)
        self.min_rr.setMinimumWidth(140)
        self.min_rr.currentIndexChanged.connect(self._recompute)
        rr_w = QWidget()
        rr_lay = QHBoxLayout(rr_w)
        rr_lay.setContentsMargins(0, 0, 0, 0)
        rr_lay.addWidget(self.min_rr)
        rr_lay.addStretch()
        fl.addLayout(_labelled_row("Risk : reward", rr_w))

        self.flagged = toggle_pill("Needs review only")
        self.flagged.setToolTip("Only trades flagged for review")
        self.flagged.toggled.connect(self._recompute)
        flag_w = QWidget()
        flag_lay = QHBoxLayout(flag_w)
        flag_lay.setContentsMargins(0, 0, 0, 0)
        flag_lay.addWidget(self.flagged)
        flag_lay.addStretch()
        fl.addLayout(_labelled_row("Flagged", flag_w))

        # One of your questions: keep only the answers picked (none picked = every trade), and optionally split the
        # equity curve and every breakdown table by them
        self._questions: dict[str, Question] = {}
        self._answers: set[int | None] = set()
        self._answer_pills: dict[int | None, QPushButton] = {}
        question_w = QWidget()
        question_lay = QVBoxLayout(question_w)
        question_lay.setContentsMargins(0, 0, 0, 0)
        question_lay.setSpacing(S)
        pick = QHBoxLayout()
        pick.setSpacing(S)
        self.question = QComboBox()
        self.question.setSizeAdjustPolicy(QComboBox.AdjustToContents)
        self.question.currentIndexChanged.connect(self._question_picked)
        pick.addWidget(self.question)
        self.split = toggle_pill("Split charts and tables by it")
        self.split.setToolTip("Show each answer separately in the equity curve and in every breakdown table")
        self.split.toggled.connect(self._recompute)
        pick.addWidget(self.split)
        pick.addStretch()
        question_lay.addLayout(pick)
        answers_w = QWidget()
        self.answer_flow = FlowLayout(answers_w, S, S)
        question_lay.addWidget(answers_w)
        self.question_row = QWidget()
        self.question_row.setLayout(_labelled_row("Your questions", question_w))
        self.question_row.layout().setContentsMargins(0, 0, 0, 0)
        fl.addWidget(self.question_row)

        fl.addSpacing(M)
        self.filter_box = QVBoxLayout()
        self.filter_box.setSpacing(S)
        fl.addLayout(self.filter_box)
        root.addWidget(filt)

        # ---- tiles ----
        self.tiles = []
        tiles = QGridLayout()
        tiles.setHorizontalSpacing(Card.GRID_HGAP)
        tiles.setVerticalSpacing(Card.STACK_GAP)
        for i, (title, fn) in enumerate(STATS):
            tile = StatTile(title)
            self.tiles.append((tile, fn))
            tiles.addWidget(tile, i // TILE_COLUMNS, i % TILE_COLUMNS)
        for c in range(TILE_COLUMNS):
            tiles.setColumnStretch(c, 1)
        root.addLayout(tiles)

        # ---- Sharpe ratios side by side (the gap is what rule breaks cost), then partials ----
        extra = QHBoxLayout()
        extra.setSpacing(Card.GRID_HGAP)
        self.extra_tiles = []
        for title, fn, tip in (("Sharpe ratio", stat_sharpe, SHARPE_METHOD),
                               ("Sharpe · rules followed", stat_sharpe_rules, SHARPE_METHOD),
                               ("Partials", stat_partials, PARTIALS_METHOD)):
            tile = StatTile(title)
            tile.setToolTip(tip)
            self.extra_tiles.append((tile, fn))
            extra.addWidget(tile, 1)
        root.addLayout(extra)

        # ---- equity curve ----
        curve_card, cl = card("Equity curve")
        self.curve = EquityCurve()
        cl.addWidget(self.curve)
        root.addWidget(curve_card)

        # ---- breakdowns ----
        full = ["Trades", "Win rate", "Avg win", "Avg loss", "Avg RR", "Expectancy", "Net P&L"]
        short = ["Trades", "Win rate", "Expectancy", "Net P&L"]
        self.account_table = self._table_card(
            root, "By account", ["Account"], ["Trades", "Win rate", "Avg risk", "Expectancy", "Return", "Net P&L"],
            self._account_row_clicked)
        self.strategy_table = self._table_card(root, "By strategy", ["Strategy"], full, self._strategy_clicked)
        self.symbol_table = self._table_card(root, "By symbol", ["Symbol"], full, self._symbol_clicked)
        pair = QHBoxLayout()
        pair.setSpacing(Card.GRID_HGAP)
        self.session_table = self._table_card(pair, "By session", ["Session"], short, self._session_clicked)
        self.hour_table = self._table_card(pair, "By time of day", ["Time"], short, self._hour_clicked)
        root.addLayout(pair)
        pair = QHBoxLayout()
        pair.setSpacing(Card.GRID_HGAP)
        r_cols = ["Trades", "Win rate", "Avg R", "Net P&L"]
        self.risk_size_table = self._table_card(pair, "Reduced vs full risk", ["Risk"], r_cols, None,
                                                hint="Reduced risk = a valid setup taken at smaller size.")
        # every answer to the question, for all strategies and then each; double-click to filter by that row
        self.answer_table = self._table_card(pair, "By answer and strategy", ["Strategy"], r_cols, self._answer_row_clicked)
        self.answer_card = self.answer_table.parentWidget()
        root.addLayout(pair)
        self.tag_table = self._table_card(root, "By tag", ["Tag", "Category"],
                                          ["Trades", "Win rate", "Expectancy", "Net P&L", "Avg quality"],
                                          self._tag_clicked)
        root.addStretch()

    def _table_card(self, parent_layout, title, text_headers, metrics, on_double_click,
                    hint=DOUBLE_CLICK_HINT) -> BreakdownTable:
        c, lay = card(title)
        lay.addWidget(QLabel(hint, objectName="caption"))
        table = BreakdownTable(text_headers, metrics)
        if on_double_click is not None:
            table.cellDoubleClicked.connect(lambda row, _col, t=table: on_double_click(t.payload(row)))
        lay.addWidget(table)
        if isinstance(parent_layout, QHBoxLayout):  # side-by-side cards share the row, top-aligned
            parent_layout.addWidget(c, 1, Qt.AlignTop)
        else:
            parent_layout.addWidget(c)
        return table

    # ---- filter controls ---------------------------------------------------------

    def _fill_pills(self, key: str, options: list[str], selected: set[str]):
        flow = self._pill_boxes[key]
        clear_layout(flow)   # (hides the old ones at once: they never show under the new ones)
        self._pills[key] = {}
        for name in options:
            b = toggle_pill(name)
            b.setChecked(name in selected)
            b.toggled.connect(lambda on, n=name, s=selected: self._toggle_set(s, n, on))
            flow.addWidget(b)
            self._pills[key][name] = b
        selected &= set(options)

    def _fill_accounts(self):
        while self.account_bar.count():
            b = self.account_bar.takeAt(0).widget()
            self.account_group.removeButton(b)
            b.hide()
            b.deleteLater()
        accounts = self.db.accounts(active_only=False)
        used = set(self.db.account_usage())
        shown = [a for a in accounts if a.active or a.id in used]
        if self._account not in {a.id for a in shown}:
            self._account = None
        # button id 0 = all accounts (real account ids start at 1; -1 is reserved by Qt)
        for button_id, label, tip in [(0, "All accounts", "Every account combined")] + [
                (a.id, a.name, f"Account size {money(a.size, signed=False)}" if a.size else "") for a in shown]:
            b = QPushButton(label.replace("&", "&&"), objectName="choice", checkable=True)
            b.setToolTip(tip)
            b.setChecked(button_id == (self._account or 0))
            self.account_group.addButton(b, button_id)
            self.account_bar.addWidget(b)

    def _account_clicked(self, button_id: int):
        self._account = button_id or None
        self._recompute()

    def _account_row_clicked(self, account_id):
        button = self.account_group.button(account_id)
        if button is not None:
            button.click()

    def refresh(self):
        self._fill_accounts()
        sel = self.year.currentData()
        self.year.blockSignals(True)
        self.year.clear()
        self.year.addItem("All time", None)
        for y in sorted(self.db.years(), reverse=True):
            self.year.addItem(str(y), y)
        self.year.setCurrentIndex(max(self.year.findData(sel), 0))
        self.year.blockSignals(False)

        trades = self.db.trades()
        mine = [s.name for s in self.db.strategies(active_only=False) if s.active or any(t.strategy == s.name for t in trades)]
        strategies = [*mine, OTHER_STRATEGY] + ([NO_STRATEGY] if any(not t.strategy for t in trades) else [])
        symbols = self.db.symbols() + [s for s in self.db.traded_symbols() if s not in self.db.symbols()]
        self._fill_pills("strategy", strategies, self._strategies)
        self._fill_pills("symbol", symbols, self._symbols)
        outside = [OUTSIDE_SESSIONS] if any(OUTSIDE_SESSIONS in t.sessions for t in trades) else []
        self._fill_pills("session", [*SESSIONS, *outside], self._sessions)
        for name, opens in session_opens_today():
            if name in self._pills["session"]:
                self._pills["session"][name].setToolTip(f"Opens {opens} your time (today)")

        self._fill_questions()

        clear_layout(self.filter_box)
        self._buttons = {}

        def make(tag):
            b = TagButton(tag)
            b.setChecked(tag.id in self._selected)
            b.toggled.connect(lambda on, tid=tag.id: self._toggle_set(self._selected, tid, on))
            self._buttons[tag.id] = b
            return b

        add_tag_groups(self.filter_box, self.db.categories(active_only=True), make)
        self._recompute()

    def _fill_questions(self):
        answered = self.db.answer_counts()
        names = {s.id: s.name for s in self.db.strategies(active_only=False)}
        self._questions = {q.key: q for q in self.db.questions() if q.active or q.key in answered}
        chosen = self.question.currentData()
        self.question.blockSignals(True)
        self.question.clear()
        for key, q in self._questions.items():
            self.question.addItem(f"{names[q.strategy_id]}: {q.text}" if q.strategy_id else q.text, key)
        self.question.setCurrentIndex(max(self.question.findData(chosen), 0))
        self.question.blockSignals(False)
        self.question_row.setVisible(bool(self._questions))
        self.answer_card.setVisible(bool(self._questions))
        self._fill_answers(keep=self.question.currentData() == chosen)

    def _fill_answers(self, keep: bool = False):
        """The chosen question's answers, to filter by. `keep`: it is the same question, so what was picked stays."""
        clear_layout(self.answer_flow)
        self._answer_pills = {}
        question = self._questions.get(self.question.currentData())
        shown = replies(question) if question else []
        self._answers &= {answer for answer, _label in shown} if keep else set()
        for answer, label in shown:
            b = toggle_pill(label)
            b.setToolTip("Only trades where the question was left blank" if answer is None
                         else as_written(f"Only trades answered “{label}”"))
            b.setChecked(answer in self._answers)
            b.toggled.connect(lambda on, a=answer: self._toggle_set(self._answers, a, on))
            self._answer_pills[answer] = b
            self.answer_flow.addWidget(b)

    def _question_picked(self, _index):
        self._fill_answers()
        self._recompute()

    def _toggle_set(self, target: set, value, on: bool):
        (target.add if on else target.discard)(value)
        self._recompute()

    def _clear_filter(self):
        for s in (self._selected, self._strategies, self._symbols, self._sessions, self._answers):
            s.clear()
        buttons = list(self._buttons.values()) + [b for group in self._pills.values() for b in group.values()]
        buttons += [self.flagged, self.split, *self._answer_pills.values()]
        for b in buttons:
            b.blockSignals(True)
            b.setChecked(False)
            b.blockSignals(False)
        for combo in (self.time_from, self.time_to, self.min_rr):
            combo.blockSignals(True)
            combo.setCurrentIndex(0)
            combo.blockSignals(False)
        self._recompute()

    def _check_pill(self, key: str, name):
        b = self._pills.get(key, {}).get(name)
        if b is not None:
            b.setChecked(True)

    def _strategy_clicked(self, key):
        self._check_pill("strategy", key)

    def _symbol_clicked(self, key):
        self._check_pill("symbol", key)

    def _session_clicked(self, key):
        self._check_pill("session", key)

    def _hour_clicked(self, hour):
        if hour is None:
            return
        self.time_from.setCurrentIndex(self.time_from.findData(hour * 60))
        self.time_to.setCurrentIndex(self.time_to.findData((hour + 1) * 60))

    def _tag_clicked(self, tag_id):
        if tag_id in self._buttons:
            self._buttons[tag_id].setChecked(True)

    def _answer_row_clicked(self, payload):
        """A row of the answers table: filter by its strategy (unless it's the all-strategies row) and its answer."""
        if payload is None:
            return
        strategy, answer = payload
        if strategy is not None:
            self._check_pill("strategy", strategy)
        if answer in self._answer_pills:
            self._answer_pills[answer].setChecked(True)

    def _time_range(self):
        start, end = self.time_from.currentData(), self.time_to.currentData()
        if start is None and end is None:
            return None
        start, end = start or 0, end if end is not None else 24 * 60
        if start == end:  # e.g. "From 9 am" + "Until 9 am": treat as that one hour
            end = start + 60
        return (start, end)

    # ---- compute -------------------------------------------------------------------

    def _recompute(self, *_):
        if not hasattr(self, "tag_table"):
            return
        tags = self.db.tags_by_id()
        everything = self.db.trades()
        year = self.year.currentData()
        time_range = self._time_range()
        min_rr = self.min_rr.currentData()
        accounts = {self._account} if self._account is not None else ()
        flagged = self.flagged.isChecked()
        question = self._questions.get(self.question.currentData())
        filters = dict(strategies=self._strategies, sessions=self._sessions, time_range=time_range,
                       symbols=self._symbols, min_rr=min_rr, accounts=accounts, needs_review=flagged,
                       question=question, answers=self._answers)
        split = question if self.split.isChecked() else None
        # the report picks its own week / month, so it uses every filter except the year
        any_date = filter_trades(everything, self._selected, self.match.currentData(), **filters)
        self.report.set_trades(any_date, tags, split)
        # Weekly / Monthly: the whole page shows only that week / month. All Time: the year picker applies.
        kind, start = self.report.current_period()
        self.year.setEnabled(kind == "all")
        self.year.setToolTip("" if kind == "all" else "Pick All Time in the review report to choose a year")
        if kind == "all":
            trades = filter_trades(everything, self._selected, self.match.currentData(), year, **filters)
            base = len(filter_trades(everything, year=year, accounts=accounts))
            self.overall_title.setText(f"{year} stats" if year else "All-time stats")
        else:
            trades = in_period(any_date, kind, start)
            base = len(in_period(filter_trades(everything, accounts=accounts), kind, start))
            self.overall_title.setText(f"Stats for {period_label(kind, start)}")

        scope = []
        if self._account is not None:
            a = self.db.accounts_by_id().get(self._account)
            if a:
                scope.append(account_label(a.name, a.size))
        for values in (self._strategies, self._symbols, self._sessions):
            if values:
                scope.append(" or ".join(sorted(values)))
        if time_range:
            scope.append(f"{fmt_hour(time_range[0] // 60)} – {fmt_hour(time_range[1] // 60)}")
        if min_rr is not None:
            scope.append(f"RR ≥ {min_rr:g}R")
        if flagged:
            scope.append("Needs review")
        if self._answers:
            scope.append(f"{question.text} " + " or ".join(text for a, text in replies(question) if a in self._answers))
        names = [tags[t].name for t in tags if t in self._selected]
        if names:
            scope.append((" + " if self.match.currentData() else " or ").join(names))
        self.summary.setText(f"Showing {len(trades)} of {base} trades" + "".join(f"  ·  {s}" for s in scope))

        for tile, fn in self.tiles + self.extra_tiles:
            tile.set_result(fn(trades, tags))
        self.curve.set_trades(trades, split)

        def fill(table, breakdown, texts=lambda label: [label]):
            """A breakdown table, with each row split by the question when Split is on."""
            table.split_by(split)
            if split:
                table.set_rows([(texts(label) + [split.answer_text(answer)], key, s)
                                for label, key, answer, s in split_by_answer(breakdown, trades, split)])
            else:
                table.set_rows([(texts(label), key, s) for label, key, s in breakdown(trades)])

        fill(self.risk_size_table, risk_size_breakdown)
        fill(self.account_table, account_breakdown)
        fill(self.strategy_table, strategy_breakdown)
        fill(self.symbol_table, symbol_breakdown)
        fill(self.session_table, session_breakdown)
        fill(self.hour_table, hour_breakdown)
        fill(self.tag_table, lambda ts: tag_breakdown(ts, tags),
             lambda tag: [tag.name + ("" if tag.active else "  (archived)"), tag.category])
        if question:
            self.answer_table.split_by(question)
            self.answer_table.set_rows(
                [(["All strategies", label], (None, answer), s)
                 for label, answer, s in answer_breakdown(trades, question)]
                + [([label, question.answer_text(answer)], (key, answer), s)
                   for label, key, answer, s in split_by_answer(strategy_breakdown, trades, question)])
