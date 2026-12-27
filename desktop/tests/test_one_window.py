"""A second start of the app shows the window that is open already (one_window.py). The other app is a Python of its own.

Run:  python -I -B -X utf8 -m unittest discover -s tests -p "test_one_window.py" -v
"""
from __future__ import annotations

import atexit
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

CODE = Path(__file__).resolve().parents[1]
if "config" not in sys.modules:
    WORK = tempfile.mkdtemp(prefix="tj-one-window-")
    os.environ["AFTERBELL_JOURNAL_DIR"] = WORK
    atexit.register(shutil.rmtree, WORK, True)
if str(CODE) not in sys.path:
    sys.path.insert(0, str(CODE))

import config  # noqa: E402

DATA = Path(config.DATA_DIR).resolve()
assert Path(tempfile.gettempdir()).resolve() in DATA.parents, f"{DATA} is not a temp folder, refusing to run"

import one_window  # noqa: E402

OPEN = "import one_window; print(one_window.take(), flush=True); "
WINDOW = "import ctypes; ctypes.windll.user32.MessageBoxW(None, 'A test. It closes by itself.', one_window.APP_NAME, 0)"


class OneWindow(unittest.TestCase):
    def setUp(self):
        self.addCleanup(one_window.let_go)

    def other(self, then: str) -> subprocess.Popen:
        """Another app on the same journal, which did get it."""
        app = subprocess.Popen([sys.executable, "-B", "-c", OPEN + then], cwd=CODE, stdout=subprocess.PIPE, text=True,
                               env={**os.environ, "AFTERBELL_JOURNAL_DIR": str(DATA)})
        self.addCleanup(app.stdout.close)
        self.addCleanup(app.wait)
        self.addCleanup(app.kill)
        self.assertEqual(app.stdout.readline().strip(), "True")
        return app

    def test_an_open_window_is_shown_instead(self):
        self.other(WINDOW)
        self.assertFalse(one_window.take())

    def test_one_that_is_closing_or_crashed_is_not_in_the_way(self):
        app = self.other("import time; time.sleep(1)")
        begun = time.monotonic()
        self.assertTrue(one_window.take())
        self.assertLess(time.monotonic() - begun, 10)
        self.assertEqual(app.wait(), 0)

    def test_one_that_hangs_without_a_window_keeps_nobody_out(self):
        self.other("import time; time.sleep(60)")
        with mock.patch.object(one_window, "PATIENCE", 0.5):
            self.assertTrue(one_window.take())

    def test_the_app_can_start_again(self):
        self.assertTrue(one_window.take())
        one_window.let_go()
        self.other("pass")


if __name__ == "__main__":
    unittest.main(verbosity=2)
