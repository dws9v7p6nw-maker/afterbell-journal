"""numpy is loaded the first time a screenshot is read, not when the app opens (price_reader.py, time_reader.py): when
Windows blocks one of its files (Smart App Control), the app still opens and only reading screenshots says why not.

Smart App Control itself can't be turned on for a test, so numpy is made impossible to import in a separate Python.

Run:  python -I -B -X utf8 -m unittest discover -s tests -p "test_audit_net_numpy.py" -v
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CODE = Path(__file__).resolve().parents[1]

WITHOUT_NUMPY = r"""
import sys
sys.path[:0] = ['.']
class NoNumpy:   # as if Windows wouldn't let numpy's files open
    def find_spec(self, name, path=None, target=None):
        if name == 'numpy' or name.startswith('numpy.'):
            raise ImportError('DLL load failed while importing _multiarray_umath: blocked (test)')
sys.meta_path.insert(0, NoNumpy())
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication
app = QApplication(['t'])
import price_reader, time_reader, journal_view, missed_view, fill_review_view   # what the app opens with
assert 'numpy' not in sys.modules
price_reader.find_tesseract = time_reader.find_tesseract = lambda: 'tesseract.exe'
picture = QImage(40, 30, QImage.Format_RGB32)
picture.fill(0)
print(price_reader.read_prices(picture).error == price_reader.NUMPY_MISSING)
print(time_reader.read_times(picture).error == price_reader.NUMPY_MISSING)
print('opened')
"""

# The whole app as it opens: main.py and everything it imports (orders_shot.py among them), then its window.
APP_WITHOUT_NUMPY = r"""
import sys
sys.path[:0] = ['.']
class NoNumpy:   # as if Windows wouldn't let numpy's files open
    def find_spec(self, name, path=None, target=None):
        if name == 'numpy' or name.startswith('numpy.'):
            raise ImportError('DLL load failed while importing _multiarray_umath: blocked (test)')
sys.meta_path.insert(0, NoNumpy())
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication
import main
app = QApplication(['t'])
main.apply_theme(app)
window = main.MainWindow()
app.processEvents()
print('numpy' not in sys.modules)
import orders_shot
orders_shot.find_tesseract = lambda: 'tesseract.exe'
picture = QImage(40, 30, QImage.Format_RGB32)
picture.fill(0)
import price_reader
print(orders_shot.read_picture(picture, 'pasted').error == price_reader.NUMPY_MISSING)
print('numpy' not in sys.modules)
window.db.close()
print('opened')
"""

WITH_NUMPY = r"""
import sys
sys.path[:0] = ['.']
from PySide6.QtGui import QImage
import price_reader, time_reader
print('numpy' in sys.modules)
picture = QImage(4, 3, QImage.Format_RGB32)
picture.fill(0)
print(price_reader.to_array(picture).shape)
import numpy
print(price_reader.np is numpy, isinstance(time_reader.np, price_reader.LazyNumpy))
print(time_reader._hsv(price_reader.to_array(picture))[0].shape, time_reader.np is numpy)
"""


def run(code: str) -> list[str]:
    with tempfile.TemporaryDirectory(prefix="tj-numpy-") as data:
        env = dict(os.environ, AFTERBELL_JOURNAL_DIR=data, QT_QPA_PLATFORM="offscreen")
        done = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", "-c", code], cwd=CODE, env=env,
                              capture_output=True, text=True, encoding="utf-8", timeout=120)
    if done.returncode:
        raise AssertionError(done.stderr[-3000:])
    return done.stdout.split()


class LaterNumpy(unittest.TestCase):
    def test_the_app_opens_without_numpy_and_says_why_screenshots_cant_be_read(self):
        self.assertEqual(run(WITHOUT_NUMPY), ["True", "True", "opened"])

    def test_the_whole_app_opens_without_numpy_and_a_pasted_orders_picture_says_why(self):
        self.assertEqual(run(APP_WITHOUT_NUMPY)[-4:], ["True", "True", "True", "opened"])

    def test_with_numpy_it_works_as_before(self):
        self.assertEqual(run(WITH_NUMPY), ["False", "(3,", "4,", "3)", "True", "True", "(3,", "4)", "True"])


if __name__ == "__main__":
    unittest.main()
