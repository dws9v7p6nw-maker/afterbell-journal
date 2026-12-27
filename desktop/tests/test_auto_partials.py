"""Partials filled in by themselves: each exit's price, contracts, time, P/L, R, what closed it and where it came from;
also while the trade is still open; and never over what you changed by hand.

Run (from anywhere):
    python -I -B -X utf8 -m unittest discover -s tests -p "test_auto_partials.py" -v

Nothing here opens the live journal or the network (see test_open_trades.py). Every order below is made up. MGC makes $10 a
point for each contract.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
for _p in (str(TESTS), str(TESTS.parent)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import test_open_trades as opened  # noqa: E402  (first: it sets the data folder and the one QApplication)
import test_positions as files  # noqa: E402
from test_tracking import BUY, CANCELLED, DAY, SELL, WORKING, o  # noqa: E402

import journal_view  # noqa: E402
import trade_import as ti  # noqa: E402
from db import Trade, TradeExit  # noqa: E402

setUpModule, tearDownModule = opened.setUpModule, opened.tearDownModule

# 2 contracts at 4100 with a stop at 4090 and targets at 4105 and 4110.
IN = o(1, BUY, "Market", 2, 4100, "09:00:00")
TP1, TP2 = o(4, SELL, "Limit", 1, 4105, "09:20:00"), o(5, SELL, "Limit", 1, 4110, "09:30:00")
STOP, STOP_LEFT = (o(3, SELL, "Stop Loss", n, 4090, "09:00:00", WORKING) for n in (2, 1))
TP2_WORKING = o(5, SELL, "Limit", 1, 4110, "09:01:00", WORKING)
STOP_GONE, STOP_HIT = o(3, SELL, "Stop Loss", 2, 4090, "09:30:00", CANCELLED), o(3, SELL, "Stop Loss", 1, 4090, "09:30:00")
OPEN = [IN, STOP]
HALF = [IN, TP1, STOP_LEFT, TP2_WORKING]
BOTH = [IN, TP1, STOP_GONE, TP2]


class Case(opened.Case):
    def editor(self, t: Trade) -> journal_view.TradeEditor:
        ed = journal_view.TradeEditor(self.db)
        self.addCleanup(ed.deleteLater)
        ed.load(t)
        return ed

    def rows(self, t: Trade) -> list[tuple]:
        return [(x.kind, x.price, x.size, x.pnl) for x in t.exits]

    def said(self, ed: journal_view.TradeEditor) -> list[tuple[str, str]]:
        """What stands under each exit in the form: (its line, its source)."""
        return [(r.said.text() if not r.known.isHidden() else "", "" if r.source.isHidden() else r.source.text())
                for r in ed.exits._partials + [ed.exits.runner]]


class Screenshot(Case):
    def test_two_targets_both_hit(self):
        self.bring(BOTH)
        t = self.only()
        self.assertEqual(self.rows(t), [("partial", 4105, 1, 50), ("runner", 4110, 1, 100)])
        self.assertEqual((t.pnl, t.r_multiple), (150, 0.75))
        self.assertEqual(self.said(self.editor(t)), [("9:20 am  ·  Take profit 1  ·  +0.25R", "Screenshot"),
                                                     ("9:30 am  ·  Take profit 2  ·  +0.50R", "Screenshot")])

    def test_one_target_and_the_rest_stopped_out(self):
        self.bring([IN, TP1, STOP_HIT, o(5, SELL, "Limit", 1, 4110, "09:30:00", CANCELLED)])
        t = self.only()
        self.assertEqual(self.rows(t), [("partial", 4105, 1, 50), ("runner", 4090, 1, -100)])
        self.assertEqual([line.split("  ·  ")[1] for line, _ in self.said(self.editor(t))], ["Take profit 1", "Stop"])

    def test_three_exits(self):
        self.bring([o(1, BUY, "Market", 3, 4100, "09:00:00"), TP1, TP2, o(6, SELL, "Market", 1, 4112, "09:40:00")])
        self.assertEqual(self.rows(self.only()), [("partial", 4105, 1, 50), ("partial", 4110, 1, 100),
                                                  ("runner", 4112, 1, 120)])

    def test_a_single_exit_is_a_normal_trade(self):
        self.bring([IN, o(4, SELL, "Limit", 2, 4105, "09:20:00")])
        t = self.only()
        self.assertEqual((t.exits, t.pnl, self.editor(t).exits.active()), ([], 100, False))


class FromAFile(Case):
    def test_its_exits_say_imported(self):
        for read in (files.tradovate_fills, files.deepcharts, files.generic_trades):
            with self.subTest(read.__name__):
                (c,) = read([files.o(1, BUY, "Market", 2, 4100, "09:00:00"), files.o(2, SELL, "Market", 1, 4105, "09:20:00"),
                             files.o(3, SELL, "Market", 1, 4110, "09:30:00")])
                self.assertEqual(ti.save(self.db, [c], backup=False).failed, [])
                t = self.only()
                self.assertEqual(self.rows(t), [("partial", 4105, 1, 50), ("runner", 4110, 1, 100)])
                said = self.said(self.editor(t))
                self.assertEqual([source for _, source in said], ["Imported", "Imported"])
                self.assertTrue(said[0][0].startswith("9:20 am"), said)
                self.db.delete_trade(t.id)


class WhileOpen(Case):
    def half(self) -> Trade:
        self.opened(OPEN)
        self.bring(HALF, "09:25:00")
        t = self.only()
        self.assertTrue(t.is_open)
        return t

    def test_the_partials_so_far_then_the_rest(self):
        t = self.half()
        self.assertEqual(self.rows(t), [("partial", 4105, 1, 50)])
        self.assertEqual(self.said(self.editor(t))[0][1], "Screenshot")
        self.bring(HALF, "09:26:00")
        self.assertEqual(self.only(), t)
        for _ in range(2):
            self.bring(BOTH)
            now = self.only()
            self.assertEqual((now.id, now.is_open, self.rows(now), now.pnl),
                             (t.id, False, [("partial", 4105, 1, 50), ("runner", 4110, 1, 100)], 150))

    def test_first_read_after_a_partial(self):
        self.bring(HALF, "09:25:00")
        self.assertEqual(self.rows(self.only()), [("partial", 4105, 1, 50)])

    def test_saving_it_keeps_it_open(self):
        ed = self.editor(self.half())
        self.assertIn("Banked +$50.00 (+0.25R) so far", ed.exits.summary.text())
        ed.notes.setPlainText("made-up note")
        self.assertTrue(ed.save())
        t = self.only()
        self.assertEqual((t.is_open, t.notes, self.rows(t)), (True, "made-up note", [("partial", 4105, 1, 50)]))

    def test_one_you_changed_stays_and_the_rest_is_added(self):
        ed = self.editor(self.half())
        ed.exits._partials[0].pnl.setText("45")
        self.assertEqual(self.said(ed)[0][1], "")
        self.assertTrue(ed.save())
        self.bring(HALF, "09:27:00")
        self.assertEqual(self.rows(self.only()), [("partial", 4105, 1, 45)])
        for _ in range(2):
            self.bring(BOTH)
            t = self.only()
            self.assertEqual((self.rows(t), t.pnl, t.exits[-1].result),
                             ([("partial", 4105, 1, 45), ("runner", 4110, 1, 100)], 145, "tp"))
        self.assertEqual([source for _, source in self.said(self.editor(t))], ["", "Screenshot"])

    def test_one_you_typed_before_the_screenshot_isnt_doubled(self):
        t = self.opened(OPEN)
        t.exits = [TradeExit("partial", 4105, 1, 48, True)]
        self.db.save_trade(t)
        self.bring(HALF, "09:25:00")
        self.assertEqual(self.rows(self.only()), [("partial", 4105, 1, 48)])
        self.bring(BOTH)
        self.assertEqual(self.rows(self.only()), [("partial", 4105, 1, 48), ("runner", 4110, 1, 100)])

    def test_taken_out_stays_out(self):
        ed = self.editor(self.half())
        ed.exits.toggle.setChecked(False)
        self.assertTrue(ed.save())
        self.bring(HALF, "09:27:00")
        self.assertEqual(self.only().exits, [])
        self.bring(BOTH)
        self.assertEqual((self.only().exits, self.only().pnl), ([], 150))

    def test_what_doesnt_add_up_is_flagged(self):
        t = self.half()
        t.exits[0].size, t.needs_review = 2.0, False
        self.db.save_trade(t)
        self.bring(BOTH)
        t = self.only()
        self.assertEqual((self.rows(t), t.needs_review), ([("partial", 4105, 2, 50), ("runner", 4110, 1, 100)], True))


class ByHand(Case):
    def test_a_change_to_a_closed_trade_survives_a_screenshot(self):
        self.bring(BOTH)
        t = self.only()
        t.strategy = "Reversal"
        self.db.save_trade(t)
        ed = self.editor(self.only())
        ed.exits._partials[0].pnl.setText("45")
        self.assertTrue(ed.save())
        self.bring(BOTH)
        t = self.only()
        self.assertEqual((self.rows(t), t.pnl), ([("partial", 4105, 1, 45), ("runner", 4110, 1, 100)], 145))
        self.assertEqual([source for _, source in self.said(self.editor(t))], ["", "Screenshot"])

    def test_typed_exits_have_no_source(self):
        tid = self.db.save_trade(Trade(
            trade_date=DAY, symbol="MGC", strategy="Reversal", outcome="win", amount=150, entry_price=4100, contracts=2,
            exits=[TradeExit("partial", 4105, 1, 50, True), TradeExit("runner", 4110, 1, 100, True, "tp")]))
        self.assertEqual(self.said(self.editor(self.db.trade(tid))), [("", ""), ("", "")])


if __name__ == "__main__":
    unittest.main()
