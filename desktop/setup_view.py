"""The first-run window and View > Time zone…"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox, QCompleter, QDialog, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton, QVBoxLayout, QWidget,
)

import home_zone
from config import APP_NAME, DISCLAIMER, parse_size
from db import Database
from strategies_view import name_problem
from style import L, M, S, XL
from widgets import field_box


class ZonePicker(QWidget):
    """Every time zone, to pick from the list or find by typing a city."""

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(S)
        self.box = QComboBox(editable=True, insertPolicy=QComboBox.NoInsert)
        for zone in home_zone.choices():
            self.box.addItem(zone.replace("_", " "), zone)
        self.box.completer().setCompletionMode(QCompleter.PopupCompletion)
        self.box.completer().setFilterMode(Qt.MatchContains)
        self.box.setCurrentIndex(self.box.findData(home_zone.name()))
        lay.addWidget(self.box)
        note = QLabel("Every time in your journal is the time there. It can’t be changed once you have logged a trade.",
                      objectName="caption")
        note.setWordWrap(True)
        lay.addWidget(note)

    def zone(self) -> str:
        """"" when what was typed isn't one."""
        i = self.box.findText(self.box.currentText().strip(), Qt.MatchFixedString)
        return self.box.itemData(i) if i >= 0 else ""

    def save(self, db: Database) -> str:
        """Makes it the journal's. Returns what is wrong ("" = saved)."""
        zone = self.zone()
        if not zone:
            return "Pick your time zone from the list. Typing a city finds it."
        if zone != home_zone.name():
            try:
                db.set_zone(zone)
            except ValueError as e:
                return f"The time zone wasn’t changed: {e}."
        return ""


class TimeZoneDialog(QDialog):
    def __init__(self, db: Database, parent=None):
        super().__init__(parent)
        self.db = db
        self.setWindowTitle("Time zone")
        self.setMinimumWidth(460)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(XL, XL - 4, XL, XL)
        lay.setSpacing(M)
        lay.addWidget(QLabel("Time zone", objectName="h1"))
        self.picker = ZonePicker()
        lay.addWidget(self.picker)
        lay.addSpacing(S)
        btns = QHBoxLayout()
        btns.addStretch()
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        save = QPushButton("Save time zone", objectName="primary")
        save.setDefault(True)
        save.clicked.connect(self._save)
        btns.addWidget(cancel)
        btns.addWidget(save)
        lay.addLayout(btns)

    def _save(self):
        if problem := self.picker.save(self.db):
            QMessageBox.information(self, "Time zone", problem)
        else:
            self.accept()


class WelcomeDialog(QDialog):
    """Shown once, on a new journal. Everything in it can be left as it is and changed later."""
    DONE = "welcomed"   # the setting that says it was shown
    RESTORE = 2         # what exec() returns when you would rather restore a backup

    @classmethod
    def wanted(cls, db: Database) -> bool:
        return db.setting(cls.DONE) is None and not db.has_records()

    def __init__(self, db: Database, parent=None):
        super().__init__(parent)
        self.db = db
        self.setWindowTitle(APP_NAME)
        self.setMinimumWidth(540)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(XL, XL - 4, XL, XL)
        lay.setSpacing(L)
        lay.addWidget(QLabel(f"Welcome to {APP_NAME}", objectName="h1"))
        about = QLabel("Your journal is kept on this PC. Three things to start with; you can skip them and add them later "
                       "from the menus.", objectName="muted")
        about.setWordWrap(True)
        lay.addWidget(about)

        self.picker = ZonePicker()
        lay.addLayout(field_box("Your time zone", self.picker))
        account = QWidget()
        row = QHBoxLayout(account)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(M)
        self.account = QLineEdit(placeholderText=f"Name, e.g. {db.accounts()[0].name}")
        self.size = QLineEdit(placeholderText="Size, e.g. 50,000 or 50k")
        row.addWidget(self.account, 1)
        row.addWidget(self.size, 1)
        lay.addLayout(field_box("Your first account", account))
        self.strategy = QLineEdit(placeholderText="e.g. Opening range breakout")
        lay.addLayout(field_box("Your first strategy", self.strategy))

        small = QLabel(DISCLAIMER, objectName="caption")
        small.setWordWrap(True)
        lay.addWidget(small)
        btns = QHBoxLayout()
        btns.setSpacing(S)
        restore = QPushButton("Restore a backup…")
        restore.setAutoDefault(False)
        restore.clicked.connect(lambda: self.done(self.RESTORE))
        btns.addWidget(restore)
        btns.addStretch()
        skip = QPushButton("Skip")
        skip.clicked.connect(self.reject)
        start = QPushButton("Start my journal", objectName="primary")
        start.setDefault(True)
        start.clicked.connect(self._start)
        btns.addWidget(skip)
        btns.addWidget(start)
        lay.addLayout(btns)

    def _start(self):
        name, strategy = self.account.text().strip(), self.strategy.text().strip()
        size = parse_size(self.size.text())
        problem = ""
        if self.size.text().strip() and not size:
            problem = "Type the account size like 50,000 or 50k, or leave it empty."
        elif strategy:
            problem = name_problem(self.db, strategy)
        problem = problem or self.picker.save(self.db)
        if problem:
            QMessageBox.information(self, APP_NAME, problem)
            return
        first = self.db.accounts()[0]
        self.db.update_account(first.id, name or first.name, size or first.size)
        if strategy:
            self.db.add_strategy(strategy)
        self.accept()

    def done(self, result: int):
        super().done(result)   # first: it closes even when nothing can be saved
        self.db.set_setting(self.DONE, "1")
