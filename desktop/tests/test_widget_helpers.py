"""Small helpers of the UI kit (widgets.py) that several screens share."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
for _p in (str(TESTS), str(TESTS.parent)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import trader  # noqa: E402,F401 (the trader the tests are about: before any journal is made)

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QListWidget, QListWidgetItem  # noqa: E402

app = QApplication.instance() or QApplication([])

from widgets import select_by_id, short_symbol  # noqa: E402


class ShortSymbol(unittest.TestCase):
    """The ticker shown where the full symbol doesn't fit (gallery cards, the Ask panel). Display only."""

    def test_as_it_is(self):
        for symbol, shown in (("Micro E-mini NASDAQ (MNQ)", "MNQ"), ("Micro Gold (COMEX)", "MGC"), ("GOLD", "GC"),
                              ("MNQZ2026", "MNQ"), ("CME_MINI:MNQZ2026", "MNQ"), ("MNQ", "MNQ"),
                              ("BINANCE:BTCUSDT", "BTCUSDT"), ("BTCUSDT", "BTCUSDT"), ("EURUSD", "EURUSD"),
                              ("HK50", "HK50"), ("", ""), (None, ""),
                              # a name the View on chart mapping doesn't know only loses its spaces (reported as a
                              # possible bug in CLEANUP.md, not changed here)
                              ("Micro Gold", "MICROGOLD")):
            with self.subTest(symbol):
                self.assertEqual(short_symbol(symbol), shown)


class SelectById(unittest.TestCase):
    """How the Journal and Missed Reads lists go back to a row (e.g. after "stay" on unsaved changes)."""

    def setUp(self):
        self.items = QListWidget()
        self.addCleanup(self.items.deleteLater)
        for n in (5, 7, 9):
            item = QListWidgetItem(f"row {n}")
            item.setData(Qt.UserRole, n)
            self.items.addItem(item)
        self.told = []
        self.items.currentItemChanged.connect(lambda *_: self.told.append(True))

    def test_it_selects_the_row_with_that_id_and_tells_nobody(self):
        select_by_id(self.items, 7)
        self.assertEqual(self.items.currentRow(), 1)
        select_by_id(self.items, 9)
        self.assertEqual(self.items.currentRow(), 2)
        self.assertEqual(self.told, [], "no signal: the screen isn't told a row was picked")
        self.assertFalse(self.items.signalsBlocked(), "signals are back on afterwards")

    def test_an_id_not_in_the_list_leaves_no_row_selected(self):
        select_by_id(self.items, 7)
        select_by_id(self.items, 42)
        self.assertIsNone(self.items.currentItem())
        select_by_id(self.items, None)
        self.assertIsNone(self.items.currentItem())
        self.assertEqual(self.told, [])


if __name__ == "__main__":
    unittest.main()
