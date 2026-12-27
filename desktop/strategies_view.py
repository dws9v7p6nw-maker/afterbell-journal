"""Your strategies and your own questions: the buttons on the forms, and the windows that manage them."""
from __future__ import annotations

from dataclasses import replace

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QComboBox, QDialog, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit, QMessageBox, QPushButton, QTreeWidget,
    QTreeWidgetItem, QVBoxLayout, QWidget,
)

from config import OTHER_STRATEGY
from db import Database, Strategy
from questions import KINDS, Question
from style import FAINT, M, S, XL, XS, caps
from widgets import ChoiceRow, as_written


def name_problem(db: Database, name: str, strategy_id: int | None = None) -> str:
    """Why a strategy can't be called this ("" = it can)."""
    if not name:
        return "Type a name."
    if len(name) > 40:
        return "That name is too long for its button. Keep it to 40 letters."
    if name.lower() == OTHER_STRATEGY.lower():
        return f"“{OTHER_STRATEGY}” is always offered already. Choose another name."
    if any(s.name.lower() == name.lower() and s.id != strategy_id for s in db.strategies(active_only=False)):
        return f"There’s already a strategy called “{name}”."
    return ""


class StrategyRow(ChoiceRow):
    """Your strategies as buttons, with "+" to add one. It follows the one that is picked through a rename, and keeps an
    archived one where it is already in use."""

    def __init__(self, db: Database, other_label: str | None = None, placeholder: str = ""):
        add = QPushButton("+")
        add.setToolTip("Add a strategy")
        add.setFixedWidth(34)
        clear = QPushButton("Clear", objectName="link")
        clear.setToolTip("No strategy")
        ends = QWidget()
        row = QHBoxLayout(ends)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(S)
        row.addWidget(add)
        row.addWidget(clear)
        super().__init__(other_label, placeholder, trailing=ends)
        add.clicked.connect(self._add)
        clear.clicked.connect(self._clear)
        self.db = db
        self._strategies: dict[str, int] = {}
        self.pick("")

    def strategy_id(self) -> int | None:
        return self._strategies.get(self.value()[0])

    def pick(self, name: str, other: str = ""):
        """Shows this one picked, without telling anyone (a trade is being loaded)."""
        self._fill(lambda s: s.name == name, name)
        self.set_value(name, other)

    def reload(self):
        """The strategies were edited."""
        picked, (name, other) = self.strategy_id(), self.value()
        name = next((s.name for s in self.db.strategies(active_only=False) if s.id == picked), name)
        self._fill(lambda s: s.id == picked, name)
        self.set_value(name, other)

    def _fill(self, keep, name: str):
        self._strategies = {s.name: s.id for s in self.db.strategies(active_only=False) if s.active or keep(s)}
        unlisted = [name] if name and name != self.other_label and name not in self._strategies else []
        names = [*self._strategies, *unlisted]  # so that saving the trade again never drops its strategy
        if names != [n for n in self._buttons if n != self.other_label] or not self._buttons:
            self.set_options(names)

    def _clear(self):
        self.set_value("")
        self.changed.emit()

    def _add(self):
        name, ok = QInputDialog.getText(self, "Add strategy", "Name of the strategy:")
        name = name.strip()
        if not ok or not name:
            return
        old = next((s for s in self.db.strategies(active_only=False) if s.name.lower() == name.lower()), None)
        if old is not None:
            self.db.set_strategy_active(old.id, True)
            name = old.name
        elif problem := name_problem(self.db, name):
            QMessageBox.information(self, "Add strategy", as_written(problem))
            return
        else:
            self.db.add_strategy(name)
        self.pick(name)
        self.changed.emit()


def _tree(headers: list[str]) -> QTreeWidget:
    tree = QTreeWidget()
    tree.setHeaderLabels(headers)
    tree.header().setStretchLastSection(False)
    tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
    for col in range(1, len(headers)):
        tree.header().setSectionResizeMode(col, QHeaderView.ResizeToContents)
    tree.setRootIsDecorated(False)
    return tree


def _row(tree: QTreeWidget, texts: list[str], key: int, active: bool, select: bool):
    item = QTreeWidgetItem([*texts, "Active" if active else "Archived"])
    item.setData(0, Qt.UserRole, key)
    item.setToolTip(0, as_written(texts[0]))   # a name: shown as written, never as HTML
    if not active:
        for c in range(item.columnCount()):
            item.setForeground(c, QColor(FAINT))
    tree.addTopLevelItem(item)
    if select:
        tree.setCurrentItem(item)


class StrategyManager(QDialog):
    """Add, rename and archive your strategies, and open their checklists. `unsaved`: see QuestionManager."""

    def __init__(self, db: Database, unsaved=frozenset(), parent=None):
        super().__init__(parent)
        self.db = db
        self.unsaved = unsaved
        self.setWindowTitle("Manage strategies and checklists")
        self.resize(640, 520)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(XL, XL - 4, XL, XL)
        lay.setSpacing(M)
        lay.addWidget(QLabel("Strategies", objectName="h1"))
        info = QLabel("Add the setups you trade, each with its own checklist. Archived strategies are hidden from the "
                      "buttons but kept on past trades. Renaming also renames past trades.", objectName="muted")
        info.setWordWrap(True)
        lay.addWidget(info)
        lay.addSpacing(XS)

        add = QHBoxLayout()
        add.setSpacing(S)
        self.name = QLineEdit(placeholderText="New strategy, e.g. Opening range breakout")
        self.name.returnPressed.connect(self._add)
        add_btn = QPushButton("Add strategy", objectName="primary")
        add_btn.setAutoDefault(False)
        add_btn.clicked.connect(self._add)
        add.addWidget(self.name, 1)
        add.addWidget(add_btn)
        lay.addLayout(add)

        self.tree = _tree(["Strategy", "Checklist", "Used on", "Status"])
        self.tree.currentItemChanged.connect(self._on_select)
        self.tree.itemDoubleClicked.connect(lambda *_: self._checklist())
        lay.addWidget(self.tree, 1)

        btns = QHBoxLayout()
        btns.setSpacing(S)
        self.checklist_btn = QPushButton("Checklist…")
        self.checklist_btn.clicked.connect(self._checklist)
        self.rename_btn = QPushButton("Rename…")
        self.rename_btn.clicked.connect(self._rename)
        self.archive_btn = QPushButton("Archive")
        self.archive_btn.clicked.connect(self._toggle_archive)
        close = QPushButton("Done")
        close.clicked.connect(self.accept)
        for b in (self.checklist_btn, self.rename_btn, self.archive_btn, close):
            b.setAutoDefault(False)  # Enter belongs to the name box
        btns.addWidget(self.checklist_btn)
        btns.addWidget(self.rename_btn)
        btns.addWidget(self.archive_btn)
        btns.addStretch()
        btns.addWidget(close)
        lay.addLayout(btns)
        self._reload()

    def _reload(self, select: int | None = None):
        usage = self.db.strategy_usage()
        questions = [q for q in self.db.questions() if q.active]
        self.tree.clear()
        for s in self.db.strategies(active_only=False):
            used, asked = usage.get(s.name, 0), sum(q.strategy_id == s.id for q in questions)
            _row(self.tree, [s.name, f"{asked} question{'s' * (asked != 1)}" if asked else "",
                             f"{used} trade{'s' * (used != 1)}"], s.id, s.active, s.id == select)
        self._on_select()

    def _current(self) -> Strategy | None:
        item = self.tree.currentItem()
        return next((s for s in self.db.strategies(active_only=False) if item and s.id == item.data(0, Qt.UserRole)), None)

    def _on_select(self, *_):
        s = self._current()
        for b in (self.checklist_btn, self.rename_btn, self.archive_btn):
            b.setEnabled(s is not None)
        self.archive_btn.setText("Restore" if s and not s.active else "Archive")

    def _add(self):
        name = self.name.text().strip()
        if not name:
            return
        if problem := name_problem(self.db, name):
            QMessageBox.information(self, "Add strategy", as_written(problem))
            return
        self.name.clear()
        self._reload(self.db.add_strategy(name))

    def _rename(self):
        s = self._current()
        if not s:
            return
        name, ok = QInputDialog.getText(self, "Rename strategy", "New name:", text=s.name)
        name = name.strip()
        if not ok or name == s.name:
            return
        if problem := name_problem(self.db, name, s.id):
            QMessageBox.information(self, "Rename strategy", as_written(problem))
            return
        self.db.rename_strategy(s.id, name)
        self._reload(s.id)

    def _toggle_archive(self):
        s = self._current()
        if s:
            self.db.set_strategy_active(s.id, not s.active)
            self._reload(s.id)

    def _checklist(self):
        s = self._current()
        if s:
            QuestionManager(self.db, s, self.unsaved, self).exec()
            self._reload(s.id)


class QuestionManager(QDialog):
    """The questions of one strategy's checklist or, without a strategy, the ones asked on every trade. `unsaved`: the
    ones with an answer on the trade being edited that isn't saved yet (Question.key)."""

    def __init__(self, db: Database, strategy: Strategy | None = None, unsaved=frozenset(), parent=None):
        super().__init__(parent)
        self.db = db
        self.unsaved = unsaved
        self.strategy_id = strategy.id if strategy else None
        title = f"{strategy.name} checklist" if strategy else "Questions"
        self.setWindowTitle(title)
        self.resize(680, 520)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(XL, XL - 4, XL, XL)
        lay.setSpacing(M)
        head = QHBoxLayout()
        heading = QLabel(title, objectName="h1", textFormat=Qt.PlainText)
        heading.setWordWrap(True)
        head.addWidget(heading, 1)
        add_btn = QPushButton("+  New question", objectName="primary")
        add_btn.clicked.connect(self._add)
        head.addWidget(add_btn, 0, Qt.AlignTop)
        lay.addLayout(head)
        info = QLabel(("Asked on trades with this strategy." if strategy else
                       "Asked on every trade, whatever the strategy. Questions for one strategy go in its checklist.")
                      + " Answering is always optional. Archived questions are no longer asked, and past trades keep "
                        "their answers.", objectName="muted")
        info.setWordWrap(True)
        lay.addWidget(info)

        self.tree = _tree(["Question", "Answer", "Answered on", "Status"])
        self.tree.currentItemChanged.connect(self._on_select)
        self.tree.itemDoubleClicked.connect(lambda *_: self._edit())
        lay.addWidget(self.tree, 1)

        btns = QHBoxLayout()
        btns.setSpacing(S)
        self.edit_btn = QPushButton("Edit…")
        self.edit_btn.clicked.connect(self._edit)
        self.up_btn = QPushButton("Move up")
        self.up_btn.clicked.connect(lambda: self._move(-1))
        self.down_btn = QPushButton("Move down")
        self.down_btn.clicked.connect(lambda: self._move(1))
        self.archive_btn = QPushButton("Archive")
        self.archive_btn.clicked.connect(self._toggle_archive)
        for b in (self.edit_btn, self.up_btn, self.down_btn, self.archive_btn):
            btns.addWidget(b)
        btns.addStretch()
        close = QPushButton("Done")
        close.clicked.connect(self.accept)
        btns.addWidget(close)
        lay.addLayout(btns)
        self._reload()

    def answered(self, key: str) -> int:
        """How many trades have an answer to it."""
        return self.db.answer_counts().get(key, 0) + (key in self.unsaved)

    def _questions(self) -> list[Question]:
        return [q for q in self.db.questions() if q.strategy_id == self.strategy_id]

    def _reload(self, select: int | None = None):
        self.tree.clear()
        for q in self._questions():
            n = self.answered(q.key)
            _row(self.tree, [q.text, KINDS[q.kind], f"{n} trade{'s' * (n != 1)}"], q.id, q.active, q.id == select)
        self._on_select()

    def _current(self) -> Question | None:
        item = self.tree.currentItem()
        return next((q for q in self._questions() if item and q.id == item.data(0, Qt.UserRole)), None)

    def _on_select(self, *_):
        q, row = self._current(), self.tree.indexOfTopLevelItem(self.tree.currentItem())
        self.edit_btn.setEnabled(q is not None)
        self.archive_btn.setEnabled(q is not None)
        self.up_btn.setEnabled(q is not None and row > 0)
        self.down_btn.setEnabled(q is not None and row < self.tree.topLevelItemCount() - 1)
        self.archive_btn.setText("Restore" if q and not q.active else "Archive")

    def _add(self):
        self._ask(Question(strategy_id=self.strategy_id))

    def _edit(self):
        if q := self._current():
            self._ask(q)

    def _ask(self, q: Question):
        dialog = QuestionDialog(q, self.answered(q.key), self)
        if dialog.exec():
            self._reload(self.db.save_question(dialog.question))

    def _move(self, step: int):
        ids, row = [q.id for q in self._questions()], self.tree.indexOfTopLevelItem(self.tree.currentItem())
        moved = ids.pop(row)
        ids.insert(row + step, moved)
        self.db.order_questions(ids)
        self._reload(moved)

    def _toggle_archive(self):
        if q := self._current():
            self._reload(self.db.save_question(replace(q, active=not q.active)))


class QuestionDialog(QDialog):
    """One question: its text and how it is answered. `answered`: how many trades have an answer to it. Then the kind of
    answer stays, and an answer to choose from can be renamed but not taken away, so no saved answer changes meaning."""

    def __init__(self, question: Question, answered: int, parent=None):
        super().__init__(parent)
        self.question = question
        self._kept = len(question.options) if answered else 0
        self.setWindowTitle("Edit question" if question.id else "New question")
        self.setMinimumWidth(520)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(XL, XL - 4, XL, XL)
        lay.setSpacing(M)
        lay.addWidget(QLabel(self.windowTitle(), objectName="h1"))
        lay.addWidget(QLabel(caps("Question"), objectName="fieldLabel"))
        self.text = QLineEdit(question.text, placeholderText="e.g. Was it with the higher timeframe?")
        lay.addWidget(self.text)
        lay.addWidget(QLabel(caps("Answered with"), objectName="fieldLabel"))
        self.kind = QComboBox()
        for key, label in KINDS.items():
            self.kind.addItem(label, key)
        self.kind.setCurrentIndex(self.kind.findData(question.kind))
        self.kind.setEnabled(not answered)
        self.kind.currentIndexChanged.connect(self._show_options)
        lay.addWidget(self.kind)
        if answered:
            note = QLabel(f"{answered} trade{'s have' if answered != 1 else ' has'} an answer to this, so how it is "
                          "answered can’t change.", objectName="caption")
            note.setWordWrap(True)
            lay.addWidget(note)
        self.options = QWidget()
        self.option_lines = QVBoxLayout(self.options)
        self.option_lines.setContentsMargins(0, 0, 0, 0)
        self.option_lines.setSpacing(S)
        self.option_lines.addWidget(QLabel(caps("Answers to choose from"), objectName="fieldLabel"))
        self._options: list[QLineEdit] = []
        more = QPushButton("Add an answer", objectName="link")
        more.setAutoDefault(False)
        more.clicked.connect(lambda: self._add_option().setFocus())
        self.option_lines.addWidget(more, 0, Qt.AlignLeft)
        for option in question.options or ["", ""]:
            self._add_option(option)
        lay.addWidget(self.options)
        lay.addSpacing(S)
        btns = QHBoxLayout()
        btns.addStretch()
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        save = QPushButton("Save question", objectName="primary")
        save.setDefault(True)
        save.clicked.connect(self._save)
        btns.addWidget(cancel)
        btns.addWidget(save)
        lay.addLayout(btns)
        self._show_options()

    def _add_option(self, text: str = "") -> QLineEdit:
        line = QLineEdit(text, placeholderText=f"Answer {len(self._options) + 1}")
        self._options.append(line)
        self.option_lines.insertWidget(self.option_lines.count() - 1, line)
        return line

    def _show_options(self, *_):
        self.options.setVisible(self.kind.currentData() == "choice")
        self.adjustSize()

    def _save(self):
        text, kind = self.text.text().strip(), self.kind.currentData()
        options = [line.text().strip() for line in self._options] if kind == "choice" else []
        problem = ""
        if not text:
            problem = "Type the question."
        elif not all(options[:self._kept]):
            problem = "This question has answers on your trades, so an answer can be renamed but not left empty."
        options = [option for option in options if option]
        if not problem and kind == "choice" and len(options) < 2:
            problem = "Add at least two answers to choose from."
        if not problem and len({option.lower() for option in options}) < len(options):
            problem = "Two of the answers are the same."
        if problem:
            QMessageBox.information(self, "Question", problem)
            return
        self.question = replace(self.question, text=text, kind=kind, options=options)
        self.accept()
