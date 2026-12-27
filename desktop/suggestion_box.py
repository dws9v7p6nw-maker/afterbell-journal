"""What is shown under a price box for a value that was read from a screenshot: the price, and what you can do with it.
Nothing of it is saved unless you say so (recovery.py)."""
from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from config import fmt_num
from recovery import CONFIRMED, MORE, NAMES, PENDING, TO_CONFIRM, Suggestion
from style import M, S, XS
from widgets import clear_layout

ACTIONS = (("Accept", "Use this price"), ("Edit", "Put it in the box to change it"),
           ("Dismiss", "Don’t suggest it again"))
ADDED = (("Remove", "Take this take profit away again"),)     # for one you added, which has no box of its own


def _text(s: Suggestion) -> str:
    said = (f" {TO_CONFIRM}" if s.answer == PENDING else
            f" ({'screenshot, confirmed' if s.answer == CONFIRMED else 'yours'})")
    if s.field != MORE:
        return fmt_num(s.price) + said
    return f"{NAMES[MORE].capitalize()}: {fmt_num(s.price)}{f' × {fmt_num(s.qty)}' if s.qty else ''}{said}"


class SuggestionBox(QWidget):
    """The suggestions for one price box, one under another. Tab goes from that box to their buttons."""
    answered = Signal(str, object)       # "Accept" / "Edit" / "Dismiss" / "Remove", the Suggestion

    def __init__(self, box: QWidget, parent=None):
        super().__init__(parent)
        self.box = box
        self.suggestions: list[Suggestion] = []
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(0, 0, 0, 0)
        self.lay.setSpacing(S)
        self.hide()

    def show_suggestions(self, suggestions: list[Suggestion]):
        if suggestions == self.suggestions:
            return
        self.suggestions = suggestions
        clear_layout(self.lay)
        before = self.box
        for s in suggestions:
            one = QWidget()
            lay = QVBoxLayout(one)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(XS)
            said = QLabel(_text(s), objectName="caption" if s.answer else "fieldFlag")
            said.setWordWrap(True)
            lay.addWidget(said)
            row = QHBoxLayout()
            row.setSpacing(M)
            for name, tip in ADDED if s.answer else ACTIONS:
                button = QPushButton(name, objectName="link")
                button.setToolTip(tip)
                button.clicked.connect(lambda _=False, name=name, s=s: self.answered.emit(name, s))
                row.addWidget(button)
            row.addStretch()
            lay.addLayout(row)
            self.lay.addWidget(one)
            for button in one.findChildren(QPushButton):
                self.setTabOrder(before, button)
                before = button
        self.setVisible(bool(suggestions))
