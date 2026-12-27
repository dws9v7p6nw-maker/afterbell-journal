"""The app's log, afterbell-journal.log in the data folder: every error, and what each screenshot found and did. The app has no
console, so this is where a problem shows up. It stays on this PC: nothing is ever sent.

It can hold prices and names. Lines that start with ERROR, QT, CRASH or START never do: they are put together here from
the names and line numbers of code alone, and only they go into a report for the developer (help_view.py). The lines that
belong to an entry are indented, so nothing in one can pass for a line of its own.
"""
from __future__ import annotations

import ctypes
import faulthandler
import os
import re
import sys
import threading
import traceback
from collections import Counter
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import qInstallMessageHandler

from config import APP_NAME, APP_VERSION, DATA_DIR

LOG_PATH = DATA_DIR / "afterbell-journal.log"
OLD_LOG_PATH = DATA_DIR / "afterbell-journal.old.log"
MAX_SIZE = 400_000       # bytes; then it becomes the old log, and the one before that goes
REPEATS = 20             # an error in something drawn again and again can't push everything else out
FRAMES, CAUSES = 12, 5   # how many places of an error its line names, and how many errors that led to it

_lock = threading.RLock()   # Python can tidy up, and find an error in that, in the middle of writing one
_times: Counter[str] = Counter()


def log(message: str):
    try:
        with _lock:
            LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
            if LOG_PATH.exists() and LOG_PATH.stat().st_size > MAX_SIZE:
                try:
                    os.replace(LOG_PATH, OLD_LOG_PATH)
                except OSError:
                    pass   # another program is reading it: next time
            with open(LOG_PATH, "a", encoding="utf-8", errors="backslashreplace") as f:
                f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S}  " + "\n    ".join(message.splitlines()) + "\n")
    except OSError:
        pass  # logging must never break what is being logged


def log_error(where: str):
    """The error being dealt with right now."""
    record(sys.exc_info()[1], f"in {where}")


def record(error: BaseException, where: str = ""):
    _add(f"ERROR {_code_only(error)}", f"{where}\n" + "".join(traceback.format_exception(error)))


def _add(line: str, details: str):
    _times[line] += 1
    if _times[line] <= REPEATS:
        log(f"{line}\n{details}")


def _code_only(error: BaseException | None) -> str:
    """What went wrong and where in the code, without the message: that can hold a path or something you typed."""
    told = []
    while error is not None and len(told) < CAUSES:
        number = next((n for name in ("sqlite_errorname", "winerror", "errno") if (n := getattr(error, name, None))), None)
        frames = [(Path(f.f_code.co_filename).name, line, f.f_code.co_name) for f, line in
                  traceback.walk_tb(error.__traceback__)]
        told.append(_words(type(error).__name__, *([number] if isinstance(number, (int, str)) else []),
                           *_places(frames[::-1])))
        error = error.__cause__ or error.__context__
    return " < ".join(told)


def _places(frames) -> list[str]:
    return [f"{file}:{line}:{function}" for file, line, function in frames[:FRAMES]]


def _words(*words) -> str:
    return " ".join(re.sub(r"[^\w.:<>]", "_", str(word)) for word in words)


_SAFE = re.compile(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d  (START|ERROR|QT|CRASH)( [\w.:<>]+)*")


def safe_lines(last: int) -> list[str]:
    """The newest lines that say nothing about you or your trades, oldest first."""
    found = []
    for path in (OLD_LOG_PATH, LOG_PATH):
        try:
            found += filter(_SAFE.fullmatch, path.read_text(encoding="utf-8", errors="replace").splitlines())
        except FileNotFoundError:
            pass
    return found[-last:]


# ---- what nothing else deals with ----------------------------------------------------------------------------

_running: Path | None = None   # there while the app runs, so one that is left over tells of a crash
_dump = None                   # the same file: where Python writes what it was doing when the app dies


def start() -> bool:
    """Called before anything else is loaded. From here on every error is recorded, whichever thread it is in, and so are
    Qt's warnings and what was going on in a crash. Returns whether the app crashed the last time."""
    global _running, _dump
    sys.excepthook = _could_not_start
    threading.excepthook = sys.unraisablehook = _in_background
    crashed = _crashes()
    log(f"START {APP_VERSION}")
    _running = DATA_DIR / f"running-{os.getpid()}.txt"
    try:
        _dump = open(_running, "w", encoding="utf-8")
        faulthandler.enable(_dump)
    except OSError:
        _running = None   # the data folder can't be written to: opening the journal says so
    qInstallMessageHandler(_from_qt)
    return crashed


def stop():
    """The app is closing as it should."""
    global _running, _dump
    qInstallMessageHandler(None)
    if _running is None:
        return
    faulthandler.disable()
    _dump.close()
    try:
        _running.unlink()
    except OSError:
        pass
    _running = _dump = None


def _could_not_start(kind, error, trace):
    """Something went wrong before there is a window to say it in."""
    record(error, "while starting")
    if sys.stderr is not None:   # the launcher reads it, and says so (update_launcher.py)
        sys.__excepthook__(kind, error, trace)
    else:
        ctypes.windll.user32.MessageBoxW(None, f"{APP_NAME} couldn’t start.\n\n{error or kind.__name__}\n\n"
                                               f"Details are in {LOG_PATH}", APP_NAME, 0x10)
    stop()


def _in_background(e):
    """In a thread, or in something Python was cleaning up."""
    if e.exc_value is not None:
        record(e.exc_value, "in the background")


def _from_qt(kind, _context, message: str):
    name = kind.name.removeprefix("Qt").removesuffix("Msg")
    if name in ("Debug", "Info"):
        return
    _add(_words("QT", name, *re.findall(r"^Q\w+::\w+", message)), message)


def _crashes() -> bool:
    """Records the crashes nobody has been told about yet, and whether there were any."""
    found = False
    for path in DATA_DIR.glob("running-*.txt"):
        try:
            dump = path.read_text(encoding="utf-8", errors="replace")
            path.unlink()   # Windows refuses while that one is still running
        except OSError:
            continue
        found = True
        # Windows tells Python about errors that were then dealt with as well: the last one is the one that counts.
        last = re.split(r"(?=Windows fatal exception: |Fatal Python error: )", dump)[-1]
        what = re.match(r"[\w ]+: ([\w ]+)", last)
        here = last.partition("Current thread")[2].partition("\n\n")[0]
        frames = re.findall(r'File "(?:.*[\\/])?([^"\\/]+)", line (\d+) in (\S+)', here)
        _add(_words("CRASH", what[1] if what else "unknown", *_places(frames)), last[:20_000])
    return found
