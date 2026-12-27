"""The symbol row in the trade form and the missed-read form: only your own symbols and "+".

A new journal has no symbols and no "Other" button: you add yours with "+". A trade or read whose symbol isn't on your
list (from an import or Screenshot, or one you archived) still shows it, as a button for that trade only, so saving keeps it.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_fill_review_dialog as dialogs  # noqa: E402  (first: it sets the data folder and the one QApplication)

import db as db_module  # noqa: E402
import journal_view  # noqa: E402
import missed_view  # noqa: E402
from db import MissedRead, Trade  # noqa: E402

DAY = "2026-12-01"


class SymbolRow(dialogs.DialogCase):
    def setUp(self):
        patcher = mock.patch.object(db_module, "DEFAULT_SYMBOLS", [])   # a new journal: no symbols of anyone else's
        patcher.start()
        self.addCleanup(patcher.stop)
        super().setUp()

    def trade_form(self, trade: Trade | None = None) -> journal_view.TradeEditor:
        ed = journal_view.TradeEditor(self.db)
        self.addCleanup(ed.deleteLater)
        ed.load(trade or Trade(trade_date=DAY))
        return ed

    def read_form(self, read: MissedRead | None = None) -> missed_view.MissedEditor:
        ed = missed_view.MissedEditor(self.db)
        self.addCleanup(ed.deleteLater)
        ed.load(read or MissedRead(read_date=DAY))
        return ed

    @staticmethod
    def buttons(ed) -> list[str]:
        return list(ed.symbol._buttons)

    def test_a_new_journal_offers_only_plus(self):
        for ed in (self.trade_form(), self.read_form()):
            with self.subTest(type(ed).__name__):
                self.assertEqual(self.buttons(ed), [])
                self.assertIsNone(ed.symbol.other_label)
                self.assertEqual(ed.symbol._trailing.text(), "+")

    def test_plus_adds_your_symbol_and_picks_it(self):
        for ed, module in ((self.trade_form(), journal_view), (self.read_form(), missed_view)):
            with self.subTest(type(ed).__name__), \
                    mock.patch.object(module.QInputDialog, "getText", return_value=("MNQ", True)):
                ed._add_symbol()
                self.assertEqual(self.db.symbols(), ["MNQ"])
                self.assertEqual(self.buttons(ed), ["MNQ"])
                self.assertEqual(ed.symbol.value()[0], "MNQ")

    def test_a_symbol_not_on_your_list_is_kept_for_that_trade_only(self):
        self.db.add_symbol("MNQ")
        from_shot = self.db.trade(self.db.save_trade(Trade(trade_date=DAY, trade_time="10:00", symbol="BTC")))
        ed = self.trade_form(from_shot)
        self.assertEqual(self.buttons(ed), ["MNQ", "BTC"])
        self.assertEqual(ed._symbol_text(), "BTC")
        ed.load(Trade(trade_date=DAY, symbol="MNQ"))                  # the next trade doesn't carry it along
        self.assertEqual(self.buttons(ed), ["MNQ"])
        self.assertEqual(self.db.symbols(), ["MNQ"])                  # and it was never added to your list

    def test_a_read_whose_symbol_is_not_on_your_list_saves_it_unchanged(self):
        ed = self.read_form(MissedRead(read_date=DAY, symbol="ES"))
        self.assertEqual(self.buttons(ed), ["ES"])
        self.assertEqual(ed.collect().symbol, "ES")

    def test_a_read_needs_a_symbol(self):
        self.assertEqual(self.read_form()._validate(), "Pick the symbol, or add yours with +.")


if __name__ == "__main__":
    unittest.main()
