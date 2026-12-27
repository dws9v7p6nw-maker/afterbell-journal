"""Backups (backup.py, backup_view.py): what is in one, what is refused, and that putting one back always ends with one
whole journal, wherever it is interrupted.

The data folder is a fresh temp folder that is emptied for every test.

Run:  python -I -B -X utf8 -m unittest discover -s tests -p "test_backup.py" -v
"""
from __future__ import annotations

import atexit
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import zipfile
from contextlib import closing
from pathlib import Path
from unittest import mock

CODE = Path(__file__).resolve().parents[1]
if "config" not in sys.modules:
    WORK = tempfile.mkdtemp(prefix="tj-backup-")
    os.environ["AFTERBELL_JOURNAL_DIR"] = WORK
    atexit.register(shutil.rmtree, WORK, True)
if str(CODE) not in sys.path:
    sys.path.insert(0, str(CODE))

import config  # noqa: E402
import trader  # noqa: E402, F401

DATA = Path(config.DATA_DIR).resolve()
assert Path(tempfile.gettempdir()).resolve() in DATA.parents, f"{DATA} is not a temp folder, refusing to run"

from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox  # noqa: E402

APP = QApplication.instance() or QApplication(["test_backup"])

import backup  # noqa: E402
import backup_view  # noqa: E402
import home_zone  # noqa: E402
import main  # noqa: E402
import setup_view  # noqa: E402
from db import Database, MissedRead, Trade, TradeExit, TradeImage  # noqa: E402
from questions import Question  # noqa: E402


class Killed(BaseException):
    """The PC loses power here."""


def rows(path: Path) -> dict:
    """Every row of every table."""
    with closing(sqlite3.connect(path)) as conn:
        tables = [name for name, in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")]
        return {"version": conn.execute("PRAGMA user_version").fetchone(),
                **{t: conn.execute(f"SELECT rowid, * FROM {t} ORDER BY rowid").fetchall() for t in tables}}


def journal() -> tuple:
    """Everything that belongs to the journal, as it is on the disk."""
    files = [DATA / name for name in backup.SETTINGS] + sorted(config.SHOTS_DIR.glob("*"))
    return rows(config.DB_PATH), {f.name: f.read_bytes() for f in files if f.exists()}


class Case(unittest.TestCase):
    def setUp(self):
        self.out = Path(tempfile.mkdtemp(prefix="tj-backups-"))
        self.addCleanup(shutil.rmtree, self.out, True)
        self.addCleanup(home_zone.use, "Australia/Sydney")
        self.clean()

    @staticmethod
    def clean():
        shutil.rmtree(DATA, ignore_errors=True)
        assert not DATA.exists()
        DATA.mkdir(parents=True)

    def patch(self, *args, **kwargs):
        patcher = mock.patch.object(*args, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def fill(self, name="Mine", shots=3):
        """A journal with something in as many tables as can be, and everything around it that isn't the journal."""
        db = Database()
        db.set_zone("Europe/Berlin")
        db.add_strategy(name)
        db.save_question(Question("Patient?", "yesno"))
        names = [db.new_screenshot_name() for _ in range(shots)]
        for n, file in enumerate(names):
            (config.SHOTS_DIR / file).write_bytes(os.urandom(50_000) + file.encode() * n)
        for day in range(1, 6):
            db.save_trade(Trade(trade_date=f"2026-11-0{day}", symbol="MNQ", strategy=name, amount=day, notes=f"{name} 📈 {day}",
                                images=[TradeImage(f, "15m") for f in names], tag_ids={1, 2},
                                exits=[TradeExit("partial", 1.5, 1, 10.0), TradeExit("runner", 2.5, 1, 20.0)]))
        db.save_missed_read(MissedRead(symbol="BTC", notes=name, images=names[:1]))
        db.close()
        for file, text in (("look.json", '{"look": "classic"}'), ("news_settings.json", f'{{"currencies": ["{name}"]}}'),
                           ("old_cache.json", "cache"), ("news_cache.json", "cache"), ("other-program.bin", "secret"),
                           ("afterbell-journal.log", "log"), ("paid_reads.jsonl", '{"trade_id": 3, "cost": 0.04}')):
            (DATA / file).write_text(text, encoding="utf-8")
        return journal()

    def saved(self, name="a") -> Path:
        path = self.out / (name + backup.EXTENSION)
        backup.save(path)
        return path

    @staticmethod
    def restore(path: Path) -> str:
        with backup.restoring():
            found = backup.check(path)
            backup.save_current()
            backup.decide(found)
        return backup.finish_restore()

    def assertTidy(self):
        self.assertEqual([p.name for p in DATA.glob("restore-*")], [])


class RoundTrip(Case):
    def test_every_row_and_every_screenshot_on_a_clean_data_folder(self):
        before = self.fill()
        self.assertGreater(sum(map(bool, before[0].values())), 12)
        path = self.saved()
        self.clean()
        Database().close()   # a new journal
        self.assertEqual(self.restore(path), backup.RESTORED)
        self.assertEqual(journal(), before)
        self.assertTidy()
        db = Database()   # and the app opens it, on its own time zone
        self.assertEqual((len(db.trades()), home_zone.name()), (5, "Europe/Berlin"))
        db.close()

    def test_what_is_in_it(self):
        self.fill()
        with zipfile.ZipFile(self.saved()) as file:
            names = set(file.namelist())
            manifest = json.loads(file.read("manifest.json"))
            self.assertEqual({n for n in names if "/" not in n},
                             {"manifest.json", "journal.db", "look.json"})
            self.assertEqual(sum(n.startswith("screenshots/") for n in names), 3)
            self.assertEqual(manifest["format"], 1)
            self.assertEqual(manifest["files"], {n: {"size": len(file.read(n)), "sha256": hashlib.sha256(
                file.read(n)).hexdigest()} for n in names - {"manifest.json"}})

    def test_the_journal_that_was_there_is_kept_and_can_be_restored(self):
        self.fill("Old")
        old = self.saved("old")
        self.clean()
        before = self.fill("New", shots=2)
        self.restore(old)
        self.assertNotEqual(journal(), before)
        kept, = (DATA / "backups").glob("before-restore-*.afterbellbackup")
        self.restore(kept)
        self.assertEqual(journal(), before)

    def test_what_is_not_the_journal_stays(self):
        self.fill()
        path = self.saved()
        self.restore(path)
        self.assertEqual([(DATA / f).read_text() for f in ("old_cache.json", "other-program.bin", "paid_reads.jsonl")],
                         ["cache", "secret", '{"trade_id": 3, "cost": 0.04}'])

    def test_a_backup_from_an_older_version_with_files_no_longer_used_restores_without_them(self):
        self.fill()
        with mock.patch.object(backup, "SETTINGS", (*backup.SETTINGS, *backup.OLD_FILES)):   # as older versions saved it
            path = self.saved()
        with zipfile.ZipFile(path) as file:
            self.assertLessEqual({"paid_reads.jsonl", "news_settings.json"}, set(file.namelist()))
        self.clean()
        Database().close()
        self.assertEqual(self.restore(path), backup.RESTORED)
        self.assertFalse((DATA / "paid_reads.jsonl").exists() or (DATA / "news_settings.json").exists())
        self.assertTidy()

    def test_pictures_that_cannot_be_changed(self):
        """A picture that was read-only when it was added still is."""
        self.fill()
        path = self.saved()
        for shot in config.SHOTS_DIR.iterdir():
            shot.chmod(0o444)
        self.restore(path)
        self.assertTidy()

    def test_a_setting_the_backup_does_not_have_is_back_to_normal(self):
        Database().close()
        path = self.saved()
        self.clean()
        self.fill()
        self.restore(path)
        self.assertFalse((DATA / "look.json").exists())

    def test_while_the_journal_is_open(self):
        self.fill()
        db = Database()
        self.addCleanup(db.close)
        path = self.saved()
        with zipfile.ZipFile(path) as file:
            file.extract("journal.db", self.out)
        self.assertEqual(rows(self.out / "journal.db"), rows(config.DB_PATH))

    def test_the_app_puts_it_in_place_before_it_reads_anything(self):
        before = self.fill()
        path = self.saved()
        self.clean()
        Database().close()
        with backup.restoring():
            found = backup.check(path)
            backup.save_current()
            backup.decide(found)
        (DATA / "running-1.txt").touch()   # and the last time it crashed
        start = ("import runpy, sys, config\n"
                 "from PySide6.QtWidgets import QApplication, QMessageBox\n"
                 "QMessageBox.information = lambda *a: print(a[2])\n"
                 "def run():\n"
                 "    for _ in range(20): QApplication.processEvents()\n"
                 "    window = next(w for w in QApplication.topLevelWidgets() if hasattr(w, 'statusBar'))\n"
                 "    import style; print(style.LOOK, 'close properly last time' in window.statusBar().currentMessage())\n"
                 "    QApplication.instance().aboutToQuit.emit(); return 0\n"
                 "QApplication.exec = staticmethod(run)\n"
                 "runpy.run_path(sys.argv[1], run_name='__main__')\n")
        done = subprocess.run([sys.executable, "-B", "-X", "utf8", "-c", start, str(CODE / "main.py")], cwd=CODE, text=True,
                              encoding="utf-8", capture_output=True, env={**os.environ, "AFTERBELL_JOURNAL_DIR": str(DATA)})
        self.assertEqual((done.returncode, done.stdout.splitlines()[-2:]), (0, [backup.RESTORED, "classic True"]), done.stderr)
        self.assertEqual(journal()[1], before[1])
        self.assertEqual(rows(config.DB_PATH)["trades"], before[0]["trades"])
        self.assertEqual(list(DATA.glob("running-*")), [])


class Interrupted(Case):
    """At any moment: the next start has the old journal or the new one, whole."""

    def test_while_saving(self):
        self.fill()
        path = self.saved()
        good = path.read_bytes()

        def killed_at(n):
            def progress(done, _of):
                if done == n:
                    raise Killed
            return progress
        for n in range(10):   # 5 files: written, then read back
            with self.assertRaises(Killed):
                backup.save(path, killed_at(n))
            self.assertEqual(path.read_bytes(), good)
        with self.patch(backup.os, "replace", side_effect=OSError(28, "No space left on device")), self.assertRaises(OSError):
            backup.save(path)
        self.assertEqual([p.name for p in self.out.iterdir()], [path.name])

    def test_before_it_is_decided(self):
        self.fill("Backup")
        path = self.saved()
        self.clean()
        before = self.fill("Now")
        with self.assertRaises(Killed), backup.restoring():
            backup.check(path, mock.Mock(side_effect=[None, None, Killed]))
        left = backup._scratch()   # what a power cut would leave
        left.mkdir()
        self.assertEqual(backup.finish_restore(), "")
        self.assertEqual(journal(), before)
        self.assertTidy()

    def test_at_every_step_of_putting_it_back(self):
        self.fill("Backup")
        new = journal()
        path = self.saved()
        steps = 0
        while True:
            steps += 1
            self.clean()
            self.fill("Now")
            (DATA / "journal.db-journal").write_bytes(b"")   # what a crash can leave beside the old journal
            with backup.restoring():
                found = backup.check(path)
                backup.save_current()
                backup.decide(found)
            real, calls = os.replace, []

            def replace(source, target):
                calls.append(source)
                if len(calls) == steps:
                    raise Killed
                real(source, target)
            with mock.patch.object(backup.os, "replace", replace):
                try:
                    backup.finish_restore()
                    break   # it wasn't interrupted any more: every step has been tried
                except Killed:
                    pass
            self.assertEqual(backup.finish_restore(), backup.RESTORED)
            self.assertEqual(journal(), new, f"interrupted at {calls[-1]}")
            self.assertFalse((DATA / "journal.db-journal").exists())
            self.assertTidy()
        self.assertGreater(steps, 8)

    def test_another_window_has_the_journal_open(self):
        self.fill("Backup")
        path = self.saved()
        self.clean()
        self.fill("Now")
        db = Database()
        before = journal()
        self.patch(backup.time, "sleep")
        self.assertEqual(self.restore(path), backup.NOT_RESTORED)
        db.close()
        self.assertEqual(journal(), before)
        self.assertEqual(backup.finish_restore(), "")   # it isn't tried again later
        self.assertTidy()

    def test_a_screenshot_is_held_by_another_program(self):
        self.fill("Backup")
        path = self.saved()
        self.clean()
        before = self.fill("Now")
        self.patch(backup.time, "sleep")
        with open(next(config.SHOTS_DIR.iterdir()), "rb"):
            self.assertEqual(self.restore(path), backup.NOT_RESTORED)
        self.assertEqual(journal(), before)

    def test_a_file_is_held_half_way(self):
        self.fill()
        path = self.saved()
        new = journal()
        real = os.replace

        def replace(source, target):
            if Path(target) == config.SHOTS_DIR and backup.MOVING in Path(source).parents:
                raise PermissionError(13, "in use")
            real(source, target)
        self.patch(backup.time, "sleep")
        with mock.patch.object(backup.os, "replace", replace), self.assertRaisesRegex(backup.Problem, "carries on"):
            self.restore(path)
        config.SHOTS_DIR.mkdir()   # something opened a journal all the same
        self.assertEqual(backup.finish_restore(), backup.RESTORED)
        self.assertEqual(journal(), new)

    def test_one_window_at_a_time(self):
        self.fill()
        with backup.restoring():
            backup._scratch().mkdir()
            with self.assertRaisesRegex(backup.Problem, "Another"), backup.restoring():
                pass
            self.assertEqual(backup.finish_restore(), "")   # another window that starts leaves it alone
            self.assertEqual(len(list(DATA.glob("restore-scratch-*"))), 1)
        self.assertTidy()


class Refused(Case):
    def setUp(self):
        super().setUp()
        self.before = self.fill()
        self.path = self.saved()
        with zipfile.ZipFile(self.path) as file:
            self.files = {n: file.read(n) for n in file.namelist() if n != "manifest.json"}

    def made(self, holds: dict | None = None, how=zipfile.ZIP_STORED, **about) -> Path:
        files = self.files if holds is None else holds
        path = self.out / "made.afterbellbackup"
        manifest = {"format": 1, "app": "1.0.0", "made": "2026-12-05 10:00", "files": {
            n: {"size": len(b), "sha256": hashlib.sha256(b).hexdigest()} for n, b in files.items()}, **about}
        with zipfile.ZipFile(path, "w", how) as file:
            for name, data in files.items():
                file.writestr(zipfile.ZipInfo(name) if how == zipfile.ZIP_STORED else name, data)
            file.writestr(zipfile.ZipInfo("manifest.json"), json.dumps(manifest))
        return path

    def database(self, sql: str) -> dict:
        path = self.out / "changed.db"
        path.write_bytes(self.files["journal.db"])
        with closing(sqlite3.connect(path)) as conn, conn:
            conn.executescript(sql)
        return {**self.files, "journal.db": path.read_bytes()}

    def refused(self, path: Path, why: str = backup.NOT_A_BACKUP):
        with backup.restoring(), self.assertRaises((backup.Problem, OSError)) as e:
            backup.check(path)
        if isinstance(e.exception, backup.Problem):
            self.assertEqual(str(e.exception), why)
        self.assertEqual(journal(), self.before)
        self.assertTidy()
        self.assertEqual([p for p in DATA.parent.glob("evil*")] + list(DATA.glob("evil*")), [])

    def test_one_made_here_is_fine(self):   # so the others are refused for their own reason
        with backup.restoring():
            found = backup.check(self.made())
        self.assertEqual((found.made, found.trades, found.missed_reads, found.screenshots), ("5 Dec 2026", 5, 1, 3))

    def test_damaged_anywhere(self):
        good = self.path.read_bytes()
        bad = self.out / "bad.afterbellbackup"
        for n in range(0, len(good), len(good) // 60):
            bad.write_bytes(good[:n] + bytes([good[n] ^ 0x55]) + good[n + 1:])
            with self.subTest(byte=n):
                try:
                    with backup.restoring():
                        found = backup.check(bad)
                        self.assertEqual(rows(found.folder / "new" / "journal.db"), self.before[0])   # a date, say
                except (backup.Problem, OSError):
                    pass
        for n in (0, 10, len(good) // 2, len(good) - 1):
            bad.write_bytes(good[:n])
            self.refused(bad)

    def test_not_a_backup(self):
        for data in (b"", b"hello", b"PK\5\6" + bytes(18)):
            other = self.out / "other.afterbellbackup"
            other.write_bytes(data)
            self.refused(other)
        self.refused(self.made({}))
        for about in ({"files": []}, {"files": {}}, {"format": "1"}, {"made": 5}, {"made": "today"}):
            self.refused(self.made(**about))

    def test_names_that_lead_elsewhere(self):
        for name in ("../evil.txt", "screenshots/../../evil.txt", "screenshots/..", "/evil.txt", "C:/evil.txt", "evil.txt",
                     "screenshots/evil/a.png", "screenshots/a.png:evil", "screenshots/nul.png", "screenshots/a.png.",
                     "screenshots/", "screenshots//evil.png", "other-program.bin", "old_cache.json", "SCREENSHOTS/evil.png"):
            with self.subTest(name=name):
                self.assertFalse(backup._belongs(name))
                self.refused(self.made({**self.files, name: b"x"}))
        shot = next(n for n in self.files if n.startswith("screenshots/"))
        self.refused(self.made({**self.files, shot.upper().replace("SCREENSHOTS", "screenshots"): b"x"}))

    def test_one_that_grows(self):
        self.refused(self.made({**self.files, "screenshots/big.png": bytes(20_000_000)}, how=zipfile.ZIP_DEFLATED))

    def test_a_file_that_is_not_listed_or_not_there(self):
        listed = json.loads(zipfile.ZipFile(self.path).read("manifest.json"))["files"]
        self.refused(self.made({**self.files, "screenshots/more.png": b"x"}, files=listed))
        self.refused(self.made(files={**listed, "screenshots/gone.png": {"size": 1, "sha256": ""}}))

    def test_a_newer_format_or_journal(self):
        self.refused(self.made(format=2, files="something else"), backup.NEWER)
        self.refused(self.made(self.database("PRAGMA user_version = 99")), backup.NEWER)

    def test_a_journal_the_app_could_not_open(self):
        broken = bytearray(self.files["journal.db"])
        broken[5000:9000] = os.urandom(4000)
        self.refused(self.made({**self.files, "journal.db": bytes(broken)}))
        for sql in ("DROP TABLE trades", "CREATE VIEW v AS SELECT 1", "ALTER TABLE trade_fills DROP COLUMN qty",
                    "CREATE TRIGGER t AFTER INSERT ON trades BEGIN DELETE FROM trades; END",
                    "UPDATE settings SET value = 'Mars/Base' WHERE key = 'time_zone'", "PRAGMA application_id = 0"):
            with self.subTest(sql=sql):
                self.refused(self.made(self.database(sql)))
        self.refused(self.made({**self.files, "journal.db": b"not a database" * 100}))


class DamagedJournal(Case):
    def test_it_is_said_and_can_still_be_replaced(self):
        before = self.fill()
        path = self.saved()
        bad = bytearray(config.DB_PATH.read_bytes())
        bad[5000:9000] = os.urandom(4000)
        config.DB_PATH.write_bytes(bad)
        with self.assertRaisesRegex(backup.Problem, "damaged"):
            self.saved("new")
        self.assertEqual([p.name for p in self.out.iterdir()], [path.name])
        self.assertEqual(self.restore(path), backup.RESTORED)
        self.assertEqual(journal(), before)
        kept, = (DATA / "backups").glob("before-restore-*")
        with zipfile.ZipFile(kept) as file:
            self.assertEqual(file.read("journal.db"), bytes(bad))   # as it was, for someone who can repair it

    def test_a_full_disk_does_not_make_it_damaged(self):
        self.fill()
        path = self.saved()
        real = sqlite3.connect

        def full(*args, **kwargs):
            conn = real(*args, **kwargs)
            conn.execute("PRAGMA max_page_count = 1")
            return conn
        with mock.patch.object(backup.sqlite3, "connect", full):
            for work in (lambda: self.saved("b"), lambda: backup.save(self.out / "c", damaged_too=True)):
                with self.assertRaisesRegex(backup.Problem, "room"):
                    work()
            with backup.restoring(), self.assertRaisesRegex(backup.Problem, "room"):
                backup.check(path)

    def test_not_into_the_journal_itself(self):
        self.fill()
        with self.assertRaisesRegex(backup.Problem, "another"):
            backup.save(config.SHOTS_DIR / "a.afterbellbackup")


class Checking(Case):
    def test_looking_inside_a_backup_leaves_the_app_s_time_zone_and_daily_copies_alone(self):
        """A backup is checked by opening a copy of its journal as the app would (backup._Trial), but the app keeps its
        own time zone and no daily copy is made of that copy."""
        self.fill()                        # a journal on Berlin time
        path = self.saved()
        home_zone.use("Australia/Sydney")
        for kept in (DATA / "backups").glob("*.db"):
            kept.unlink()
        with backup.restoring():
            found = backup.check(path)
        self.assertEqual(found.trades, 5)
        self.assertEqual(home_zone.name(), "Australia/Sydney")
        self.assertEqual(list((DATA / "backups").glob("*.db")), [])
        self.assertTidy()


class DailyCopy(Case):
    def test_an_interrupted_one_does_not_count(self):
        self.fill()
        for kept in (DATA / "backups").glob("*.db"):
            kept.unlink()
        with mock.patch.object(Database, "backup_to", side_effect=lambda to: to.write_bytes(b"half")), \
                mock.patch.object(os, "replace", side_effect=OSError):
            Database().close()   # it opens all the same
        self.assertEqual(list((DATA / "backups").glob("*.db")), [])
        Database().close()
        today, = (DATA / "backups").glob("*.db")
        self.assertEqual(rows(today)["trades"], rows(config.DB_PATH)["trades"])


    def test_a_journal_with_only_missed_reads_has_one_too(self):
        db = Database()
        db.save_missed_read(MissedRead(symbol="BTC"))
        db.close()
        Database().close()
        self.assertEqual(len(list((DATA / "backups").glob("journal-*.db"))), 1)


class Windows(Case):
    def setUp(self):
        super().setUp()
        self.before = self.fill()
        self.path = self.out / "mine.afterbellbackup"
        self.patch(QFileDialog, "getSaveFileName", return_value=(str(self.path), ""))
        self.patch(QFileDialog, "getOpenFileName", return_value=(str(self.path), ""))
        self.said = self.patch(QMessageBox, "information")
        self.warned = self.patch(QMessageBox, "warning")

    def window(self) -> main.MainWindow:
        window = main.MainWindow()
        self.addCleanup(window.deleteLater)
        self.addCleanup(window.db.close)
        return window

    def answer(self, text: str):
        """Presses this button of the question that comes up."""
        def press():
            box = APP.activeModalWidget()
            if isinstance(box, QMessageBox):
                next(b for b in box.buttons() if text in b.text()).click()
            else:
                QTimer.singleShot(20, press)
        QTimer.singleShot(0, press)

    def test_save(self):
        window = self.window()
        window.journal.editor.notes.setPlainText("half typed")
        window.save_backup()
        self.assertTrue(self.path.exists())
        self.assertIn("haven’t saved yet", self.said.call_args.args[2])
        window.journal.editor.dirty = False

    def test_a_save_that_fails_is_said(self):
        self.patch(backup, "save", side_effect=OSError(28, "No space left on device"))
        backup_view.save_backup(None, False)
        self.assertIn("No space left", self.warned.call_args.args[2])
        self.said.assert_not_called()

    def test_cancel_while_saving(self):
        def slowly(_path, progress):
            while True:   # until Cancel reaches it
                progress(1, 2)
        self.patch(backup, "save", slowly)
        QTimer.singleShot(100, lambda: APP.activeModalWidget().cancel.click())
        backup_view.save_backup(None, False)
        self.said.assert_not_called()
        self.warned.assert_not_called()

    def test_restore_and_restart(self):
        backup.save(self.path)
        window = self.window()
        window.show()
        self.answer("Restore and restart")
        self.assertTrue(window.restore_backup())
        self.assertTrue(window._restart)
        self.assertFalse(window.isVisible())
        window.db.close()
        self.assertEqual(backup.finish_restore(), backup.RESTORED)
        self.assertEqual(journal(), self.before)

    def test_think_again(self):
        backup.save(self.path)
        window = self.window()
        self.answer("Cancel")
        self.assertFalse(window.restore_backup())
        self.assertIs(window._restoring, False)
        self.assertTidy()

    def test_a_bad_file_is_said(self):
        self.path.write_bytes(b"hello")
        self.assertFalse(backup_view.restore_backup(None))
        self.assertIn("as it was", self.warned.call_args.args[2])

    def test_no_fills_while_restoring(self):
        window = self.window()
        window._restoring = True
        with mock.patch.object(window, "_show_fill_review") as review:
            window._review_fills({})
        review.assert_not_called()

    def test_first_run(self):
        self.clean()
        window = self.window()
        asked = self.patch(setup_view.WelcomeDialog, "exec", side_effect=[setup_view.WelcomeDialog.RESTORE, 0])
        self.patch(main, "restore_backup", return_value=False)   # changed your mind: it asks again
        window.welcome()
        self.assertEqual(asked.call_count, 2)


if __name__ == "__main__":
    unittest.main()
