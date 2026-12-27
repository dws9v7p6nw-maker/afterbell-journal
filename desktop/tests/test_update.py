"""Updates (update.py, update_view.py), the launcher that goes back when a new version doesn't open (update_launcher.py), and
installing and removing the app (update_setup.py).

Everything is served by a small server on this PC and installed in temp folders, with a key made up here.

Run:  python -I -B -X utf8 -m unittest discover -s tests -p "test_update.py" -v
"""
from __future__ import annotations

import atexit
import base64
import contextlib
import hashlib
import io
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
import warnings
import winreg
import zipfile
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

CODE = Path(__file__).resolve().parents[1]
if "config" not in sys.modules:
    WORK = tempfile.mkdtemp(prefix="tj-update-")
    os.environ["AFTERBELL_JOURNAL_DIR"] = WORK
    atexit.register(shutil.rmtree, WORK, True)
if str(CODE) not in sys.path:
    sys.path.insert(0, str(CODE))

import config  # noqa: E402
import trader  # noqa: E402, F401

DATA = Path(config.DATA_DIR).resolve()
assert Path(tempfile.gettempdir()).resolve() in DATA.parents, f"{DATA} is not a temp folder, refusing to run"
DATA.mkdir(parents=True, exist_ok=True)

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

APP = QApplication.instance() or QApplication(["test_update"])

import style  # noqa: E402

style.apply_theme(APP)

import db  # noqa: E402
import signed_files  # noqa: E402
import main as tj_main  # noqa: E402
import update  # noqa: E402
import update_launcher as installed  # noqa: E402
import update_setup  # noqa: E402
from db import Database, MissedRead  # noqa: E402

SEED = b"a key that only these tests know"
_HASH = hashlib.sha512(SEED).digest()
_SECRET = int.from_bytes(_HASH[:32], "little") & (1 << 254) - 8 | 1 << 254


def _bytes(point) -> bytes:
    x, y, z, _t = point
    inverse = pow(z, -1, signed_files.P)
    return (y * inverse % signed_files.P | (x * inverse % signed_files.P & 1) << 255).to_bytes(32, "little")


KEY = _bytes(signed_files._times(_SECRET, signed_files.BASE))


def sign(told, signed_as: bytes = update.SIGNED_AS) -> bytes:
    payload = json.dumps(told).encode()
    message = signed_as + payload
    r = int.from_bytes(hashlib.sha512(_HASH[32:] + message).digest(), "little") % signed_files.ORDER
    start = _bytes(signed_files._times(r, signed_files.BASE))
    k = int.from_bytes(hashlib.sha512(start + KEY + message).digest(), "little")
    signature = start + ((r + k * _SECRET) % signed_files.ORDER).to_bytes(32, "little")
    signature = base64.b64encode(signature).decode()
    return json.dumps({"payload": base64.b64encode(payload).decode(), update.SIGNATURE: signature}).encode()


def zipped(files: dict[str, str]) -> bytes:
    made = io.BytesIO()
    with zipfile.ZipFile(made, "w") as z:
        for name, text in files.items():
            z.writestr(name, text)
    return made.getvalue()


def described(name: str, data: bytes) -> dict:
    return {"name": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def build_json(version: str, runtime: str) -> str:
    return json.dumps({"version": version, "runtime": runtime})


class Case(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix="tj-update-"))
        self.addCleanup(self.clean)

    def clean(self):
        end = time.monotonic() + 10
        while self.folder.exists() and time.monotonic() < end:   # an app that was started in it may still be closing
            shutil.rmtree(self.folder, ignore_errors=True)
            time.sleep(0.05)

    def patch(self, *args, **kwargs):
        patcher = mock.patch.object(*args, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def copy(self, version: str = config.APP_VERSION, runtime: str = "aaaaaaaa") -> Path:
        """An installed copy, as far as the updater can tell."""
        root = self.folder / "installed"
        (root / "app" / version).mkdir(parents=True)
        (root / "app" / version / "build.json").write_text(build_json(version, runtime))
        (root / "runtime" / runtime).mkdir(parents=True)
        installed.set_current(root, version)
        return root


class SignedFile(Case):
    TOLD = {"version": "1.2.3", "runtime": "0123abcd", "app": described("app.zip", b"a"),
            "libraries": described("runtime.zip", b"b")}

    def test_right(self):
        new = update.read(sign(self.TOLD), KEY)
        self.assertEqual((new.version, new.runtime, new.app.name, new.libraries.size), ("1.2.3", "0123abcd", "app.zip", 1))

    def test_another_key_or_another_kind_of_file(self):
        self.assertIsNone(update.read(sign(self.TOLD)))
        self.assertIsNone(update.read(sign(self.TOLD, b"something-else-v1\n"), KEY))

    def test_everything_in_it_has_to_be_right(self):
        package = self.TOLD["app"]
        for change in ({"version": "1.2"}, {"version": "../1.2.3"}, {"version": 1}, {"runtime": ".."}, {"app": None},
                       {"app": package | {"name": "../app.zip"}}, {"app": package | {"name": "https://x.com/app.zip"}},
                       {"app": package | {"size": 0}}, {"app": package | {"size": True}},
                       {"app": package | {"size": update.MAX_PACKAGE + 1}}, {"app": package | {"sha256": "x"}},
                       {"libraries": package | {"more": 1}}):
            self.assertIsNone(update.read(sign(self.TOLD | change), KEY), change)
        for text in (b"", b"{}", b"[]", b"\xff", b"null"):
            self.assertIsNone(update.read(text, KEY), text)


class Server(Case):
    def setUp(self):
        super().setUp()
        self.files: dict[str, bytes] = {}
        self.asked: list[tuple[str, dict]] = []
        case = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                case.asked.append((self.path, dict(self.headers)))
                data = case.files.get(self.path[1:])
                self.send_response(404 if data is None else 302 if data.startswith(b"http") else 200)
                if data and data.startswith(b"http"):
                    self.send_header("Location", data.decode())
                self.end_headers()
                self.wfile.write(data or b"")

            def log_message(self, *_args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.address = f"http://127.0.0.1:{server.server_port}/"

    def release(self, version: str = "9.0.0", runtime: str = "aaaaaaaa", app: bytes | None = None) -> update.Update:
        app = app or zipped({"build.json": build_json(version, runtime), "__main__.py": ""})
        libraries = zipped({"python.txt": "Python"})
        self.files |= {"app.zip": app, "runtime.zip": libraries}
        self.files["update.json"] = sign({"version": version, "runtime": runtime, "app": described("app.zip", app),
                                          "libraries": described("runtime.zip", libraries)})
        return update.newest(self.address, KEY)


class Downloading(Server):
    def test_only_a_newer_version_counts(self):
        for version, newer in (("0.9.9", False), (config.APP_VERSION, False), ("1.10.0", True)):
            self.release(version)
            self.assertIs(update.look(self.address, KEY) is not None, newer, version)

    def test_the_request_says_nothing_about_who_asks(self):
        self.release()
        path, headers = self.asked[0]
        self.assertEqual(path, "/update.json")
        self.assertEqual(headers.pop("User-Agent"), "AfterbellJournal")
        self.assertEqual(set(headers), {"Host", "Accept-Encoding", "Connection"})

    def test_a_file_that_isnt_right(self):
        for data in (b"<html>", b" " * (signed_files.MAX_SIZE + 1)):
            self.files["update.json"] = data
            with self.assertRaises(update.Problem):
                update.newest(self.address, KEY)

    def test_passed_on_to_github_only(self):
        passed_on = update._Redirects()
        for url, allowed in (("https://release-assets.githubusercontent.com/x", True), ("https://github.com/x", True),
                             ("http://github.com/x", False), ("https://githubusercontent.com.x.com/", False),
                             ("https://notgithub.com/", False)):
            request = passed_on.redirect_request(update.urllib.request.Request(self.address), None, 302, "", {}, url)
            self.assertIs(request is not None, allowed, url)
        self.files["update.json"] = self.address.encode() + b"elsewhere"
        with self.assertRaises(OSError):
            update.newest(self.address, KEY)
        self.assertEqual(len(self.asked), 1)

    def test_only_the_app_when_the_runtime_is_here(self):
        root, new = self.copy(), self.release()
        update.install(new, self.address, root)
        self.assertEqual([path for path, _ in self.asked], ["/update.json", "/app.zip"])
        self.assertEqual(installed.current(root), {"version": "9.0.0", "previous": config.APP_VERSION, "failed": ""})
        self.assertFalse((root / "download").exists())

    def test_the_runtime_too_when_it_is_new(self):
        root, new = self.copy(), self.release(runtime="bbbbbbbb")
        update.install(new, self.address, root)
        self.assertEqual((root / "runtime" / "bbbbbbbb" / "python.txt").read_text(), "Python")
        self.assertEqual(installed.runtime_of(root, "9.0.0"), "bbbbbbbb")

    def test_after_an_interruption(self):
        root, new = self.copy(), self.release()
        (root / "download").mkdir()
        (root / "download" / "app.zip").write_bytes(b"half")
        (root / "app" / "9.0.0.part").mkdir()
        (root / "app" / "9.0.0.part" / "old.py").write_text("half")
        update.install(new, self.address, root)
        self.assertEqual({p.name for p in (root / "app" / "9.0.0").iterdir()}, {"build.json", "__main__.py"})

    def test_a_bad_download_changes_nothing(self):
        root, new = self.copy(), self.release()
        good = self.files["app.zip"]
        damaged = bytearray(good)
        damaged[40] ^= 1
        for data in (bytes(damaged), good[:-1], good + b"x", b""):
            self.files["app.zip"] = data
            with self.assertRaises(update.Problem):
                update.install(new, self.address, root)
        del self.files["app.zip"]
        with self.assertRaises(OSError):
            update.install(new, self.address, root)
        for data in (b"not a zip", zipped({"x": "y"}), zipped({"build.json": build_json("9.0.0", "cccccccc")})):
            with self.assertRaises((update.Problem, OSError)):
                update.install(self.release(app=data), self.address, root)
        self.assertEqual(installed.current(root)["version"], config.APP_VERSION)
        self.assertFalse((root / "download").exists())

    def test_tidying(self):
        root = self.copy("1.0.2", "bbbbbbbb")
        for version, runtime in (("1.0.0", "aaaaaaaa"), ("1.0.1", "bbbbbbbb")):
            (root / "app" / version).mkdir()
            (root / "app" / version / "build.json").write_text(build_json(version, runtime))
            (root / "runtime" / runtime).mkdir(exist_ok=True)
        installed.set_current(root, "1.0.2", previous="1.0.1")
        update.tidy(root)
        self.assertEqual([p.name for p in (root / "app").iterdir()], ["1.0.1", "1.0.2"])
        self.assertEqual([p.name for p in (root / "runtime").iterdir()], ["bbbbbbbb"])

    def test_a_folder_in_use_stays_whole(self):
        root = self.copy()
        folder = root / "runtime" / "aaaaaaaa"
        (folder / "a.txt").write_text("a")
        with open(folder / "b.txt", "w"):
            self.assertFalse(installed.remove(folder))
        self.assertTrue((folder / "a.txt").exists())
        self.assertTrue(installed.remove(folder))


class Launcher(Case):
    OPENS = f"print({installed.OPENED!r})"

    def setUp(self):
        super().setUp()
        self.patch(installed, "PYTHONW", sys.executable)
        self.enterContext(warnings.catch_warnings())
        warnings.simplefilter("ignore", ResourceWarning)   # the launcher leaves the app running: that is what it is for
        self.said: list[str] = []
        self.journal = self.folder / "journal" / "journal.db"
        self.journal.parent.mkdir()
        environment = mock.patch.dict(os.environ, {"AFTERBELL_JOURNAL_DIR": str(self.journal.parent)})
        environment.start()
        self.addCleanup(environment.stop)
        self.write("CREATE TABLE t (x)", "INSERT INTO t VALUES ('mine')", "PRAGMA user_version = 17")

    def write(self, *commands: str):
        with contextlib.closing(sqlite3.connect(self.journal)) as conn:
            for command in commands:
                conn.execute(command)
            conn.commit()

    def read(self) -> tuple[int, list]:
        with contextlib.closing(sqlite3.connect(self.journal)) as conn:
            return conn.execute("PRAGMA user_version").fetchone()[0], [x for x, in conn.execute("SELECT x FROM t")]

    def add(self, root: Path, version: str, code: str, opened: bool = False):
        folder = root / "app" / version
        folder.mkdir(exist_ok=True)
        (folder / "build.json").write_text(build_json(version, "aaaaaaaa"))
        (folder / "__main__.py").write_text(f"open('ran', 'w').close()\n{code}")
        if opened:
            (folder / "opened").touch()

    def run_it(self, root: Path, **more) -> int:
        return installed.run(root, say=self.said.append, **more)

    def updated(self, code: str) -> Path:
        root = self.copy("1.0.0")
        self.add(root, "1.0.0", self.OPENS, opened=True)
        self.add(root, "1.0.1", code)
        installed.set_current(root, "1.0.1", previous="1.0.0")
        return root

    def test_the_journal_is_where_the_app_has_it(self):
        with mock.patch.dict(os.environ, {"AFTERBELL_JOURNAL_DIR": str(config.DATA_DIR)}):
            self.assertEqual(installed.journal(), config.DB_PATH)

    def test_a_journal_made_under_the_old_name_stays_where_it_is(self):
        new, old = self.folder / "AfterbellJournal", self.folder / "RecapJournal"
        with mock.patch.dict(os.environ, {"APPDATA": str(self.folder)}):
            for name in ("AFTERBELL_JOURNAL_DIR", "RECAP_JOURNAL_DIR"):
                os.environ.pop(name, None)
            self.assertEqual(installed.data_folder(), new)   # a new user
            old.mkdir()
            (old / "journal.db").write_bytes(b"trades")
            self.assertEqual(installed.data_folder(), old)
            new.mkdir()   # an empty folder doesn't hide it
            self.assertEqual(installed.data_folder(), old)
            (new / "journal.db").write_bytes(b"trades")
            self.assertEqual(installed.data_folder(), new)
            os.environ["RECAP_JOURNAL_DIR"] = str(self.folder / "own")
            self.assertEqual(installed.data_folder(), self.folder / "own")

    def test_a_new_version_opens(self):
        root = self.updated(self.OPENS)
        self.assertEqual(self.run_it(root), 0)
        self.assertTrue((root / "app" / "1.0.1" / "opened").exists())
        self.assertEqual((installed.current(root)["version"], self.said), ("1.0.1", []))

    def test_a_new_version_that_breaks(self):
        breaks = (f"import sqlite3\nc = sqlite3.connect({str(self.journal)!r})\nc.execute('PRAGMA user_version = 18')\n"
                  "c.execute('DELETE FROM t')\nc.commit()\nc.close()\nraise ValueError('a mistake')")
        root = self.updated(breaks)
        self.assertEqual(self.run_it(root), 0)
        self.assertEqual(installed.current(root), {"version": "1.0.0", "previous": "", "failed": "1.0.1"})
        self.assertTrue((root / "app" / "1.0.0" / "ran").exists())
        self.assertEqual(self.read(), (17, ["mine"]))
        self.assertEqual(len(self.said), 1)
        self.assertIn("back on version 1.0.0", self.said[0])
        self.assertIn("a mistake", (root / "didnt-open.txt").read_text())

    def test_a_new_version_that_is_damaged(self):
        root = self.updated(self.OPENS)
        (root / "app" / "1.0.1" / "build.json").unlink()
        self.assertEqual(self.run_it(root), 0)
        self.assertEqual(installed.current(root)["version"], "1.0.0")

    def test_what_is_written_stays_when_the_layout_is_the_same(self):
        root = self.updated(f"import sqlite3\nc = sqlite3.connect({str(self.journal)!r})\n"
                            "c.execute(\"INSERT INTO t VALUES ('more')\")\nc.commit()\nraise SystemExit(5)")
        self.run_it(root)
        self.assertEqual(self.read(), (17, ["mine", "more"]))

    def test_a_new_version_that_hangs(self):
        root, asked = self.updated("import time\ntime.sleep(60)"), []
        self.run_it(root, ask=asked.append, patience=3)
        self.assertEqual(len(asked), 1)
        self.assertEqual(installed.current(root)["version"], "1.0.0")

    def test_it_waits_while_the_journal_cant_be_copied(self):
        root = self.updated(self.OPENS)
        (self.journal.parent / "restore-ready").mkdir()
        self.assertEqual(self.run_it(root), 0)
        self.assertFalse((root / "app" / "1.0.1" / "ran").exists())
        self.assertIn("a backup is being restored", self.said[0])
        self.assertEqual(installed.current(root)["version"], "1.0.1")
        (self.journal.parent / "restore-ready").rmdir()
        self.run_it(root)
        self.assertTrue((root / "app" / "1.0.1" / "ran").exists())

    def test_interrupted_while_a_new_version_changes_the_journal(self):
        """The PC is switched off then, and the new version doesn't open the next time either."""
        root = self.updated("raise SystemExit(5)")
        installed.keep_journal("1.0.1")
        self.write("PRAGMA user_version = 18", "DELETE FROM t")
        self.run_it(root)
        self.assertEqual((installed.current(root)["version"], self.read()), ("1.0.0", (17, ["mine"])))

    def test_interrupted_while_going_back(self):
        root = self.updated(f"import sqlite3\nc = sqlite3.connect({str(self.journal)!r})\nc.execute('PRAGMA user_version = 18')\n"
                            "c.execute('DELETE FROM t')\nc.commit()\nc.close()\nraise SystemExit(5)")
        with mock.patch.object(installed, "give_back", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.run_it(root)
        self.run_it(root)
        self.assertEqual((installed.current(root)["version"], self.read()), ("1.0.0", (17, ["mine"])))

    def test_an_old_copy_of_the_journal_is_never_put_back(self):
        root = self.updated(self.OPENS)
        self.run_it(root)
        self.write("PRAGMA user_version = 18", "INSERT INTO t VALUES ('later')")
        self.add(root, "1.0.2", f"import sqlite3\nc = sqlite3.connect({str(self.journal)!r})\n"
                                "c.execute('PRAGMA user_version = 19')\nc.commit()\nc.close()\nraise SystemExit(5)")
        installed.set_current(root, "1.0.2", previous="1.0.1")
        self.run_it(root)
        self.assertEqual(self.read(), (18, ["mine", "later"]))

    def test_a_double_click_too_many_while_a_new_version_opens(self):
        root = self.updated(f"import time\ntime.sleep(1)\n{self.OPENS}")
        copy = installed._copy

        def slowly(source, target):   # a big journal
            copy(source, target)
            with open(target, "rb"):
                time.sleep(0.5)

        def click(n):
            time.sleep(0.2 * n)
            return self.run_it(root)
        self.patch(installed, "_copy", side_effect=slowly)
        with ThreadPoolExecutor(3) as pool:
            self.assertEqual(list(pool.map(click, range(3))), [0, 0, 0])
        self.assertEqual(self.said, [])
        self.assertFalse((root / "app" / "1.0.0" / "ran").exists())

    def test_a_new_version_that_only_got_as_far_as_restoring_a_backup(self):
        """It couldn't open the journal, so it isn't a version that opens here: the one before is tried."""
        root = self.updated(f"print({installed.NO_WINDOW!r})")
        self.assertEqual((self.run_it(root), self.said), (0, []))
        self.assertFalse((root / "app" / "1.0.1" / "opened").exists())

    def test_no_room_to_write_anything_down(self):
        root = self.updated("raise SystemExit(5)")
        for name in ("didnt-open.txt", "current.tmp"):
            (root / name).mkdir()   # so it can't be written
        self.assertEqual(self.run_it(root), 0)
        self.assertTrue((root / "app" / "1.0.0" / "ran").exists())

    def test_nothing_to_go_back_to(self):
        root = self.copy("1.0.0")
        self.add(root, "1.0.0", "import nothing_like_this", opened=True)
        self.assertEqual(self.run_it(root), 1)
        self.assertIn("couldn't open", self.said[0])
        self.said.clear()
        self.add(root, "1.0.0", "raise SystemExit(1)")   # the app has said why itself
        self.assertEqual(self.run_it(root), 1)
        self.assertEqual(self.said, [])


class Setup(Case):
    REGISTRY = r"Software\AfterbellJournalTests"

    def setUp(self):
        super().setUp()
        self.files = self.folder / "files"
        (self.files / "launcher").mkdir(parents=True)
        (self.files / "launcher" / "update_launcher.py").write_text("x")
        self.patch(update_setup, "HERE", self.files / "launcher")
        self.registry = rf"{self.REGISTRY}-{os.getpid()}"
        self.to = update_setup.Places(self.folder / "Afterbell Journal", (self.folder / "Desk" / "Afterbell Journal.lnk",),
                                      self.registry)
        self.addCleanup(self.remove_key)

    def remove_key(self):
        with contextlib.suppress(FileNotFoundError):
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, self.registry)

    def under_the_old_name(self) -> update_setup.Places:
        """Installs 1.0.0 as it was when the app had another name; returns the places as they are now."""
        desk, old_key = self.folder / "Desk", self.registry + "-old"
        old = update_setup.Places(self.folder / "Recap Journal", (desk / "Recap Journal.lnk", desk / "Start.lnk"), old_key)
        self.packages("1.0.0")
        update_setup.install(self.files, old, say=lambda _text: None)
        (desk / "Start.lnk").unlink()   # the user removed this one

        def remove():
            with contextlib.suppress(FileNotFoundError):
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, old_key)
        self.addCleanup(remove)
        return update_setup.Places(old.root, (desk / "Afterbell Journal.lnk", desk / "Start new.lnk"), self.registry,
                                   old.shortcuts, old_key)

    def assert_new_name(self, to: update_setup.Places, shortcuts: list[str]):
        self.assertEqual(sorted(p.name for p in to.shortcuts[0].parent.iterdir()), shortcuts)
        self.assertIn(str(to.root / "launcher").encode("utf-16-le"), to.shortcuts[0].read_bytes())
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, to.registry) as key:
            self.assertEqual(winreg.QueryValueEx(key, "DisplayName")[0], "Afterbell Journal")
            self.assertEqual(winreg.QueryValueEx(key, "InstallLocation")[0], str(to.root))
        with self.assertRaises(FileNotFoundError):
            winreg.OpenKey(winreg.HKEY_CURRENT_USER, to.old_registry)

    def test_an_update_gives_an_old_install_the_new_name(self):
        to = self.under_the_old_name()
        app = self.folder / "new app"
        app.mkdir()
        for name in ("update_launcher.py", "update_setup.py"):
            (app / name).write_text(f"new {name}")
        update_setup.take_new_name(to, app)
        self.assert_new_name(to, ["Afterbell Journal.lnk"])
        self.assertEqual((to.root / "launcher" / "update_setup.py").read_text(), "new update_setup.py")
        self.assertEqual(installed.current(to.root)["version"], "1.0.0")
        to.shortcuts[0].unlink()
        update_setup.take_new_name(to, app)   # done once: a shortcut that the user removes stays away
        self.assertFalse(to.shortcuts[0].exists())

    def test_the_installer_goes_over_an_old_install(self):
        to = self.under_the_old_name()
        self.packages("1.2.0")
        update_setup.install(self.files, to, say=lambda _text: None)
        self.assert_new_name(to, ["Afterbell Journal.lnk", "Start new.lnk"])
        self.assertEqual(installed.current(to.root), {"version": "1.2.0", "previous": "1.0.0", "failed": ""})
        update_setup.uninstall(to)
        self.assertEqual(list(to.shortcuts[0].parent.iterdir()), [])

    def test_which_folder_it_is_installed_in(self):
        programs = self.folder / "Programs"
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": str(self.folder)}):
            self.assertEqual(update_setup.places().root, programs / "Afterbell Journal")
            for name in ("Recap Journal", "Afterbell Journal"):   # an old install; then a new one as well
                (programs / name).mkdir(parents=True)
                (programs / name / "current.json").write_text("{}")
                self.assertEqual(update_setup.places().root, programs / name)

    def packages(self, version: str):
        for old in self.files.glob("*.zip"):
            old.unlink()
        (self.files / f"app-{version}.zip").write_bytes(zipped({"build.json": build_json(version, "aaaaaaaa")}))
        (self.files / "runtime-aaaaaaaa.zip").write_bytes(zipped({"python.txt": "Python"}))

    def install(self, version: str) -> str:
        self.packages(version)
        return update_setup.install(self.files, self.to, say=lambda _text: None)

    def test_installing_updating_and_removing(self):
        self.assertEqual(self.install("1.0.0"), "1.0.0")
        self.assertEqual(installed.current(self.to.root), {"version": "1.0.0", "previous": "", "failed": ""})
        link = self.to.shortcuts[0].read_bytes()
        for text in ("pythonw.exe", "update_launcher.py", "AfterbellJournal.App"):
            self.assertIn(text.encode("utf-16-le"), link)
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, self.registry) as key:
            self.assertEqual(winreg.QueryValueEx(key, "DisplayName")[0], "Afterbell Journal")
            self.assertTrue(winreg.QueryValueEx(key, "UninstallString")[0].endswith('update_setup.py" remove'))
        self.install("1.0.0")   # a repair
        self.assertEqual(installed.current(self.to.root)["previous"], "")
        self.install("1.0.1")
        self.assertEqual(installed.current(self.to.root), {"version": "1.0.1", "previous": "1.0.0", "failed": ""})
        with self.assertRaisesRegex(update_setup.Problem, "newer"):
            self.install("1.0.0")

        update_setup.uninstall(self.to)
        self.assertEqual([p.name for p in self.to.root.iterdir()], ["launcher"])
        self.assertFalse(self.to.shortcuts[0].exists())
        with self.assertRaises(FileNotFoundError):
            winreg.OpenKey(winreg.HKEY_CURRENT_USER, self.registry)
        (self.to.root / "mine.txt").write_text("the user's own file")
        update_setup.remove_launcher(self.to.root)
        end = time.monotonic() + 20
        while (self.to.root / "launcher").exists() and time.monotonic() < end:
            time.sleep(0.1)
        self.assertEqual([p.name for p in self.to.root.iterdir()], ["mine.txt"])

    def test_while_the_app_is_open(self):
        self.install("1.0.0")
        with open(self.to.root / "app" / "1.0.0" / "build.json"):
            for work in (lambda: self.install("1.0.0"), lambda: update_setup.uninstall(self.to)):
                with self.assertRaisesRegex(update_setup.Problem, "Close Afterbell Journal"):
                    work()
        self.assertTrue(self.to.shortcuts[0].exists())
        self.assertEqual(installed.runtime_of(self.to.root, "1.0.0"), "aaaaaaaa")

    def test_a_download_that_isnt_whole(self):
        self.packages("1.0.0")
        (self.files / "app-1.0.0.zip").write_bytes(b"half")
        with self.assertRaisesRegex(update_setup.Problem, "damaged"):
            update_setup.install(self.files, self.to, say=lambda _text: None)
        (self.files / "app-1.0.0.zip").unlink()
        with self.assertRaisesRegex(update_setup.Problem, "missing"):
            update_setup.install(self.files, self.to, say=lambda _text: None)
        self.assertFalse((self.to.root / "current.json").exists())

    def run_installer(self):
        """main() as a double-click runs it (pythonw: no console), with Windows' boxes and the app's start recorded."""
        self.patch(update_setup, "places", return_value=self.to)
        boxes = []
        self.patch(update_setup, "_working_box", side_effect=lambda: boxes.append("working"))
        self.patch(update_setup, "_close_working_box", side_effect=lambda: boxes.append("closed"))
        self.patch(installed, "say", side_effect=lambda text: boxes.append(("say", text)))
        started = self.patch(update_setup.subprocess, "Popen")
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed), contextlib.redirect_stderr(printed):
            code = update_setup.main(remove=False)
        self.assertEqual(printed.getvalue(), "", "it has no console, so nothing may go there")
        return code, boxes, started, (self.to.root / "install.log").read_text("utf-8")

    def test_installing_without_a_console(self):
        self.packages("1.0.0")
        code, boxes, started, log = self.run_installer()
        self.assertEqual((code, boxes), (0, ["working", "closed"]))
        (program, script), = [c.args[0] for c in started.call_args_list]
        self.assertEqual((program.name, script.name), ("pythonw.exe", "update_launcher.py"))   # the app opens windowless
        self.assertIn("Copying the files", log)
        self.assertIn("Version 1.0.0 is installed", log)

    def test_a_problem_is_said_in_a_box_and_written_down(self):
        self.packages("1.0.0")
        (self.files / "app-1.0.0.zip").write_bytes(b"half")
        code, boxes, started, log = self.run_installer()
        self.assertEqual(code, 1)
        self.assertEqual(boxes[:2], ["working", "closed"])
        self.assertIn("damaged", boxes[2][1])
        self.assertIn("damaged", log)
        started.assert_not_called()

    def test_the_download_hands_over_to_the_windowless_installer(self):
        sys.path.insert(0, str(CODE.parent / "tools"))
        self.addCleanup(sys.path.remove, str(CODE.parent / "tools"))
        import build_release
        starter = build_release.STARTER
        self.assertIn(r'start "" "%FILES%\launcher\pythonw.exe" "%FILES%\launcher\update_setup.py"', starter)
        self.assertNotIn(r"launcher\python.exe", starter)
        self.assertLess(starter.index("start "), starter.index("pause"))   # pause is only for a zip that wasn't unpacked


class TheJournal(Case):
    def open(self) -> Database:
        opened = Database(self.folder / "journal.db")
        self.addCleanup(opened.close)
        return opened

    def test_a_journal_from_a_newer_version_is_left_alone(self):
        journal = self.open()
        journal.conn.execute(f"PRAGMA user_version = {db.SCHEMA_VERSION + 1}")
        journal.close()
        before = journal.path.read_bytes()
        with self.assertRaisesRegex(RuntimeError, "newer version"):
            self.open()
        self.assertEqual(journal.path.read_bytes(), before)

    def test_a_journal_made_by_a_different_app_is_left_alone(self):
        with contextlib.closing(sqlite3.connect(self.folder / "journal.db")) as other, other:
            other.execute("CREATE TABLE trades (id INTEGER PRIMARY KEY)")
            other.execute("PRAGMA user_version = 16")
        before = (self.folder / "journal.db").read_bytes()
        with self.assertRaisesRegex(RuntimeError, "different app"):
            self.open()
        self.assertEqual((self.folder / "journal.db").read_bytes(), before)

    def test_it_is_copied_before_its_layout_changes(self):
        journal = self.open()
        journal.save_missed_read(MissedRead(read_date="2026-11-03"))
        journal.close()
        later = db.SCHEMA_VERSION + 1   # a layout after this one
        with mock.patch.object(db, "SCHEMA_VERSION", later), \
                mock.patch.object(db, "MIGRATIONS", {later: ("ALTER TABLE trades ADD COLUMN later TEXT",)}):
            journal = self.open()
        self.assertEqual(journal.conn.execute("PRAGMA user_version").fetchone()[0], later)
        self.assertIn("later", journal._columns("trades"))
        self.assertTrue((self.folder / f"journal.backup-v{db.SCHEMA_VERSION}.db").exists())

    # ---- an update never damages a journal: a checked copy first, then all of the change or none of it ----

    def filled(self) -> dict[str, int]:
        """A journal with trades, their screenshots and a missed read in it; what each table holds."""
        journal = self.open()
        for n in range(5):
            journal.save_trade(db.Trade(symbol="MNQ", trade_date=f"2026-12-0{n + 1}", trade_time="09:30", outcome="win",
                                        amount=100.0 + n, images=[db.TradeImage(f"shot-{n}-a.png"), db.TradeImage(f"shot-{n}-b.png")]))
        journal.save_missed_read(MissedRead(read_date="2026-11-03"))
        counts = journal._row_counts()
        journal.close()
        self.assertEqual((counts["trades"], counts["trade_images"]), (5, 10))
        return counts

    def upgraded(self, steps: tuple[str, ...], drops: tuple[str, ...] = ()):
        later = db.SCHEMA_VERSION + 1   # a layout after this one
        with mock.patch.object(db, "SCHEMA_VERSION", later), mock.patch.object(db, "MIGRATIONS", {later: steps}), \
                mock.patch.object(db, "MIGRATION_DROPS", {later: drops} if drops else {}):
            return self.open()

    def refused(self, steps: tuple[str, ...], reason: str):
        """The update's steps are refused: the journal is exactly as it was, and a checked copy of it is kept."""
        path = self.folder / "journal.db"
        before = path.read_bytes()
        with mock.patch.object(db, "log_error"), self.assertRaisesRegex(RuntimeError, reason):
            self.upgraded(steps)
        self.assertEqual(path.read_bytes(), before)
        with contextlib.closing(sqlite3.connect(self.folder / f"journal.backup-v{db.SCHEMA_VERSION}.db")) as copy:
            self.assertEqual(copy.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(copy.execute("SELECT COUNT(*) FROM trade_images").fetchone()[0], 10)

    def test_a_step_that_loses_rows_changes_nothing(self):
        self.filled()
        self.refused(("DELETE FROM trade_images WHERE filename LIKE '%-b.png'",), "trade_images table had 5 rows instead of 10")

    def test_a_step_that_leaves_rows_pointing_at_nothing_changes_nothing(self):
        self.filled()
        self.refused(("DELETE FROM trades WHERE trade_date > '2026-12-03'",), "pointed at rows that weren't there")

    def test_a_step_that_fails_half_way_changes_nothing(self):
        self.filled()
        self.refused(("ALTER TABLE trades ADD COLUMN later TEXT", "UPDATE no_such_table SET x = 1"), "no such table")

    def test_a_step_that_drops_a_table_changes_nothing_unless_it_says_so(self):
        self.filled()
        self.refused(("DROP TABLE missed_reads",), "missed_reads table was gone")
        journal = self.upgraded(("DROP TABLE missed_read_images", "DROP TABLE missed_reads"),
                                drops=("missed_reads", "missed_read_images"))
        self.assertEqual(journal.conn.execute("PRAGMA user_version").fetchone()[0], db.SCHEMA_VERSION + 1)

    def test_a_step_that_rebuilds_a_table_keeps_the_rows_that_point_at_it(self):
        counts = self.filled()
        with contextlib.closing(sqlite3.connect(self.folder / "journal.db")) as raw:
            made = raw.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'trades'").fetchone()[0]
        rebuilt = made.replace("CREATE TABLE trades", "CREATE TABLE trades_new", 1)
        self.assertNotEqual(rebuilt, made)
        # SQLite's own way to change a table. With foreign keys on, dropping trades would also delete every screenshot.
        journal = self.upgraded((rebuilt, "INSERT INTO trades_new SELECT * FROM trades", "DROP TABLE trades",
                                 "ALTER TABLE trades_new RENAME TO trades"))
        self.assertEqual(journal._row_counts(), counts)
        self.assertEqual(len(journal.trades()[0].images), 2)
        self.assertEqual(journal.conn.execute("PRAGMA foreign_keys").fetchone()[0], 1)   # on again afterwards

    def test_a_new_index_can_use_a_column_its_step_adds(self):
        self.filled()
        with mock.patch.object(db, "SCHEMA", db.SCHEMA + "CREATE INDEX IF NOT EXISTS idx_trades_later ON trades (later);"):
            journal = self.upgraded(("ALTER TABLE trades ADD COLUMN later TEXT",))
        self.assertIn("later", journal._columns("trades"))
        self.assertEqual(len(journal.trades()), 5)

    def test_no_room_for_the_copy_changes_nothing(self):
        self.filled()
        path = self.folder / "journal.db"
        before = path.read_bytes()
        with mock.patch.object(db.Database, "backup_to", side_effect=OSError(28, "No space left on device")), \
                mock.patch.object(db, "log_error"), self.assertRaisesRegex(RuntimeError, "copy couldn't be made"):
            self.upgraded(("ALTER TABLE trades ADD COLUMN later TEXT",))
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(sorted(p.name for p in self.folder.glob("journal.backup*")), [])

    def test_a_copy_that_doesnt_come_out_the_same_changes_nothing(self):
        self.filled()
        path = self.folder / "journal.db"
        before = path.read_bytes()

        def short_copy(journal, target):
            with contextlib.closing(sqlite3.connect(target)) as copy, copy:
                journal.conn.backup(copy)
                copy.execute("DELETE FROM trade_images")
        with mock.patch.object(db.Database, "backup_to", short_copy), mock.patch.object(db, "log_error"), \
                self.assertRaisesRegex(RuntimeError, "didn't come out the same"):
            self.upgraded(("ALTER TABLE trades ADD COLUMN later TEXT",))
        self.assertEqual(path.read_bytes(), before)

    def test_a_refused_update_opens_fine_in_the_version_before(self):
        counts = self.filled()
        with mock.patch.object(db, "log_error"), self.assertRaises(RuntimeError):
            self.upgraded(("DELETE FROM trade_images",))
        self.assertEqual(self.open()._row_counts(), counts)


class Window(Server):
    def setUp(self):
        super().setUp()

    def build(self, address: str) -> tj_main.MainWindow:
        with mock.patch.object(tj_main, "Database", lambda: Database(self.folder / "window.db")):
            win = tj_main.MainWindow()
        self.addCleanup(self.close, win)
        if address:
            win.updates.address, win.updates.key, win.updates.root = address, KEY, self.copy()
        win.setAttribute(Qt.WA_DontShowOnScreen)
        win.show()
        self.ready_bar = win.centralWidget().layout().itemAt(0).widget()
        return win

    @staticmethod
    def close(win):
        win.journal.editor.dirty = False
        win.close()
        win.db.close()
        win.deleteLater()
        APP.processEvents()

    def check(self, win):
        win.updates.check()
        end = time.monotonic() + 10
        while win.updates.busy and time.monotonic() < end:
            APP.processEvents()
            time.sleep(0.01)
        APP.processEvents()

    def test_a_copy_without_updates_says_so(self):
        win = self.build("")
        win.updates.start()
        self.assertFalse(win.updates.busy)
        self.assertIn("can't update itself", win.updates.told())
        self.assertFalse(self.ready_bar.isVisible())

    def test_ready_then_restart(self):
        win = self.build(self.address)
        self.release(config.APP_VERSION)
        self.check(win)
        self.assertIn("No newer version", win.updates.told())
        self.assertFalse(self.ready_bar.isVisible())
        self.release()
        self.check(win)
        self.assertTrue(self.ready_bar.isVisible())
        self.assertIn("9.0.0 is ready", self.ready_bar.text.text())
        self.files.clear()
        self.check(win)   # no connection later on: it is still ready
        self.assertIn("9.0.0 is ready", self.ready_bar.text.text())

        win.journal.editor.notes.setPlainText("not saved yet")
        self.assertTrue(win.journal.editor.dirty)
        with mock.patch.object(QMessageBox, "exec", return_value=QMessageBox.Cancel), \
                mock.patch.object(QMessageBox, "question", return_value=QMessageBox.Cancel), \
                mock.patch.object(QMessageBox, "warning", return_value=QMessageBox.Cancel):
            self.ready_bar.go.click()
        self.assertTrue(win.isVisible())
        self.assertFalse(win._restart)
        self.assertEqual(win.journal.editor.notes.toPlainText(), "not saved yet")
        win.journal.editor.dirty = False
        self.ready_bar.go.click()
        self.assertFalse(win.isVisible())
        self.assertTrue(win._restart)

    def test_later(self):
        win = self.build(self.address)
        self.release()
        self.check(win)
        self.ready_bar.later.click()
        self.assertFalse(self.ready_bar.isVisible())
        self.check(win)
        self.assertFalse(self.ready_bar.isVisible())

    def test_two_windows_at_once(self):
        """Both look for an update the moment they open."""
        win = self.build(self.address)
        self.release()
        with installed.alone(win.updates.root / "update.lock"), mock.patch.object(update, "install") as install:
            self.check(win)
        install.assert_not_called()
        self.assertIn("Another", win.updates.told())
        self.check(win)
        self.assertEqual(win.updates.ready, "9.0.0")

    def test_a_version_that_didnt_open(self):
        win = self.build(self.address)
        self.release()
        installed.set_current(win.updates.root, config.APP_VERSION, failed="9.0.0")
        self.check(win)
        self.assertEqual(win.updates.ready, "")
        self.assertIn("didn't open", win.updates.told())
        self.release("9.0.1")
        self.check(win)   # the one after it is tried
        self.assertEqual(win.updates.ready, "9.0.1")


if __name__ == "__main__":
    unittest.main()
