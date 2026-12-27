"""A backup: the whole journal in one .afterbellbackup file, and putting one back. (The windows are in backup_view.py.)

The file is a plain zip that any program opens. Nothing in it is compressed (screenshots already are), so what comes out
can't be bigger than the file. manifest.json lists every other file with its size and SHA-256 sum.

The journal is never changed while it is open. A backup is unpacked and checked in a folder of its own; renaming that
folder, in one go, is what decides that it will be put back. The next start of the app then does it (finish_restore),
before anything is read: the old files are moved out, and the new ones in. Every step only moves something, and is gone
on with after an interruption, so it always ends with one whole journal: the old one or the new one.
"""
from __future__ import annotations

import hashlib
import json
import msvcrt
import os
import shutil
import sqlite3
import stat
import struct
import tempfile
import time
import zipfile
from contextlib import closing, contextmanager, suppress
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import home_zone
from app_log import log, log_error
from config import APP_VERSION, DATA_DIR, DB_PATH, SHOTS_DIR
from db import BACKUP_DIR, FILE_NAME, SCHEMA, SCHEMA_VERSION, Database

FORMAT = 1   # goes up when an older app could no longer read the file
EXTENSION = ".afterbellbackup"
OLD_EXTENSION = ".recapbackup"   # what it was called up to version 1.1.0: still opens
MANIFEST = "manifest.json"
MAX_MANIFEST = 64 * 1024 * 1024   # bytes: far more than a lifetime of screenshots
DATABASE, SHOTS = DB_PATH.name, SHOTS_DIR.name
SETTINGS = ("look.json",)   # the other settings, the time zone among them, are in the database
OLD_FILES = ("paid_reads.jsonl", "news_settings.json")   # what older versions also put in a backup: accepted, but not restored
JOURNAL = (DATABASE, *(DATABASE + end for end in ("-journal", "-wal", "-shm")), SHOTS, *SETTINGS)
CHUNK = 1024 * 1024

READY = DATA_DIR / "restore-ready"     # decided: the old journal is moved out next
MOVING = DATA_DIR / "restore-moving"   # the old journal is out: the new one is moved in
SCRATCH = "restore-scratch-"           # folders that count for nothing (yet, or any more)
LOCK = DATA_DIR / "restore.lock"       # held by the one window that is restoring

NOT_A_BACKUP = "This isn’t an Afterbell Journal backup, or it is damaged."
NEWER = "This backup was made by a newer version of Afterbell Journal. Update the app first, then restore it."
DAMAGED = ("Your journal file (journal.db) is damaged, so a backup of it couldn’t be restored later. To keep everything as "
           "it is, use Open data folder and copy that folder. Its backups folder has the journal of earlier days.")
NO_ROOM = "There isn’t enough room on your disk."
BUSY = "Another Afterbell Journal window is restoring a backup. Finish there first."
RESTORED = "Your backup is restored. The journal you had before is in the backups folder of your data folder."
NOT_WRITTEN = "The backup couldn’t be read back after it was written, so it wasn’t kept. Try saving it somewhere else."
HALF_WAY = ("Your backup is being put back, but another program is holding on to a file. Nothing is lost. Restart your PC, "
            "then open Afterbell Journal again and it carries on.")
OUTSIDE = ("This backup can’t be restored: its journal names screenshots that aren’t plain files in the journal’s own "
           "screenshots folder, which a backup made by Afterbell Journal never does. Nothing was changed.")
NOT_RESTORED = ("The backup wasn’t restored: another program, or another Afterbell Journal window, is using your journal. "
                "Nothing was changed. Close it, then restore the backup again.")


class Problem(Exception):
    """Why it can't be done, in plain words."""


def _no_progress(_done: int, _of: int):
    pass


def _copy(source, target=None) -> str:
    """Reads a whole open file, and writes it to another. Returns its SHA-256 sum."""
    total = hashlib.sha256()
    while chunk := source.read(CHUNK):
        total.update(chunk)
        if target is not None:
            target.write(chunk)
    return total.hexdigest()


# ---- saving ---------------------------------------------------------------------------------------------------

def save(target: Path, progress=_no_progress, damaged_too: bool = False):
    """Writes the journal as it is saved now to `target`: all of it, checked, or nothing. Raises Problem or OSError.
    `damaged_too`: a journal file that is damaged goes in as it is."""
    if target.resolve().is_relative_to(SHOTS_DIR.resolve()):
        raise Problem("That folder is part of the journal itself. Choose another one.")
    part = target.with_name(target.name + ".part")
    try:
        with tempfile.TemporaryDirectory(prefix="afterbell-backup-") as temp:
            files = {DATABASE: Path(temp) / DATABASE}
            _copy_database(files[DATABASE], damaged_too)
            files |= {f"{SHOTS}/{f.name}": f for f in sorted(SHOTS_DIR.glob("*")) if f.is_file()}
            files |= {name: DATA_DIR / name for name in SETTINGS if (DATA_DIR / name).exists()}
            listed = {}
            with zipfile.ZipFile(part, "w") as made:
                for n, (name, path) in enumerate(files.items()):
                    progress(n, 2 * len(files))
                    info = zipfile.ZipInfo.from_file(path, name, strict_timestamps=False)
                    with open(path, "rb") as source, made.open(info, "w") as stored:
                        sha256 = _copy(source, stored)
                    listed[name] = {"size": info.file_size, "sha256": sha256}
                made.writestr(MANIFEST, json.dumps({
                    "format": FORMAT, "app": APP_VERSION, "made": f"{datetime.now():%Y-%m-%d %H:%M}", "files": listed}))
        with open(part, "r+b") as written:
            os.fsync(written.fileno())
        try:
            _read(part, None, lambda done, of: progress(of + done, 2 * of))
        except Problem as e:
            raise Problem(NOT_WRITTEN) from e
        os.replace(part, target)
    finally:
        with suppress(OSError):
            part.unlink(missing_ok=True)


def _copy_database(target: Path, damaged_too: bool):
    try:
        with closing(sqlite3.connect(DB_PATH.resolve().as_uri() + "?mode=ro", uri=True)) as live, \
                closing(sqlite3.connect(target)) as copy:
            live.backup(copy)
            whole = _whole(copy)
    except sqlite3.DatabaseError as e:
        _check_room(e)
        whole = False
    if not whole:
        if not damaged_too:
            raise Problem(DAMAGED)
        shutil.copyfile(DB_PATH, target)


def _check_room(error: Exception):
    """A full disk says nothing about the journal itself."""
    if getattr(error, "sqlite_errorname", None) == "SQLITE_FULL":
        raise Problem(NO_ROOM) from error


def _whole(conn: sqlite3.Connection) -> bool:
    return conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]


# ---- reading --------------------------------------------------------------------------------------------------

_FILE_NAME = FILE_NAME   # a plain file name: db.py's rule, the one the journal also keeps to when it deletes a picture


# Where the journal keeps the names of its screenshots (db.py's SCHEMA). Each is only a file name in the screenshots
# folder; trade_readings.pictures holds several, with / between. The app puts the folder in front of the name, and
# a name that is a whole path of its own (C:\..., \\server\share\...) would replace the folder: refused.
PICTURE_NAMES = (("trades", "screenshot"), ("trade_images", "filename"), ("missed_read_images", "filename"),
                 ("picture_readings", "filename"))


def _plain_name(name) -> bool:
    """A screenshot's name as the journal stores it: nothing (no picture), or one file name, with no folder in it."""
    return name in (None, "") or isinstance(name, str) and bool(_FILE_NAME.fullmatch(name))


def _names_lead_elsewhere(conn: sqlite3.Connection, kinds: dict) -> bool:
    """Whether a backup's journal names any screenshot that isn't a plain file in its screenshots folder."""
    names = []
    for table, column in PICTURE_NAMES:
        if kinds.get(table) == "table":
            names += [name for name, in conn.execute(f"SELECT {column} FROM {table}")]
    if kinds.get("trade_readings") == "table":
        for pictures, in conn.execute("SELECT pictures FROM trade_readings"):
            names += pictures.split("/") if isinstance(pictures, str) else [pictures]
    return not all(map(_plain_name, names))


def _belongs(name: str) -> bool:
    """Whether a backup can hold a file of this name. It can't lead out of the folder it is unpacked in."""
    folder, slash, file = name.rpartition("/")
    return bool(_FILE_NAME.fullmatch(file)) if folder == SHOTS and slash else name in (DATABASE, *SETTINGS, *OLD_FILES)


def _read(path: Path, folder: Path | None, progress) -> str:
    """Reads a backup from start to end, unpacks it into `folder`, and returns when it was made. Raises Problem when
    anything at all isn't as it should be."""
    try:
        with zipfile.ZipFile(path) as file:
            entries = {entry.filename: entry for entry in file.infolist()}
            if entries[MANIFEST].file_size > MAX_MANIFEST or any(
                    e.compress_type != zipfile.ZIP_STORED or e.flag_bits & 1 for e in entries.values()):
                raise Problem(NOT_A_BACKUP)
            manifest = json.loads(file.read(MANIFEST).decode("utf-8"))
            if manifest["format"] > FORMAT:
                raise Problem(NEWER)
            listed, made = manifest["files"], datetime.strptime(manifest["made"], "%Y-%m-%d %H:%M")
            del entries[MANIFEST]
            if not (listed.keys() == entries.keys() and DATABASE in listed and all(map(_belongs, listed))
                    and len({name.casefold() for name in listed}) == len(file.infolist()) - 1
                    and sum(e.file_size for e in entries.values()) <= path.stat().st_size):
                raise Problem(NOT_A_BACKUP)
            for n, (name, entry) in enumerate(entries.items()):
                progress(n, len(entries))
                with file.open(entry) as stored:
                    if folder is None:
                        sha256 = _copy(stored)
                    else:
                        with open(folder / name, "xb") as out:
                            sha256 = _copy(stored, out)
                            out.flush()
                            os.fsync(out.fileno())
                if listed[name] != {"size": entry.file_size, "sha256": sha256}:
                    raise Problem(NOT_A_BACKUP)
            return f"{made.day} {made:%b %Y}"
    except (zipfile.BadZipFile, struct.error, EOFError, ArithmeticError, AttributeError, LookupError, RuntimeError,
            TypeError, ValueError) as e:   # a file that isn't what it says it is can go wrong in any of these ways
        raise Problem(NOT_A_BACKUP) from e


class _Trial(Database):
    """Opens a copy of a journal exactly as the app would, to see that it can, and reads everything in it. It changes
    nothing outside that copy, and is closed right away."""

    def __init__(self, path: Path):
        try:
            super().__init__(path)
            self.found = len(self.trades(open_too=True)), len(self.missed_reads())
            with closing(sqlite3.connect(":memory:")) as new:
                new.executescript(SCHEMA)
                tables = [name for name, in new.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
                for table in tables:
                    if missing := {r[1] for r in new.execute(f"PRAGMA table_info({table})")} - self._columns(table):
                        raise ValueError(f"{table} has no {missing}")
        finally:
            self.conn.close()

    def _use_zone(self):   # the app keeps its own time zone: the copy's is only checked
        if self.setting("time_zone") not in (None, *home_zone.choices()):
            raise ValueError("unknown time zone")

    def _daily_backup(self):   # no daily copy is made of a copy
        pass


def _look_at(database: Path, trial: Path) -> tuple[int, int]:
    """How many trades and missed reads a backup's journal has. Raises Problem when this app couldn't open it."""
    try:
        with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
            if conn.execute("PRAGMA user_version").fetchone()[0] > SCHEMA_VERSION:
                raise Problem(NEWER)
            kinds = dict(conn.execute("SELECT name, type FROM sqlite_master"))
            if not _whole(conn) or kinds.get("trades") != "table" or {"view", "trigger"} & set(kinds.values()):
                raise Problem(NOT_A_BACKUP)
            if _names_lead_elsewhere(conn, kinds):
                raise Problem(OUTSIDE)
        trial.mkdir()
        shutil.copyfile(database, trial / DATABASE)
        return _Trial(trial / DATABASE).found
    except (sqlite3.Error, ArithmeticError, LookupError, RuntimeError, TypeError, ValueError) as e:
        log_error("trying a backup")
        _check_room(e)
        raise Problem(NOT_A_BACKUP) from e


# ---- restoring ------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Checked:
    """A backup that can be restored."""
    folder: Path   # where it is unpacked
    made: str
    trades: int
    missed_reads: int
    screenshots: int


@contextmanager
def restoring(wait: int = 0):
    """Around everything below: only one window at a time (`wait`: seconds to wait for another). What is unpacked but
    not decided by the end is cleared away."""
    with open(LOCK, "w") as lock:
        while True:
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                if wait <= 0:
                    raise Problem(BUSY) from None
                time.sleep(1)
                wait -= 1
        try:
            yield
        finally:
            for folder in DATA_DIR.glob(SCRATCH + "*"):
                for path in folder.rglob("*"):
                    with suppress(OSError):
                        path.chmod(stat.S_IWRITE)   # Windows doesn't delete a picture that was added as read-only
                shutil.rmtree(folder, ignore_errors=True)


def check(path: Path, progress=_no_progress) -> Checked:
    """Unpacks a backup beside the journal and makes sure the app can open it. Raises Problem or OSError."""
    folder = _scratch()
    new = folder / "new"
    (new / SHOTS).mkdir(parents=True)
    made = _read(path, new, progress)
    trades, missed_reads = _look_at(new / DATABASE, folder / "trial")
    return Checked(folder, made, trades, missed_reads, len(list((new / SHOTS).iterdir())))


def save_current(progress=_no_progress):
    """A backup of the journal that is about to be replaced, whatever state it is in."""
    BACKUP_DIR.mkdir(exist_ok=True)
    save(BACKUP_DIR / f"before-restore-{datetime.now():%Y-%m-%d-%H%M%S}{EXTENSION}", progress, damaged_too=True)


def decide(backup: Checked):
    """Has the next start of the app put the backup in place of the journal. Only after save_current()."""
    _move(backup.folder, READY)


def finish_restore() -> str:
    """Puts a backup that was decided on in its place, however often that was interrupted. Called when the app starts,
    before anything of the journal is read. Returns what to tell the user, or ""."""
    decided = READY.exists() or MOVING.exists()
    if not decided and not any(DATA_DIR.glob(SCRATCH + "*")):
        return ""
    try:
        with restoring(wait=30 if decided else 0):
            return _put_back()
    except Problem:
        if decided:
            raise
        return ""   # another window is checking a backup right now
    except OSError as e:
        raise Problem(HALF_WAY) from e


def _put_back() -> str:
    if READY.exists():
        old = READY / "old"
        old.mkdir(exist_ok=True)
        try:
            for name in JOURNAL:
                if (DATA_DIR / name).exists():
                    _move(DATA_DIR / name, old / name)
        except OSError:
            log_error("restoring a backup")
            for path in old.iterdir():
                _move(path, DATA_DIR / path.name)
            _move(READY, _scratch())
            return NOT_RESTORED
        _move(READY, MOVING)
    if not MOVING.exists():
        return ""
    for path in (MOVING / "new").iterdir():
        target = DATA_DIR / path.name
        if path.name in OLD_FILES:
            continue
        if target.exists():   # a window that was just opening made an empty journal there
            _move(target, MOVING / f"{path.name}-{time.time_ns()}")
        _move(path, target)
    _move(MOVING, _scratch())
    log("a backup was restored")
    return RESTORED


def _scratch() -> Path:
    return DATA_DIR / f"{SCRATCH}{time.time_ns()}"


def _move(source: Path, target: Path):
    for _ in range(20):
        try:
            os.replace(source, target)
            return
        except PermissionError:   # a virus scanner holds a new file for a moment
            time.sleep(0.25)
    os.replace(source, target)
