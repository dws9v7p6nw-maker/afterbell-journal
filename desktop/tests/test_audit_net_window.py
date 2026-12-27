"""The main window fits on the screen (main.py, MainWindow._fit_screen): on a small screen, or with Windows' scaling high,
the pages scroll inside the window instead of the window going past the bottom of the screen. On a screen with room,
nothing changes.

Each size is a separate Python (Qt's scaling is fixed when it starts), on Qt's offscreen screen: 800 x 800 pixels, or
2560 x 1440 for a big screen. QT_SCALE_FACTOR 2.6 and 3.1 make the 800 pixels 308 and 258 points.

Run:  python -I -B -X utf8 -m unittest discover -s tests -p "test_audit_net_window.py" -v
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CODE = Path(__file__).resolve().parents[1]

MEASURE = r"""
import sys
sys.path[:0] = ['.']
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication
import main
app = QApplication(['t'])
app.setFont(QFont('Segoe UI', 10))
main.apply_theme(app)
window = main.MainWindow()
window.show()
app.processEvents()
room, frame = app.primaryScreen().availableGeometry(), window.frameGeometry()
column = window.centralWidget().layout()
print(json.dumps({"room": room.getRect(), "frame": frame.getRect(), "smallest": window.minimumSizeHint().toTuple(),
                  "scrolls": hasattr(window, "page_scroll"), "first": type(column.itemAt(0).widget()).__name__,
                  "pages_in_column": column.indexOf(window.pages) >= 0,
                  "pages_shown": window.pages.isVisible() and window.tabs.isVisible()}))
window.db.close()
""".replace("import sys", "import json, sys", 1)


def measure(scale: str = "", screen: dict | None = None) -> dict:
    with tempfile.TemporaryDirectory(prefix="tj-window-") as data:
        env = dict(os.environ, AFTERBELL_JOURNAL_DIR=data, QT_QPA_PLATFORM="offscreen")
        env.pop("QT_SCALE_FACTOR", None)
        if scale:
            env["QT_SCALE_FACTOR"] = scale
        if screen:
            (Path(data) / "screen.json").write_text(json.dumps({"screens": [screen]}))
            env["QT_QPA_PLATFORM"] = "offscreen:configfile=screen.json"   # (a relative path: "C:" would end the name)
        done = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", "-c", f"import os; os.chdir({data!r}); "
                               f"import sys; sys.path.insert(0, {str(CODE)!r}); exec({MEASURE!r})"],
                              cwd=CODE, env=env, capture_output=True, text=True, encoding="utf-8", timeout=180)
    if done.returncode:
        raise AssertionError(done.stderr[-3000:])
    return json.loads(done.stdout.strip().splitlines()[-1])


class FitsTheScreen(unittest.TestCase):
    def test_high_scaling(self):
        for scale in ("2.6", "3.1"):
            got = measure(scale)
            x, y, width, height = got["room"]
            fx, fy, fwidth, fheight = got["frame"]
            self.assertTrue(fx >= x and fy >= y and fx + fwidth <= x + width and fy + fheight <= y + height,
                            f"{scale}: the window {got['frame']} goes past the screen {got['room']}")
            self.assertLessEqual(got["smallest"][1], height, scale)
            self.assertLessEqual(got["smallest"][0], width, scale)
            self.assertTrue(got["scrolls"] and got["pages_shown"], scale)
            self.assertEqual(got["first"], "UpdateBar", scale)   # the notices stay where update_view.py puts them

    def test_a_big_screen_is_as_before(self):
        got = measure(screen={"name": "big", "x": 0, "y": 0, "width": 2560, "height": 1440, "logicalDpi": 96,
                              "logicalBaseDpi": 96, "dpr": 1})
        self.assertEqual(got["room"], [0, 0, 2560, 1440])
        self.assertFalse(got["scrolls"])
        self.assertTrue(got["pages_in_column"] and got["pages_shown"])
        self.assertEqual(got["frame"][3] - 4, 900)   # 900 high, as always (4: the offscreen frame)


if __name__ == "__main__":
    unittest.main()
