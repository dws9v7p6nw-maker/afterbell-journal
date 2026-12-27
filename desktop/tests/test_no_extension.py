"""Afterbell Journal has no browser extension and never syncs from TradingView: trades come only from your own screenshots,
from CSV files, or are typed in. Nothing in the app listens for anything.

Run:  python -I -B -X utf8 -m unittest discover -s tests -p "test_no_extension.py" -v
"""
import re
import unittest
from pathlib import Path

DESKTOP = Path(__file__).resolve().parents[1]
ROOT = DESKTOP.parent
WORDS = re.compile(r"chrome-extension|FillSyncServer|captureVisibleTab|HTTPServer|socketserver|QTcpServer|QLocalServer"
                   r"|chrome\.exe", re.I)


class NoSync(unittest.TestCase):
    def test_nothing_in_the_app_syncs_or_listens(self):
        files = [*DESKTOP.glob("*.py"), DESKTOP / "requirements.txt", DESKTOP / "Afterbell Journal.bat",
                 *(ROOT / "tools").glob("*.py")]
        found = [f"{path.relative_to(ROOT)}:{n}: {line.strip()}" for path in files
                 for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1) if WORDS.search(line)]
        self.assertEqual(found, [])


if __name__ == "__main__":
    unittest.main()
