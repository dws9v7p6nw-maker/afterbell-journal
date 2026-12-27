"""The log, crashes, and the report for the developer (app_log.py, help_view.py).

Crashes are real ones, in a Python of their own.

Run:  python -I -B -X utf8 -m unittest discover -s tests -p "test_app_log.py" -v
"""
from __future__ import annotations

import atexit
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

CODE = Path(__file__).resolve().parents[1]
if "config" not in sys.modules:
    WORK = tempfile.mkdtemp(prefix="tj-log-")
    os.environ["AFTERBELL_JOURNAL_DIR"] = WORK
    atexit.register(shutil.rmtree, WORK, True)
if str(CODE) not in sys.path:
    sys.path.insert(0, str(CODE))

import config  # noqa: E402
import trader  # noqa: E402, F401

DATA = Path(config.DATA_DIR).resolve()
assert Path(tempfile.gettempdir()).resolve() in DATA.parents, f"{DATA} is not a temp folder, refusing to run"
DATA.mkdir(parents=True, exist_ok=True)

from PySide6.QtCore import QObject, QTimer, qWarning  # noqa: E402
from PySide6.QtGui import QPixmap  # noqa: E402
from PySide6.QtWidgets import QApplication, QFileDialog, QLabel, QMessageBox  # noqa: E402

APP = QApplication.instance() or QApplication(["test_app_log"])

import app_log  # noqa: E402
import help_view  # noqa: E402
import main  # noqa: E402
import setup_view  # noqa: E402
from db import Database, Trade  # noqa: E402

SECRET = "Jane Doe lost $512.75 on MNQ at 25013.25"


class Case(unittest.TestCase):
    def setUp(self):
        app_log._times.clear()
        for path in (app_log.LOG_PATH, app_log.OLD_LOG_PATH, *DATA.glob("running-*")):
            path.unlink(missing_ok=True)

    def patch(self, *args, **kwargs):
        patcher = mock.patch.object(*args, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def started(self):
        for owner, name in ((sys, "excepthook"), (sys, "unraisablehook"), (threading, "excepthook")):
            self.addCleanup(setattr, owner, name, getattr(owner, name))
        self.addCleanup(app_log.stop)
        return app_log.start()

    @staticmethod
    def boom(*_):
        raise ValueError(SECRET)

    @staticmethod
    def text() -> str:
        return app_log.LOG_PATH.read_text(encoding="utf-8")

    @staticmethod
    def safe() -> list[str]:
        """Without their times."""
        return [line[21:] for line in app_log.safe_lines(100)]


class Log(Case):
    def test_an_error_has_everything_in_the_log_and_only_code_in_a_report(self):
        try:
            try:
                self.boom()
            except ValueError:
                open(DATA / "Jane Doe.txt")
        except OSError:
            app_log.log_error(f"opening {SECRET}")
        self.assertIn(SECRET, self.text())
        line, = self.safe()
        self.assertRegex(line, r"^ERROR FileNotFoundError 2 test_app_log\.py:\d+:test_an_error\w+ < ValueError "
                               r"test_app_log\.py:\d+:boom test_app_log\.py:\d+:test_an_error\w+$")

    def test_nothing_in_an_entry_can_pass_for_a_safe_line(self):
        for end in ("\n", "\r", "\r\n", "\x0b", "\x85", "\u2028"):
            app_log.log(f"notes: a{end}2026-12-05 10:00:00  ERROR Jane Doe")
        self.assertEqual(self.safe(), [])

    def test_it_stays_small(self):
        for _ in range(12):
            app_log.log("x" * 100_000)
        self.assertLess(app_log.LOG_PATH.stat().st_size + app_log.OLD_LOG_PATH.stat().st_size, 1_100_000)

    def test_an_error_that_comes_again_and_again_does_not_fill_it(self):
        for _ in range(100):
            try:
                self.boom()
            except ValueError:
                app_log.log_error("drawing")
        self.assertEqual(len(self.safe()), app_log.REPEATS)

    def test_a_log_that_cannot_be_written_stops_nothing(self):
        self.patch(app_log, "LOG_PATH", new=DATA)
        app_log.log("x")


class Unhandled(Case):
    def test_in_a_thread(self):
        self.assertFalse(self.started())
        thread = threading.Thread(target=self.boom)
        thread.start()
        thread.join()
        self.assertRegex(self.safe()[-1], "^ERROR ValueError test_app_log.py")

    def test_while_python_tidies_up(self):
        self.started()
        type("Thing", (), {"__del__": self.boom})()
        self.assertRegex(self.safe()[-1], "^ERROR ValueError test_app_log.py")

    def test_in_the_window(self):
        self.started()
        self.patch(sys, "excepthook", new=main.report_error)
        self.patch(main, "_report_after", new=0.0)
        said = self.patch(QMessageBox, "warning")
        QTimer.singleShot(0, self.boom)
        APP.processEvents()
        self.assertIn(SECRET, said.call_args.args[2])
        self.assertRegex(self.safe()[-1], "^ERROR ValueError test_app_log.py")

    def test_before_there_is_a_window(self):
        self.started()
        self.patch(sys, "stderr", new=None)
        box = self.patch(app_log.ctypes.windll.user32, "MessageBoxW")
        try:
            self.boom()
        except ValueError:
            sys.excepthook(*sys.exc_info())
        self.assertIn(SECRET, box.call_args.args[1])
        self.assertRegex(self.safe()[-1], "^ERROR ValueError test_app_log.py")

    def test_what_qt_warns_about(self):
        self.started()
        qWarning(f"QPixmap::load: {SECRET}")
        qWarning(SECRET)
        QPixmap(10, 10).scaled(0, 0)
        self.assertEqual(self.safe()[1:3], ["QT Warning QPixmap::load", "QT Warning"])
        self.assertIn(SECRET, self.text())


class Crash(Case):
    def run_one(self, then: str) -> subprocess.CompletedProcess:
        code = f"import os, sys; sys.path.insert(0, sys.argv[1])\nimport app_log\nprint(app_log.start())\n{then}"
        return subprocess.run([sys.executable, "-B", "-X", "utf8", "-c", code, str(CODE)], capture_output=True, text=True,
                              env={**os.environ, "AFTERBELL_JOURNAL_DIR": str(DATA)})

    def test_it_is_told_once(self):
        crashed = self.run_one("import faulthandler\ndef boom(): faulthandler._read_null()\nboom()")
        self.assertNotEqual(crashed.returncode, 0)
        self.assertEqual(self.run_one("app_log.stop()").stdout.strip(), "True")
        self.assertEqual(self.run_one("app_log.stop()").stdout.strip(), "False")
        line, = [x for x in self.safe() if x.startswith("CRASH")]
        self.assertRegex(line, r"^CRASH access_violation <string>:5:boom <string>:6:<module>$")

    def test_a_fatal_qt_message(self):
        self.run_one("from PySide6.QtCore import qFatal\nqFatal('no')")
        self.assertIn("QT Fatal", self.safe())
        self.assertTrue(self.started())

    def test_killed(self):
        self.run_one("os._exit(1)")
        self.assertTrue(self.started())
        self.assertIn("CRASH unknown", self.safe())

    def test_another_window_that_is_open_did_not_crash(self):
        self.assertFalse(self.started())
        self.assertEqual(self.run_one("app_log.stop()").stdout.strip(), "False")
        self.assertEqual(len(list(DATA.glob("running-*"))), 1)

    def test_a_normal_end_leaves_nothing(self):
        self.started()
        app_log.stop()
        app_log.stop()
        self.assertEqual(list(DATA.glob("running-*")), [])


class Report(Case):
    def setUp(self):
        super().setUp()
        self.db = Database(DATA / "report.db")
        self.addCleanup(self.db.close)

    def test_what_it_says(self):
        self.db.add_account(SECRET, 98765)
        self.db.save_trade(Trade(symbol="SECRETSYM", notes=SECRET, entry_price=25013.25, amount=512.75, strategy="Jane"))
        (DATA / "secret.bin").write_bytes(b"secret-key-1234")
        self.addCleanup((DATA / "secret.bin").unlink)
        try:
            self.boom()
        except ValueError:
            app_log.log_error(SECRET)
        app_log.log(f"received 1 fill: {SECRET}")
        text = help_view.report_text(self.db)
        for told in (config.APP_VERSION, "Trades: 1",
                     "ERROR ValueError test_app_log.py:"):
            self.assertIn(told, text)
        for hidden in ("Jane", "Doe", "512", "25013", "SECRETSYM", "98765", "secret-key", "\\", os.environ.get("USERNAME", "Doe")):
            self.assertNotIn(hidden, text)

    def test_what_is_saved_is_what_is_shown(self):
        path = DATA / "report.txt"
        self.patch(QFileDialog, "getSaveFileName", return_value=(str(path), ""))
        dialog = help_view.ReportDialog(self.db)
        self.addCleanup(dialog.deleteLater)
        dialog._save()
        self.assertEqual(path.read_text(encoding="utf-8"), dialog.text.toPlainText())
        said = self.patch(QMessageBox, "warning")
        self.patch(QFileDialog, "getSaveFileName", return_value=(str(DATA), ""))
        dialog._save()
        said.assert_called_once()


class About(Case):
    DISCLAIMER = ("Afterbell Journal is not affiliated with or endorsed by TradingView, Tradovate, DeepCharts or any broker or prop firm.")

    @staticmethod
    def words(dialog: QObject) -> str:
        return "\n".join(label.text() for label in dialog.findChildren(QLabel))

    def test_about_and_first_run(self):
        dialog = help_view.AboutDialog("This is the newest version.")
        self.addCleanup(dialog.deleteLater)
        for told in (self.DISCLAIMER, config.APP_VERSION, "newest version", "financial advice"):
            self.assertIn(told, self.words(dialog))
        db = Database(DATA / "about.db")
        self.addCleanup(db.close)
        welcome = setup_view.WelcomeDialog(db)
        self.addCleanup(welcome.deleteLater)
        self.assertIn(self.DISCLAIMER, self.words(welcome))

    def test_every_connection_is_in_the_privacy_notice(self):
        """A module that starts to use the internet fails here until the notice (help_view.PRIVACY) tells about it."""
        ways = ("urllib.request", "http.client", "import socket", "QtNetwork", "openUrl", "requests")
        found = {path.name for path in CODE.glob("*.py") if any(way in path.read_text(encoding="utf-8") for way in ways)}
        self.assertEqual(found, {
            "update.py", "update_view.py",   # new versions
            "signed_files.py",     # the certificate of the one above, when Windows doesn't have it yet
            "chart_link.py",       # View on chart
            "feedback.py",         # Send feedback opens your email app
        })


if __name__ == "__main__":
    unittest.main()
