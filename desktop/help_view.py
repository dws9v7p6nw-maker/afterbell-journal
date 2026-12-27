"""The Help menu: About, and the report for the developer."""
from __future__ import annotations

import platform
from datetime import datetime
from pathlib import Path

from PySide6 import __version__ as qt_version
from PySide6.QtCore import QStandardPaths, Qt
from PySide6.QtWidgets import (
    QDialog, QFileDialog, QHBoxLayout, QLabel, QMessageBox, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget,
)

from app_log import safe_lines
from backup_view import not_saved
from config import APP_NAME, APP_VERSION, DISCLAIMER, FEEDBACK_EMAIL, SHOTS_DIR
from db import Database
from style import L, LOOK, M, S, XL, caps

ERRORS_SHOWN = 100
# Every connection the app makes is named here. One that is added has to be added here too.
PRIVACY = (
    "Your journal is stored on this PC. There is no account and no tracking.",
    "By itself, the app only gets new versions of the app (from afterbell-journal.vercel.app, and only when it was installed). "
    "No personal data is sent. Like any website, it can see your internet address.",
    "View on chart opens TradingView in your browser, only when you press it. The link holds the trade’s symbol and "
    "timeframe, nothing else.",
) + (("Send feedback opens your own email app with a new message to the maker, only when you press it. Nothing is "
       "sent until you send it yourself.",) if FEEDBACK_EMAIL else ())


def _label(text: str, name: str = "") -> QLabel:
    return QLabel(text, objectName=name, textFormat=Qt.PlainText, wordWrap=True)


class AboutDialog(QDialog):
    def __init__(self, about_updates: str = "", parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle(f"About {APP_NAME}")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(XL, XL - 4, XL, XL)
        lay.setSpacing(M)
        heading = _label(APP_NAME, "h1")
        heading.setMinimumWidth(512)
        lay.addWidget(heading)
        lay.addWidget(_label(" ".join(filter(None, (f"Version {APP_VERSION}.", about_updates))), "muted"))
        lay.addSpacing(S)
        lay.addWidget(_label(DISCLAIMER))
        lay.addWidget(_label(f"{APP_NAME} is not financial advice."))
        lay.addSpacing(S)
        lay.addWidget(_label(caps("Privacy"), "fieldLabel"))
        for text in PRIVACY:
            lay.addWidget(_label(text))
        lay.addSpacing(S)
        lay.addWidget(_label("Made with Qt (LGPL) and other free software. Their licences come with the installed app.", "muted"))
        lay.addSpacing(S)
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        lay.addWidget(close, 0, Qt.AlignRight)


def report_text(db: Database) -> str:
    """What a report says: only what is put together here, never anything you typed, or a name, price or path."""
    counts = {name: db.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for name, table in (
        ("Trades", "trades"), ("Missed reads", "missed_reads"), ("Accounts", "accounts"), ("Strategies", "strategies"),
        ("Questions", "questions"), ("Tags", "tags"), ("Fills", "trade_fills"))}
    counts["Screenshots"] = sum(1 for f in SHOTS_DIR.glob("*") if f.is_file())
    return "\n".join([
        f"{APP_NAME} report, {datetime.now():%Y-%m-%d %H:%M}", "",
        f"App: {APP_VERSION}, look: {LOOK}",
        f"Windows: {platform.version()}, {platform.machine()}",
        f"Python: {platform.python_version()}, Qt: {qt_version}", "",
        *(f"{name}: {n}" for name, n in counts.items()),
        f"Journal layout: {db.conn.execute('PRAGMA user_version').fetchone()[0]}", "",
        "Errors, newest last:", *(safe_lines(ERRORS_SHOWN) or ["none"]), ""])


class ReportDialog(QDialog):
    """Shows the exact text first; what is saved is what is shown."""

    def __init__(self, db: Database, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("Report for the developer")
        self.resize(760, 560)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(XL, XL - 4, XL, XL)
        lay.setSpacing(L)
        lay.addWidget(_label("Report for the developer", "h1"))
        lay.addWidget(_label("This is everything the report says. There are no trades, notes, prices or names in it. "
                             "Nothing is sent: save the file, then send it yourself.", "muted"))
        self.text = QPlainTextEdit(report_text(db), readOnly=True)
        lay.addWidget(self.text, 1)
        btns = QHBoxLayout()
        btns.setSpacing(S)
        btns.addStretch()
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        save = QPushButton("Save the report…", objectName="primary")
        save.setDefault(True)
        save.clicked.connect(self._save)
        btns.addWidget(cancel)
        btns.addWidget(save)
        lay.addLayout(btns)

    def _save(self):
        folder = QStandardPaths.writableLocation(QStandardPaths.DocumentsLocation)
        path, _ = QFileDialog.getSaveFileName(self, "Save the report", f"{folder}/afterbell-journal-report.txt",
                                              "Text files (*.txt)")
        if not path:
            return
        try:
            Path(path).write_text(self.text.toPlainText(), encoding="utf-8")
        except OSError as e:   # e.g. a folder Windows guards (Controlled folder access guards Documents)
            QMessageBox.warning(self, "Save the report", not_saved(e, path, "The report", "save the report"))
            return
        self.accept()
