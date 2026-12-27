"""Updates in the window (update.py does the work): looking for a new version now and then, and the notice that one is
ready."""
from __future__ import annotations

import threading
from contextlib import suppress
from datetime import datetime
from http.client import HTTPException
from urllib.error import URLError

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QMainWindow, QPushButton

import update
import update_launcher as installed
import update_setup
from config import APP_NAME, UPDATE_URL, fmt_clock
from style import L, S
from widgets import Card

CHECK_HOURS = 3   # how often the app looks for a newer version
NO_UPDATES = "This copy can't update itself. Get new versions where you got this one."


class Updates(QObject):
    """Looks for a new version in the background and gets it ready. `changed`: there is something else to say."""
    changed = Signal()

    def __init__(self, window: QMainWindow, address: str = UPDATE_URL, key: bytes = update.UPDATE_PUBLIC_KEY):
        super().__init__(window)
        self.address, self.key = address, key
        self.root = update.root() if address else None
        self.status = "" if self.root else NO_UPDATES   # in plain words
        self.ready = ""      # the version that opens after a restart
        self.busy = False
        self._window = window
        self._timer = QTimer(self, interval=CHECK_HOURS * 60 * 60 * 1000)
        self._timer.timeout.connect(self.check)

    def start(self):
        update.tell_launcher(installed.OPENED)
        if self.root:
            with suppress(OSError):   # it is tried again at the next start
                if (to := update_setup.places()).root == self.root:
                    update_setup.take_new_name(to, update.HERE)
            self.check()
            self._timer.start()

    def check(self):
        if self.root and not self.busy:
            self.busy = True
            threading.Thread(target=self._check, name="update", daemon=True).start()

    def _say(self, text: str):
        self.status = text
        self.changed.emit()

    def _check(self):
        try:
            self._say("Looking for a new version…")
            with installed.alone(self.root / "update.lock"):
                self._get()
        except update.Problem as e:
            self._say(f"{e} It tries again later.")
        except BlockingIOError:
            self._say("Another Afterbell Journal window is getting the new version. It tries again later.")
        except (URLError, ConnectionError, TimeoutError, HTTPException):
            self._say("Couldn't look for a new version. Check your internet connection. It tries again later.")
        except (OSError, ValueError, KeyError) as e:   # a full disk, or files that are in use
            self._say(f"The new version couldn't be put on this PC ({e}). It tries again later.")
        finally:
            self.busy = False
            self.changed.emit()

    def _get(self):
        update.tidy(self.root)
        new = update.look(self.address, self.key)
        now = installed.current(self.root)
        if new is None:
            return self._say(f"No newer version is out yet (checked at {fmt_clock(datetime.now(), seconds=False)}).")
        if new.version == now["failed"]:
            return self._say(f"Version {new.version} didn't open on this PC. The next one is tried when it is there.")
        if new.version != now["version"]:
            self._say(f"Downloading version {new.version}…")
            update.install(new, self.address, self.root)
        self.ready = new.version

    def told(self) -> str:
        return f"Version {self.ready} is ready. It opens the next time you start {APP_NAME}." if self.ready else self.status

    def restart(self):
        """Unsaved changes are asked about first; cancelling that leaves everything open."""
        self._window._restart = True
        self._window.close()


class UpdateBar(Card):
    """Above the tabs while an update is ready. Closing it lasts until there is a newer one."""

    def __init__(self, updates: Updates, parent=None):
        super().__init__(padding=S, parent=parent)
        self.updates = updates
        self._closed = ""
        row = QHBoxLayout(self)
        row.setSpacing(L)
        self.text = QLabel(wordWrap=True)
        self.go = QPushButton("Restart to update", objectName="primary")
        self.go.clicked.connect(updates.restart)
        self.later = QPushButton("Later")
        self.later.clicked.connect(self._later)
        row.addWidget(self.text, 1)
        row.addWidget(self.go)
        row.addWidget(self.later)
        updates.changed.connect(self.refresh)
        self.refresh()

    def refresh(self):
        u = self.updates
        self.text.setText(u.told())
        self.setVisible(bool(u.ready) and u.ready != self._closed)

    def _later(self):
        self._closed = self.updates.ready
        self.refresh()


def add_updates(window: QMainWindow) -> Updates:
    """Puts the notice in the main window."""
    updates = Updates(window)
    window.centralWidget().layout().insertWidget(0, UpdateBar(updates))
    return updates
