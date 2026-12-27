"""A journal is open in one window at a time: two would save over each other's changes, and neither would say so."""
from __future__ import annotations

import ctypes
import msvcrt
import os
import time
from ctypes import wintypes

from config import APP_NAME, DATA_DIR

LOCK = DATA_DIR / "open.lock"   # held by the app while it is open; its process number is in it
PATIENCE = 30                   # seconds, for an app that is still opening or closing

_held: int | None = None


def take() -> bool:
    """Called when the app starts. False: the journal is open already, and that window is in front now."""
    end = time.monotonic() + PATIENCE
    while not _lock():
        if _show():
            return False
        if time.monotonic() > end:
            return True   # it hangs without a window: that mustn't keep anyone out of their journal
        time.sleep(0.2)
    return True


def let_go():
    """The journal is closed, and the app is about to start again."""
    global _held
    if _held is not None:
        os.close(_held)
        _held = None


def _lock() -> bool:
    global _held
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        file = os.open(LOCK, os.O_RDWR | os.O_CREAT)
    except OSError:
        return True   # the data folder can't be written to: opening the journal says so
    try:
        msvcrt.locking(file, msvcrt.LK_NBLCK, 1)
    except OSError:
        os.close(file)
        return False
    os.lseek(file, 1, os.SEEK_SET)   # the first byte is the one that is locked
    os.write(file, b"%10d" % os.getpid())
    _held = file
    return True


def _show() -> bool:
    """Puts the open app in front, with whatever it is asking. False when it has no window (yet, or any more)."""
    file = os.open(LOCK, os.O_RDONLY)
    try:
        os.lseek(file, 1, os.SEEK_SET)
        owner = int(os.read(file, 10) or 0)
    finally:
        os.close(file)
    user32, found = ctypes.windll.user32, []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def look(window, _):
        process, title = wintypes.DWORD(), ctypes.create_unicode_buffer(len(APP_NAME) + 2)
        user32.GetWindowThreadProcessId(wintypes.HWND(window), ctypes.byref(process))
        user32.GetWindowTextW(wintypes.HWND(window), title, len(title))
        if process.value == owner and title.value == APP_NAME and user32.IsWindowVisible(wintypes.HWND(window)):
            found.append(window)
        return True

    user32.EnumWindows(look, 0)
    if not found:
        return False
    window = wintypes.HWND(found[-1])   # the lowest: what it asks is above it
    if user32.IsIconic(window):
        user32.ShowWindow(window, 9)   # SW_RESTORE
    user32.SetForegroundWindow(wintypes.HWND(user32.GetLastActivePopup(window)))
    return True
