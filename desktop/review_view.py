"""Review tab: Gallery and Calendar sub-tabs, with one account filter for both, and the Assistant on the right."""
from __future__ import annotations

from PySide6.QtCore import QEvent, QSize, Qt, Signal
from PySide6.QtWidgets import (
    QComboBox, QHBoxLayout, QLabel, QPushButton, QSplitter, QStackedWidget, QTabBar, QVBoxLayout, QWidget,
)

from ask_panel import HIDE_TIP, AskPanel
from calendar_view import CalendarView
from config import account_label
from db import Database
from gallery_view import GalleryView
from missed_view import MissedView
from style import L, S, XL

ASSISTANT_TIP = "Show or hide the Assistant: questions about your trades, answered on this PC"
NARROW_TIP = ("This window is too narrow for the Assistant beside Review: show it in place of Review, or go back to "
              "Review (a wider window shows both)")


def _min_width(w: QWidget) -> int:
    """The narrowest `w` can be, as its layout sees it."""
    return max(w.minimumWidth(), w.minimumSizeHint().width())


class _Splitter(QSplitter):
    """Review on the left, the Assistant on the right. Only Review counts towards the narrowest the window can be: the
    Assistant must never push the window off a small screen (when there isn't room for both, ReviewView shows one)."""

    def minimumSizeHint(self) -> QSize:
        return QSize(_min_width(self.widget(0)), super().minimumSizeHint().height())


class ReviewView(QWidget):
    openTrade = Signal(int)

    def __init__(self, db: Database, parent=None):
        super().__init__(parent)
        self.db = db
        # Review on the left, the Assistant on the right (drag the edge to resize it).
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.splitter = _Splitter(Qt.Horizontal, childrenCollapsible=False)
        outer.addWidget(self.splitter)
        self.main = main = QWidget()   # Review itself: the sub-tabs, the account filter and the page
        root = QVBoxLayout(main)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        bar = QHBoxLayout()
        bar.setContentsMargins(XL, L, XL, 0)
        bar.setSpacing(S)
        self.tabs = QTabBar(objectName="subTabs", expanding=False, drawBase=False)
        self.tabs.addTab("Gallery")
        self.tabs.addTab("Calendar")
        self.tabs.addTab("Missed Reads")
        bar.addWidget(self.tabs)
        bar.addStretch()
        self.account_label = QLabel("Account", objectName="caption")
        bar.addWidget(self.account_label)
        self.account = QComboBox()
        self.account.setMinimumWidth(190)
        self.account.setToolTip("Show one account's trades, or all accounts combined")
        self.account.currentIndexChanged.connect(self._account_changed)
        bar.addWidget(self.account)
        bar.addSpacing(S)
        self.assistant_btn = QPushButton("Assistant", objectName="choice", checkable=True, checked=True)
        self.assistant_btn.setToolTip(ASSISTANT_TIP)
        bar.addWidget(self.assistant_btn)
        root.addLayout(bar)

        self.gallery = GalleryView(db, top_margin=L)
        self.calendar = CalendarView(db)
        self.missed = MissedView(db)  # setups not taken: no account, never in trade stats
        self.stack = QStackedWidget()
        self.stack.addWidget(self.gallery)
        self.stack.addWidget(self.calendar)
        self.stack.addWidget(self.missed)
        root.addWidget(self.stack, 1)

        self.assistant = AskPanel(db)
        self.splitter.addWidget(main)
        self.splitter.addWidget(self.assistant)
        self.splitter.setStretchFactor(0, 1)
        self.splitter.setStretchFactor(1, 0)
        self.splitter.setSizes([1060, 400])
        self._assistant_wanted = True   # the Assistant button's choice; it only shows when there's room as well
        self._instead = False   # in a window too narrow for both, the Assistant shows in place of Review
        self.assistant_btn.toggled.connect(self._assistant_toggled)
        self.assistant.hideRequested.connect(lambda: self.assistant_btn.setChecked(False))
        self.assistant.openTrade.connect(self.openTrade)   # a trade in an answer: open it
        self.gallery.openTrade.connect(self.openTrade)
        self.calendar.openTrade.connect(self.openTrade)
        self.tabs.currentChanged.connect(self._switch)

    # ---- the Assistant: shown when asked for and when it fits ----------------------------------------------------

    def _assistant_toggled(self, on: bool):
        if self.assistant_fits():
            self._assistant_wanted = on
        else:   # too narrow for both: the button (or the panel's "Back to Review") swaps one for the other
            self._instead = on
            if on:
                self._assistant_wanted = True   # and it stays beside Review once the window is made wider
        self._fit_assistant()

    def assistant_fits(self) -> bool:
        """Whether Review and the Assistant both fit side by side at this width."""
        return self.width() >= (_min_width(self.splitter.widget(0)) + self.splitter.handleWidth()
                                + _min_width(self.assistant))

    def _fit_assistant(self):
        """On a narrow window (a laptop, or a PC at 125 % or more) the Assistant steps aside rather than make the window
        wider than the screen. Its button then shows it in place of Review, the whole width of the window, and its
        Hide button turns into "Back to Review". Once there's room it comes back beside Review by itself, unless it
        was hidden on purpose."""
        room = self.assistant_fits()
        if room:
            self._instead = False
        show = self._assistant_wanted if room else self._instead
        review = room or not self._instead
        if self.main.isVisibleTo(self) != review:
            self.main.setVisible(review)
        if self.assistant.isVisibleTo(self) != show:
            self.assistant.setVisible(show)
        self.assistant.hide_button.setText("Hide" if room else "Back to Review")
        self.assistant.hide_button.setToolTip(HIDE_TIP if room else "Show Review again in place of the Assistant")
        self.assistant_btn.setToolTip(ASSISTANT_TIP if room else NARROW_TIP)
        if self.assistant_btn.isChecked() != show:   # the button shows what you see, without changing the choice
            self.assistant_btn.blockSignals(True)
            self.assistant_btn.setChecked(show)
            self.assistant_btn.blockSignals(False)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._fit_assistant()

    def event(self, e) -> bool:
        done = super().event(e)
        if e.type() == QEvent.LayoutRequest:   # Review's own narrowest width changed (a sub-tab, the account list)
            self._fit_assistant()
        return done

    def _fill_accounts(self):
        selected = self.account.currentData()
        self.account.blockSignals(True)
        self.account.clear()
        self.account.addItem("All accounts", None)
        for a in self.db.accounts(active_only=False):
            self.account.addItem(account_label(a.name, a.size) + ("" if a.active else "  (archived)"), a.id)
        self.account.setCurrentIndex(max(self.account.findData(selected), 0))
        self.account.blockSignals(False)
        self._apply_account()

    def _apply_account(self):
        account_id = self.account.currentData()
        self.gallery.account_id = account_id
        self.calendar.account_id = account_id

    def _account_changed(self, _i):
        self._apply_account()
        self.stack.currentWidget().refresh()

    def _switch(self, index: int):
        self.stack.setCurrentIndex(index)
        on_missed = self.stack.currentWidget() is self.missed  # the account filter doesn't apply there
        self.account_label.setVisible(not on_missed)
        self.account.setVisible(not on_missed)
        self.refresh()

    def refresh(self):
        self._fill_accounts()
        self.stack.currentWidget().refresh()
