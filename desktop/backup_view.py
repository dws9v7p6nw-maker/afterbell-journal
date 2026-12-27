"""File > Save a backup… and Restore a backup… (backup.py does the work)."""
from __future__ import annotations

import sqlite3
import threading
from datetime import date
from pathlib import Path

from PySide6.QtCore import QStandardPaths, Qt, Signal
from PySide6.QtWidgets import QDialog, QFileDialog, QLabel, QMessageBox, QPushButton, QVBoxLayout, QWidget

import backup
from app_log import log_error
from config import APP_NAME
from style import M, XL
from widgets import as_written

FILES = f"Afterbell Journal backups (*{backup.EXTENSION})"
FILES_TO_OPEN = f"Afterbell Journal backups (*{backup.EXTENSION} *{backup.OLD_EXTENSION})"


class Stopped(Exception):
    """You pressed Cancel."""


class Working(QDialog):
    """Says how far `work` is while it runs on a thread of its own. `work` gets a function to call with how much is done;
    that stops it when you press Cancel."""
    _moved = Signal(int)
    _ended = Signal()

    def __init__(self, title: str, work, parent: QWidget | None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(380)
        self.answer = self.error = None
        self._work, self._stop, self._told = work, False, -1
        lay = QVBoxLayout(self)
        lay.setContentsMargins(XL, XL - 4, XL, XL)
        lay.setSpacing(M)
        lay.addWidget(QLabel(title, objectName="h2"))
        self.text = QLabel("Getting ready…", objectName="muted")
        lay.addWidget(self.text)
        self.cancel = QPushButton("Cancel")
        self.cancel.clicked.connect(self.reject)
        lay.addWidget(self.cancel, 0, Qt.AlignRight)
        self._moved.connect(self._show)
        self._ended.connect(self.accept)

    def run(self):
        """What `work` returns. Raises what it raises, or Stopped."""
        threading.Thread(target=self._run, name="backup").start()
        self.exec()
        if self.error is not None:
            raise self.error
        if self._stop:   # just as it was done
            raise Stopped
        return self.answer

    def _run(self):
        try:
            self.answer = self._work(self._progress)
        except Exception as e:   # raised again in run()
            self.error = e
        self._ended.emit()

    def _progress(self, done: int, of: int):
        if self._stop:
            raise Stopped
        percent = 100 * done // of
        if percent != self._told:
            self._told = percent
            self._moved.emit(percent)

    def _show(self, percent: int):
        if not self._stop:
            self.text.setText(f"{percent}% done")

    def reject(self):   # Cancel, Esc and the X: it closes once the work has stopped
        self._stop = True
        self.cancel.setEnabled(False)
        self.text.setText("Stopping…")


def _why(error: Exception) -> str:
    return str(error) if isinstance(error, backup.Problem) else getattr(error, "strerror", None) or str(error)


def not_saved(error: OSError, path: str, what: str, doing: str, busy: str = "") -> str:
    """Why a file the app was writing wasn't saved, naming its folder. `what`: "The backup"; `doing`: "save the backup"
    (what to do again); `busy`: a sentence for a file another program may have open. When Windows wouldn't let it be
    written: with Windows Security's Controlled folder access on, Documents is one folder an app can't write in."""
    folder = str(Path(path).parent)
    if isinstance(error, PermissionError):
        return (f"{what} wasn’t saved: Windows didn’t let {APP_NAME} write in this folder:\n{folder}\n\n{busy}"
                "Windows Security’s Controlled folder access may be guarding it (it guards Documents, for one). "
                f"{doing[:1].upper() + doing[1:]} again and choose another folder, one outside Documents.")
    return (f"{what} wasn’t saved. {_why(error)}\n\nThe folder: {folder}\n"
            f"{busy}If it happens again, {doing} in another folder.")


def _not_saved(error: Exception, path: str) -> str:
    """Why the backup wasn't saved (see not_saved)."""
    if isinstance(error, backup.Problem) or not isinstance(error, OSError):
        return f"The backup wasn’t saved. {_why(error)}"
    return not_saved(error, path, "The backup", "save the backup")


def save_backup(parent: QWidget, unsaved: bool):
    """`unsaved`: there are changes that aren't in the journal yet, so they can't be in the backup."""
    folder = QStandardPaths.writableLocation(QStandardPaths.DocumentsLocation)
    path, _ = QFileDialog.getSaveFileName(
        parent, "Save a backup", f"{folder}/afterbell-journal-{date.today().isoformat()}{backup.EXTENSION}", FILES)
    if not path:
        return
    try:
        Working("Saving your backup", lambda progress: backup.save(Path(path), progress), parent).run()
    except Stopped:
        return
    except (backup.Problem, OSError, sqlite3.Error) as e:
        log_error("saving a backup")
        QMessageBox.warning(parent, "Save a backup", as_written(_not_saved(e, path)))
        return
    QMessageBox.information(
        parent, "Save a backup",
        f"Your backup is saved and checked:\n{path}\n\nIt holds your whole journal. Keep a "
        "copy somewhere else than on this PC."
        + ("\n\nThe changes you haven’t saved yet aren’t in it." if unsaved else ""))


def restore_backup(parent: QWidget | None) -> bool:
    """True when a backup was chosen and everything is ready: the app then has to restart to put it in place."""
    title = "Restore a backup"
    path, _ = QFileDialog.getOpenFileName(
        parent, title, QStandardPaths.writableLocation(QStandardPaths.DocumentsLocation), FILES_TO_OPEN)
    if not path:
        return False
    try:
        with backup.restoring():
            found = Working("Checking the backup", lambda progress: backup.check(Path(path), progress), parent).run()
            question = QMessageBox(
                QMessageBox.Question, title,
                f"This backup was made on {found.made}. It holds {_count(found.trades, 'trade')}, "
                f"{_count(found.missed_reads, 'missed read')} and {_count(found.screenshots, 'screenshot')}.\n\nIt takes "
                "the place of the whole journal you have now. A backup of that one is saved first, in the backups folder of "
                f"your data folder. Then {APP_NAME} restarts.", QMessageBox.Cancel, parent)
            yes = question.addButton("Restore and restart", QMessageBox.AcceptRole)
            question.exec()
            if question.clickedButton() is not yes:
                return False
            Working("Saving the journal you have now", backup.save_current, parent).run()
            backup.decide(found)
            return True
    except Stopped:
        pass
    except (backup.Problem, OSError, sqlite3.Error) as e:
        log_error("restoring a backup")
        QMessageBox.warning(parent, title, f"{_why(e)}\n\nThe backup wasn’t restored. Your journal is as it was.")
    return False


def _count(n: int, thing: str) -> str:
    return f"{n:,} {thing}{'s' * (n != 1)}"
