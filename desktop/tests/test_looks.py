"""Every look as it is: its stylesheet, palette, fonts, app icon, drawn icons, and the heights, cursors and focus it gives
the controls, recorded in looks.json. A change that shouldn't change how the app looks (a clean-up) must leave every
look's record as it is. Each look is drawn in a Python of its own, as the app only ever draws one.

When a look is changed on purpose: set AFTERBELL_WRITE_LOOKS=1, run this test, and check the difference in looks.json is
the one that was meant.
"""
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
RECORD = TESTS / "looks.json"
LOOKS = ("classic", "phone", "lab_a", "lab_b", "lab_c")

DRAW = r"""
import hashlib, json, re, sys, tempfile
sys.path[:0] = [sys.argv[1]]
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QImage, QPalette
from PySide6.QtWidgets import (QApplication, QComboBox, QDateEdit, QLineEdit, QPushButton, QSpinBox, QTabBar,
                               QVBoxLayout, QWidget)

app = QApplication(["afterbell-looks"])
look = __import__("style_" + sys.argv[2])
look.apply_theme(app)
temp = tempfile.gettempdir().replace("\\", "/")


def digest(text: bytes) -> str:
    return hashlib.sha256(text).hexdigest()[:16]


def pixels(image: QImage) -> str:
    if image.isNull():
        return "none"
    image = image.convertToFormat(QImage.Format_ARGB32)
    return f"{image.width()}x{image.height()} {digest(bytes(image.constBits()))}"


sheet = app.styleSheet()
drawn = sorted({u.strip("\"'") for u in re.findall(r"url\(([^)]+)\)", sheet)}
               | {look.asset(n) for n in ("check", "chevron", "chevron_up")})
record = {
    "stylesheet": digest(" ".join(sheet.replace(temp, "<TEMP>").split()).encode()),
    "palette": digest(";".join(app.palette().color(QPalette.ColorGroup(g), QPalette.ColorRole(r)).name(QColor.HexArgb)
                               for g in range(3) for r in range(QPalette.NColorRoles.value)).encode()),
    "font": app.font().toString(),
    "app_font": look.app_font().toString() if hasattr(look, "app_font") else "",
    "icon": [pixels(look.make_icon().pixmap(size).toImage()) for size in (16, 32, 48, 256)],
    "drawn": {path.replace(temp, "<TEMP>"): pixels(QImage(path)) for path in drawn},
}
page = QWidget()
lay = QVBoxLayout(page)
tag, link = QPushButton("Tag", objectName="tag"), QPushButton("Link", objectName="link")
controls = {"button": QPushButton("Save"), "tag": tag, "link": link, "combo": QComboBox(), "date": QDateEdit(),
            "spin": QSpinBox(), "line": QLineEdit(), "tabs": QTabBar()}
for widget in controls.values():
    lay.addWidget(widget)
page.setAttribute(Qt.WA_DontShowOnScreen)
page.show()
app.processEvents()
record["controls"] = {
    name: f"height {w.minimumHeight()} to {w.maximumHeight() if w.maximumHeight() < 16777215 else 'any'}, "
          f"cursor {w.cursor().shape().name}, focus {w.focusPolicy().name}"
          + (f", {type(w.itemDelegate()).__name__}" if isinstance(w, QComboBox) else "")
    for name, w in controls.items()}
print(json.dumps(record))
"""


def draw(look: str) -> dict:
    done = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", "-c", DRAW, str(TESTS.parent), look],
                          capture_output=True, text=True, encoding="utf-8", timeout=120)
    if done.returncode:
        raise AssertionError(f"The {look} look couldn't be drawn:\n{done.stderr[-3000:]}")
    return json.loads(done.stdout.strip().splitlines()[-1])


class Looks(unittest.TestCase):
    def test_every_look_is_as_recorded(self):
        made = {look: draw(look) for look in LOOKS}
        if os.environ.get("AFTERBELL_WRITE_LOOKS"):
            RECORD.write_text(json.dumps(made, indent=1, sort_keys=True) + "\n", encoding="utf-8")
            self.skipTest(f"wrote {RECORD.name}: check the difference is the one that was meant")
        recorded = json.loads(RECORD.read_text(encoding="utf-8"))
        for look in LOOKS:
            with self.subTest(look=look):
                self.assertEqual(made[look], recorded[look])


if __name__ == "__main__":
    unittest.main()
