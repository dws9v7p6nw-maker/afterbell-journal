"""The setup checklist: a small floating window you can leave open beside TradingView while you plan a trade.

It isn't modal and (by default) stays on top of other windows, so you can click around your browser and the journal
while it's open. Every click updates the trade you're logging straight away; it's saved with the trade when you
press Save trade. The questions are the strategy's own (Tags > Manage strategies and checklists…).
"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget,
)

from questions import Question
from style import L, M, S, XS
import style as _style
from widgets import FlowLayout, clear_layout

_LAB = _style.LAB


class ChoiceButtons(QWidget):
    """A row of exclusive buttons that can also be cleared by clicking the chosen one again.
    `options` is a list of (label, value); `value()` is the chosen value or None."""

    changed = Signal()

    def __init__(self, options: list[tuple[str, int]], value: int | None = None, clearable: bool = True,
                 object_name: str = "choice", parent=None):
        super().__init__(parent)
        self._value = value
        self._clearable = clearable
        self.buttons: dict[int, QPushButton] = {}
        # A flow layout: buttons keep their full text and wrap onto a second line if a row is too narrow
        lay = FlowLayout(self, hspacing=S, vspacing=S)
        lay.setContentsMargins(0, 0, 0, 0)
        for label, v in options:
            b = QPushButton(label, objectName=object_name, checkable=True)
            b.clicked.connect(lambda _=False, v=v: self._clicked(v))
            self.buttons[v] = b
            lay.addWidget(b)
        self._shot()

    def _clicked(self, v: int):
        self._value = None if (self._value == v and self._clearable) else v
        self._shot()
        self.changed.emit()

    def _shot(self):
        for v, b in self.buttons.items():
            b.setChecked(v == self._value)

    def value(self) -> int | None:
        return self._value

    def set_value(self, v: int | None):
        self._value = v
        self._shot()


def question_buttons(q: Question, value: int | None) -> ChoiceButtons:
    return ChoiceButtons(q.buttons, value, object_name="rate" if q.kind == "rating" else "choice")


class ChecklistWindow(QDialog):
    """Emits answersChanged({Question.key: answer}) after every click, unanswered questions left out."""

    answersChanged = Signal(dict)

    def __init__(self, parent=None):
        super().__init__(parent, Qt.Window | Qt.WindowTitleHint | Qt.WindowCloseButtonHint | Qt.WindowStaysOnTopHint)
        self.setModal(False)
        # Always opens at a comfortable size: wide enough for the longest option, tall enough for all the
        # questions at once (but never bigger than the screen).
        width, height, min_h = 580, 900, 560
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            height = min(height, avail.height() - 60)
            width = min(width, avail.width() - 60)
            min_h = min(min_h, height)
        self.setMinimumSize(min(500, width), min_h)
        self.resize(width, height)
        self.questions: list[Question] = []
        self.choices: dict[str, ChoiceButtons] = {}
        self.add_question = None   # set by the trade form: adds a question of your own to this checklist

        lay = QVBoxLayout(self)
        lay.setContentsMargins(L + XS, L, L + XS, L)
        lay.setSpacing(M)
        # the strategy's name and the questions are shown as written, never as HTML (they can come from a backup)
        self.title = QLabel(objectName="h2", textFormat=Qt.PlainText)
        self.subtitle = QLabel(objectName="caption", textFormat=Qt.PlainText)
        self.subtitle.setWordWrap(True)
        lay.addWidget(self.title)
        lay.addWidget(self.subtitle)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.body = QWidget(objectName="page")
        self.scroll.setWidget(self.body)
        self.rows = QVBoxLayout(self.body)
        self.rows.setContentsMargins(0, 0, XS, 0)
        self.rows.setSpacing(L)
        lay.addWidget(self.scroll, 1)

        self.count = QLabel(objectName="caption")
        lay.addWidget(self.count)
        foot = QHBoxLayout()
        foot.setSpacing(S)
        clear = QPushButton("Clear all", objectName="link")
        clear.clicked.connect(self._clear_all)
        add = QPushButton("+  Add question", objectName="link")
        add.setToolTip("Add a question of your own to this checklist")
        add.clicked.connect(lambda: self.add_question and self.add_question())
        self.on_top = QCheckBox("Stay on top")
        self.on_top.setObjectName("inline")
        self.on_top.setToolTip("Keeps this window above TradingView and your other windows")
        self.on_top.setChecked(True)
        self.on_top.toggled.connect(self._set_on_top)
        close = QPushButton("Close")
        close.clicked.connect(self.close)
        foot.addWidget(clear)
        foot.addWidget(add)
        foot.addWidget(self.on_top)
        foot.addStretch()
        foot.addWidget(close)
        lay.addLayout(foot)

    # ---- what it shows ---------------------------------------------------------------------------

    def set_state(self, strategy: str, questions: list[Question], answers: dict[str, int], subtitle: str):
        """Show `strategy`'s questions with these answers (called when it opens, and whenever the trade or
        strategy being edited changes). Does not emit answersChanged."""
        self.questions = questions
        self.setWindowTitle(f"{strategy} checklist")
        self.title.setText(f"{strategy} checklist")
        self.subtitle.setText(subtitle)
        clear_layout(self.rows)
        self.choices = {}
        for i, q in enumerate(questions, start=1):
            box = QVBoxLayout()
            box.setSpacing(S)
            text = QLabel(f"{i}.  {q.text}", objectName="rowTitle", textFormat=Qt.PlainText)
            text.setWordWrap(True)
            box.addWidget(text)
            buttons = question_buttons(q, answers.get(q.key))
            buttons.changed.connect(self._changed)
            self.choices[q.key] = buttons
            box.addWidget(buttons)
            self.rows.addLayout(box)
        self.rows.addStretch()
        self._update_count()

    def showEvent(self, event):
        super().showEvent(event)
        if _LAB and not getattr(self, "_fitted", False):  # design-lab looks are roomier: still open with every
            self._fitted = True                            # question in view (once; your own resizing is kept)
            self._fit_questions()

    def _fit_questions(self):
        """Design-lab looks only: grow the window (never past the screen) so all the questions show at once, as
        they do in the classic and new looks at the standard size. Runs as the window first opens, when its
        buttons have their final size and before it appears on screen."""
        extra = self.body.sizeHint().height() - self.scroll.viewport().height()
        screen = self.screen() or QGuiApplication.primaryScreen()
        room = screen.availableGeometry().height() - 60 if screen is not None else self.height()
        if extra > 0:
            self.resize(self.width(), max(self.height(), min(self.height() + extra, room)))

    # ---- answers ----------------------------------------------------------------------------------

    def answers(self) -> dict[str, int]:
        return {key: buttons.value() for key, buttons in self.choices.items() if buttons.value() is not None}

    def _changed(self):
        self._update_count()
        self.answersChanged.emit(self.answers())

    def _clear_all(self):
        for buttons in self.choices.values():
            buttons.set_value(None)
        self._changed()

    def _update_count(self):
        self.count.setText(f"{len(self.answers())} of {len(self.questions)} answered  ·  saved with the trade when you press Save trade")

    def _set_on_top(self, on: bool):
        was_visible = self.isVisible()
        self.setWindowFlag(Qt.WindowStaysOnTopHint, on)
        if was_visible:
            self.show()  # changing a window flag hides it; bring it back where it was
