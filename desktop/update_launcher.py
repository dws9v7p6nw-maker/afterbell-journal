"""Opens the installed app, and goes back to the version before when a new one doesn't open.

How an installed copy is laid out:
  launcher/      a small Python of its own, this file and update_setup.py. The shortcuts start this; updates never change it
  runtime/<id>/  Python and the libraries
  app/<version>/ the app's own files; build.json says which runtime they need, "opened" that the version has opened here
  current.json   which version opens

Only Python's own library is used here: the app's files are what may be broken.
"""
from __future__ import annotations

import ctypes
import json
import msvcrt
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import zipfile
from contextlib import closing, contextmanager, suppress
from pathlib import Path

NAME = "Afterbell Journal"
OLD_NAME = "Recap Journal"        # up to version 1.1.0
# These two can't change: the launcher of a copy that was installed under the old name waits for them.
OPENED = "recap-journal-opened"   # what the app prints once its window is up
NO_WINDOW = "recap-journal-restarting"   # or when it needs none: it restarts to restore a backup, or it is open already
PATIENCE = 120                    # seconds, before asking whether to go on waiting
PYTHONW = "pythonw.exe"


# ---- the installed files (the installer and the updater use these too) -------------------------------------------

def number(version: str) -> tuple[int, ...]:
    """"1.10.0" -> (1, 10, 0), so that versions compare as numbers."""
    return tuple(int(n) for n in version.split("."))


def current(root: Path) -> dict:
    """current.json: "version" is the one that opens, "previous" the one to go back to, "failed" one that didn't open."""
    return json.loads((root / "current.json").read_text("utf-8"))


def set_current(root: Path, version: str, previous: str = "", failed: str = ""):
    """All of it changes at once, or nothing does."""
    tmp = root / "current.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"version": version, "previous": previous, "failed": failed}, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, root / "current.json")


def runtime_of(root: Path, version: str) -> str:
    return json.loads((root / "app" / version / "build.json").read_text("utf-8"))["runtime"]


def move(source: Path, target: Path):
    """A virus scanner can hold new files for a moment, so it is tried for a few seconds."""
    for wait in (.2, .5, 1, 2, 0):
        try:
            return source.rename(target)
        except PermissionError:
            if not wait:
                raise
            time.sleep(wait)


@contextmanager
def alone(lock: Path):
    """One program at a time. Another one waits for ten seconds, and then gets a BlockingIOError."""
    with open(lock, "w") as held:
        try:
            msvcrt.locking(held.fileno(), msvcrt.LK_LOCK, 1)
        except OSError as e:
            raise BlockingIOError(f"{lock.name} is in use") from e
        yield


def remove(folder: Path) -> bool:
    """Deletes a folder, unless something in it is in use (then nothing in it is touched)."""
    old = folder.with_name(folder.name + ".old")
    shutil.rmtree(old, ignore_errors=True)
    if folder.exists():
        try:
            folder.rename(old)
        except OSError:
            return False
        shutil.rmtree(old, ignore_errors=True)
    return True


def swap_in(part: Path, target: Path):
    """Puts a finished folder in its place, instead of the one that may be there. Raises PermissionError when that is in use."""
    if not remove(target):
        raise PermissionError(f"{target.name} is in use")
    move(part, target)


def unpack(package: Path, target: Path):
    """`target` is only there once everything is in it. Raises OSError or zipfile.BadZipFile."""
    part = target.with_name(target.name + ".part")
    if part.exists():   # an unpacking that was interrupted
        shutil.rmtree(part)
    with zipfile.ZipFile(package) as files:
        files.extractall(part)
    swap_in(part, target)


# ---- the journal, while a new version opens for the first time ----------------------------------------------------

def data_folder() -> Path:
    """Where the journal is. One that was made under the app's old name stays where it is, so nothing has to be moved."""
    if chosen := os.environ.get("AFTERBELL_JOURNAL_DIR") or os.environ.get("RECAP_JOURNAL_DIR"):
        return Path(chosen)
    base = Path(os.environ.get("APPDATA", Path.home()))
    new, old = base / "AfterbellJournal", base / "RecapJournal"
    return old if old.is_dir() and not (new / "journal.db").exists() else new


def journal() -> Path:
    """The same place as DB_PATH in config.py."""
    return data_folder() / "journal.db"


def _copy(source: Path, target: Path):
    with closing(sqlite3.connect(source)) as a, closing(sqlite3.connect(target)) as b:
        a.backup(b)


def _layout(path: Path) -> int:
    with closing(sqlite3.connect(path)) as db:
        return db.execute("PRAGMA user_version").fetchone()[0]


def keep_journal(version: str) -> Path | None:
    """A copy of the journal as it is before this new version sees it. Raises OSError or sqlite3.Error."""
    path = journal()
    if not path.exists():
        return None
    if any(path.parent.glob("restore-[mr]*")):   # backup.py: the next start puts another journal there
        raise OSError("a backup is being restored")
    kept = path.with_name(f"journal.before-{version}.db")
    if not kept.exists() or _layout(kept) >= _layout(path):   # else it was interrupted after it had changed the journal
        part = kept.with_suffix(".part")
        part.unlink(missing_ok=True)
        _copy(path, part)
        os.replace(part, kept)
    return kept


def give_back(kept: Path | None):
    """The new version may have changed the journal in a way the one before can't read. It never had a window, so nothing
    was written in it since. What it made of the journal is kept beside it."""
    path = journal()
    if kept is not None and _layout(path) != _layout(kept):
        _copy(path, path.with_name("journal.after-failed-update.db"))
        _copy(kept, path)


# ---- opening ----------------------------------------------------------------------------------------------------

def _box(text: str, kind: int) -> int:
    return ctypes.windll.user32.MessageBoxW(None, text, NAME, kind | 0x10000)   # in front


def say(text: str):
    _box(text, 0x30)


def ask(text: str) -> bool:
    return _box(text, 0x24) == 6


def start(root: Path, version: str, ask, patience: float) -> tuple[bool, int, bytes]:
    """Starts a version and waits until its window is up. Gives (whether it is, its exit code, what it told)."""
    folder = root / "app" / version
    try:
        program = root / "runtime" / runtime_of(root, version) / PYTHONW
        app = subprocess.Popen([program, folder], cwd=folder, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT)
    except (OSError, ValueError, KeyError) as e:
        return False, 1, str(e).encode()
    ctypes.windll.user32.AllowSetForegroundWindow(app.pid)
    up, told = threading.Event(), []

    def listen():
        for line in app.stdout:
            told.append(line)
            if line.strip() in (OPENED.encode(), NO_WINDOW.encode()):
                return up.set()

    listener = threading.Thread(target=listen, daemon=True)
    listener.start()
    while listener.join(patience) or listener.is_alive():
        if not ask(f"{NAME} is taking a long time to open.\n\nKeep waiting?"):
            app.kill()
            listener.join()
    app.stdout.close()
    return (True, 0, told[-1].strip()) if up.is_set() else (False, app.wait(), b"".join(told))


def _new(root: Path) -> bool:
    """Whether the version that opens has never opened here."""
    now = current(root)
    return bool(now["previous"]) and not (root / "app" / now["version"] / "opened").exists()


def run(root: Path, say=say, ask=ask, patience: float = PATIENCE) -> int:
    if not _new(root):
        return _run(root, say, ask, patience)
    try:
        with alone(root / "opening.lock"):
            return _run(root, say, ask, patience)
    except BlockingIOError:
        return 0   # a double click too many: the new version is still opening


def _run(root: Path, say, ask, patience: float) -> int:
    now = current(root)
    version, previous = now["version"], now["previous"]
    kept, new = None, _new(root)
    if new:
        try:
            kept = keep_journal(version)
        except (OSError, sqlite3.Error) as e:   # no room for the copy, say
            say(f"Version {version} of {NAME} opens another time, because your journal couldn't be copied first ({e}).\n\n"
                f"Version {previous} opens now.")
            version, new = previous, False
    opened, code, told = start(root, version, ask, patience)
    if opened:
        if told == OPENED.encode():
            with suppress(OSError):
                (root / "app" / version / "opened").touch()
            with suppress(OSError):
                if kept is not None:
                    os.replace(kept, kept.with_name("journal.before-update.db"))
        return 0
    log = root / "didnt-open.txt"
    with suppress(OSError):   # a full disk is no reason not to go back
        log.write_bytes(f"{version}, exit code {code}\r\n".encode() + told)
    if new:
        try:
            give_back(kept)
            journal_is = "Your journal is as it was."
        except (OSError, sqlite3.Error) as e:
            journal_is = f"Your journal as it was before the update is in {kept} ({e})."
        with suppress(OSError):   # after the journal: the version before may not be able to read what the new one made
            set_current(root, previous, failed=version)
        say(f"Version {version} of {NAME} didn't open on this PC, so you are back on version {previous}.\n\n"
            f"{journal_is} Details are in {log}")
        opened, code, told = start(root, previous, ask, patience)
    if not opened and (told or code != 1):   # else the app has said why itself
        say(f"{NAME} couldn't open. Your journal is safe.\n\nRestart your PC and try again. If it still doesn't open, install "
            f"{NAME} again: that keeps your journal.\n\nDetails are in {log}")
    return 0 if opened else 1


if __name__ == "__main__":
    try:
        sys.exit(run(Path(__file__).resolve().parents[1]))
    except Exception as e:   # there is no console to show it
        say(f"{NAME} couldn't open. Your journal is safe.\n\nInstall {NAME} again: that keeps your journal.\n\n{e!r}")
        sys.exit(1)
