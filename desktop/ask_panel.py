"""The Assistant panel on the right of the Review tab: type a question about your trades, or click one.

The answers come from ask.py, which reads this journal and nothing else: no AI, no key, no internet. A trade in an
answer is a link that opens it; a row of a split or comparison lists its trades.
"""
from __future__ import annotations

import html

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton, QScrollArea, QSizePolicy, QVBoxLayout, QWidget,
)

import ask
import home_zone
import style
from config import money
from db import Database
from style import TEXT, L, M, S, XS, caps
from widgets import tabular_figures

INTRO = "Answers come from your own trades on this PC. No AI, and nothing is sent anywhere."
HIDE_TIP = "Hide the Assistant (the Assistant button brings it back)"
CLASSIC_TINT_EDGE = "#2c3d5e"   # the classic look's edge round its blue tint (its strategy chips use it too)


def panel_qss(t: dict, look: str) -> str:
    """The panel's stylesheet in `look`, from that look's own tokens `t` (what style.py took from style_<look>.py).
    Every colour comes from the look, so a chip under the mouse reads in the light Ledger look as in the dark ones.
    Only the classic look keeps its own navy edge round the question."""
    phone = look == "phone"
    edge = t["BORDER"] if phone else CLASSIC_TINT_EDGE if look == "classic" else t["BORDER_STRONG"]
    return f"""
QFrame#askPanel {{ background: {t["SURFACE"]}; border: none; border-left: 1px solid {t["BORDER"]}; }}
QFrame#askPanel QScrollArea, QWidget#askHistory {{ background: transparent; border: none; }}
QFrame#askQuestion {{
    background: {t["SURFACE_2"] if phone else t["ACCENT_TINT"]}; border: 1px solid {edge};
    border-radius: {t["RADIUS_CARD"]}px;
}}
QPushButton#askChip {{
    background: transparent; border: 1px solid {t["BORDER"] if phone else t["BORDER_STRONG"]};
    border-radius: {t["RADIUS_CARD"]}px; color: {t["TEXT_2"]}; padding: 5px 10px; text-align: left; min-height: 0px;
}}
QPushButton#askChip:hover {{ background: {t["SURFACE_2"]}; color: {t["TEXT"]}; }}
QLabel#askNum {{ color: {t["TEXT"]}; }}
QLabel#askNum[tone="pos"] {{ color: {t["WIN"]}; }}
QLabel#askNum[tone="neg"] {{ color: {t["LOSS"]}; }}
QLabel#askNote {{ color: {t["MUTED"]}; }}
"""


PANEL_QSS = panel_qss(vars(style), style.LOOK)


def _plain(text: str, **kwargs) -> QLabel:
    """A label that shows `text` exactly as written: a name or question with '<' in it is never read as markup."""
    return QLabel(text, textFormat=Qt.PlainText, **kwargs)


BREAK = "\u200b"   # a zero-width space: a place a line may break, that shows nothing
LONGEST_WORD = 12   # letters a word in a link may have before it may break anywhere


def _breakable(text: str) -> str:
    """`text` with an invisible break between the letters of any word longer than LONGEST_WORD, so a name typed with
    no spaces ('OpeningRangeBreakoutRetest') wraps like any other rather than push the answer wider than the panel."""
    return " ".join(BREAK.join(w) if len(w) > LONGEST_WORD else w for w in text.split(" "))


def _link(href: str, text: str, **kwargs) -> QLabel:
    """A link in an answer. Its words wrap rather than push the answer wider than the panel (a long one anywhere), and
    the text (a symbol, or a strategy, tag or account name someone typed) is escaped, so '<' and '&' show as they
    are."""
    return QLabel(f'<a href="{href}" style="color:{TEXT};">{html.escape(_breakable(text))}</a>',
                  textFormat=Qt.RichText, wordWrap=True, **kwargs)


def _head(text: str, right: bool) -> QLabel:
    """A column heading. Long ones ('AVERAGE RISK') wrap onto two lines rather than widen the answer."""
    label = _plain(caps(text), objectName="fieldLabel", wordWrap=True)
    label.setAlignment((Qt.AlignRight if right else Qt.AlignLeft) | Qt.AlignBottom)
    return label


def _num(text: str, value: float | None = None) -> QLabel:
    label = QLabel(text, objectName="askNum")
    if value:
        label.setProperty("tone", "pos" if value > 0 else "neg")
    tabular_figures(label)
    return label


def _r(v: float | None) -> str:
    return "" if v is None else f"{v:+.2f}R".replace("-", "−")


def journal_of(db: Database) -> ask.Journal:
    return ask.Journal(db.trades(open_too=True), db.tags_by_id(), db.accounts(active_only=False),
                       [s.name for s in db.strategies(active_only=False)], home_zone.today())


class AskPanel(QFrame):
    openTrade = Signal(int)
    hideRequested = Signal()

    def __init__(self, db: Database, parent=None):
        super().__init__(parent, objectName="askPanel")
        self.db = db
        self.setStyleSheet(PANEL_QSS)
        self.setMinimumWidth(240)
        root = QVBoxLayout(self)
        root.setContentsMargins(L, L, L, L)
        root.setSpacing(M)

        head = QHBoxLayout()
        head.addWidget(QLabel("Assistant", objectName="section"))
        head.addStretch()
        self.hide_button = QPushButton("Hide")   # "Back to Review" when it shows in place of Review
        self.hide_button.setToolTip(HIDE_TIP)
        self.hide_button.clicked.connect(self.hideRequested)
        head.addWidget(self.hide_button)
        root.addLayout(head)
        intro = QLabel(INTRO, objectName="caption", wordWrap=True)
        root.addWidget(intro)

        self.scroll = QScrollArea(widgetResizable=True, frameShape=QFrame.NoFrame)
        # Answers wrap to the panel's width. Only when the panel is too narrow for a row of figures does a sideways
        # scroll bar show, so the last column can always be reached.
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.history = QWidget(objectName="askHistory")
        self.lines = QVBoxLayout(self.history)
        self.lines.setContentsMargins(0, 0, S, 0)
        self.lines.setSpacing(M)
        self.lines.addStretch(1)
        self.scroll.setWidget(self.history)
        root.addWidget(self.scroll, 1)
        bar = self.scroll.verticalScrollBar()
        bar.rangeChanged.connect(lambda _lo, hi: bar.setValue(hi))   # the newest answer stays in view
        self._suggestions: QWidget | None = None

        box = QHBoxLayout()
        box.setSpacing(S)
        self.input = QLineEdit()
        self.input.setPlaceholderText("Ask about your trades, e.g. biggest losses this month")
        self.input.returnPressed.connect(self.ask_typed)
        box.addWidget(self.input, 1)
        self.ask_button = QPushButton("Ask")
        self.ask_button.clicked.connect(self.ask_typed)
        box.addWidget(self.ask_button)
        root.addLayout(box)
        self._show_suggestions("Questions you can ask")

    # ---- asking ----------------------------------------------------------------------------------------------------

    def ask_typed(self):
        text = self.input.text().strip()
        if text:
            self.input.clear()
            self.ask(text)

    def ask(self, question: str):
        """Answers `question` below the earlier ones. Returns the answer (for tests)."""
        try:
            answer = ask.answer(question, journal_of(self.db))
        except Exception as e:  # a question it trips over must never take the journal down
            answer = ask.Answer(False, f"Something went wrong working that out ({type(e).__name__}). Try asking it "
                                       "another way.")
        self._add_question(question)
        self._add_answer(answer)
        return answer

    def show_trades(self, label: str, ids: tuple[int, ...]):
        """The trades behind a row of a split or comparison."""
        j = journal_of(self.db)
        by_id = {t.id: t for t in j.trades}
        ts = [by_id[i] for i in ids if i in by_id]
        a = ask.Answer(True, f"{label}: {len(ts)} trade{'s' * (len(ts) != 1)}, newest first.")
        a.trades = [ask.trade_row(t, j.today) for t in ts[:ask.MAX_LISTED]]
        a.more = max(0, len(ts) - ask.MAX_LISTED)
        self._add_question(label)
        self._add_answer(a)

    # ---- drawing ---------------------------------------------------------------------------------------------------

    def _insert(self, w: QWidget):
        self.lines.insertWidget(self.lines.count() - 1, w)

    def _add_question(self, text: str):
        if self._suggestions is not None:   # the list shown at the start makes way for the conversation
            self._suggestions.setParent(None)
            self._suggestions.deleteLater()
            self._suggestions = None
        q = QFrame(objectName="askQuestion")
        lay = QVBoxLayout(q)
        lay.setContentsMargins(M, S, M, S)
        lay.addWidget(_plain(text, wordWrap=True, textInteractionFlags=Qt.TextSelectableByMouse))
        self._insert(q)

    def _add_answer(self, a: ask.Answer):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(S)
        lay.addWidget(_plain(a.text, wordWrap=True, textInteractionFlags=Qt.TextSelectableByMouse))
        if a.read_as:
            lay.addWidget(_plain(f"Read as: {a.read_as}", objectName="caption", wordWrap=True))
        if a.trades:
            lay.addLayout(self._trade_grid(a))
        if a.groups:
            lay.addLayout(self._group_grid(a))
        for note in a.notes:
            lay.addWidget(_plain(note, objectName="askNote", wordWrap=True))
        if not a.understood:
            lay.addWidget(self._chips(ask.SUGGESTIONS))
        self._insert(w)

    def _trade_grid(self, a: ask.Answer) -> QGridLayout:
        g = QGridLayout()
        g.setHorizontalSpacing(M)
        g.setVerticalSpacing(XS)
        extra = any(r.extra for r in a.trades)
        heads = ("", "Trade", "Time held" if extra else "", "P/L", "R")
        for c, h in enumerate(heads):
            if h:
                g.addWidget(_head(h, right=c >= 2), 0, c, Qt.AlignBottom)
        for n, row in enumerate(a.trades, 1):
            g.addWidget(QLabel(str(n), objectName="muted"), n, 0)
            link = _link(f"{ask.TRADE_LINK}{row.id}", row.label)
            link.setToolTip("Open this trade")
            link.linkActivated.connect(lambda href: self.openTrade.emit(int(href[len(ask.TRADE_LINK):])))
            g.addWidget(link, n, 1)
            if extra:
                g.addWidget(_num(row.extra), n, 2, Qt.AlignRight)
            if row.is_open:   # no result yet: its P/L is only a placeholder, never a $0.00 break-even
                g.addWidget(_num("Open"), n, 3, Qt.AlignRight)
            else:
                g.addWidget(_num(money(row.pnl), row.pnl), n, 3, Qt.AlignRight)
                g.addWidget(_num(_r(row.r), row.r), n, 4, Qt.AlignRight)
        g.setColumnStretch(1, 1)
        if a.more:
            g.addWidget(QLabel(f"and {a.more} more", objectName="caption"), len(a.trades) + 1, 1)
        return g

    def _group_grid(self, a: ask.Answer) -> QGridLayout:
        g = QGridLayout()
        g.setHorizontalSpacing(M)
        g.setVerticalSpacing(XS)
        # The figure asked for gets its own column when it isn't the P/L already shown.
        show_asked = a.measure_name not in ("P/L", "Win rate", "Number of trades") and not all(
            r.value == money(r.net) for r in a.groups)
        for c, h in enumerate((a.group_title, "Trades", "Win rate", "P/L", a.measure_name if show_asked else "")):
            if h:
                g.addWidget(_head(h, right=c > 0), 0, c, Qt.AlignBottom)
        for n, row in enumerate(a.groups, 1):
            link = _link(f"group:{n}", row.label, objectName="askGroup")
            link.setToolTip("List these trades")
            link.linkActivated.connect(lambda _href, r=row: self.show_trades(r.label, r.ids))
            g.addWidget(link, n, 0)
            g.addWidget(_num(str(row.trades)), n, 1, Qt.AlignRight)
            g.addWidget(_num("—" if row.win_rate is None else f"{row.win_rate * 100:.0f}%"), n, 2, Qt.AlignRight)
            g.addWidget(_num(money(row.net), row.net), n, 3, Qt.AlignRight)
            if show_asked:
                g.addWidget(_num(row.value), n, 4, Qt.AlignRight)
        g.setColumnStretch(0, 1)
        return g

    def _chips(self, questions: list[str]) -> QWidget:
        w = QWidget()
        grid = QGridLayout(w)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(S)
        for i, text in enumerate(questions):   # one a line: a long question never runs off the panel
            b = QPushButton(text, objectName="askChip", cursor=Qt.PointingHandCursor)
            b.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
            b.clicked.connect(lambda _=False, t=text: self.ask(t))
            grid.addWidget(b, i, 0)
        return w

    def _show_suggestions(self, title: str):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(S)
        lay.addWidget(QLabel(caps(title), objectName="fieldLabel"))
        lay.addWidget(self._chips(ask.SUGGESTIONS))
        tip = QLabel("Any of them can be narrowed down: add a time (today, this week, in November, on Fridays, after "
                     "2pm), a symbol, long or short, an account, a strategy, a session, rules or a tag.",
                     objectName="caption", wordWrap=True)
        lay.addWidget(tip)
        self._suggestions = w
        self._insert(w)
