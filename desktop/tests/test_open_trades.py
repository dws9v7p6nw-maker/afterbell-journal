"""Open trades (db.Trade.is_open, closing.py): a position synced while it is still open becomes a trade, and the next sync
after it closes (or a CSV file, or you) fills in how it ended. Never a second trade, never a made-up result.

Run (from anywhere):
    python -I -B -X utf8 -m unittest discover -s tests -p "test_open_trades.py" -v

Nothing here opens the live journal or the network: the data folder is a temporary one (see the modules the helpers come
from, which refuse to run otherwise). Every order below is made up. The expected numbers
are hand arithmetic: MGC makes $10 a point for each contract.
"""
from __future__ import annotations

import csv
import re
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
for _p in (str(TESTS), str(TESTS.parent)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import test_fill_review_dialog as dialogs  # noqa: E402  (first: it sets the data folder and the one QApplication)
import test_positions as files  # noqa: E402
from test_tracking import BUY, CANCELLED, DAY, SELL, WORKING, at, o, payload  # noqa: E402

import fill_review as fs  # noqa: E402
import import_view  # noqa: E402
import journal_view  # noqa: E402
import trade_import as ti  # noqa: E402
from db import CLOSED_MEANWHILE, DELETED_MEANWHILE, Database, Trade, TradeExit  # noqa: E402
from fill_review_view import NEW_TRADE, FillReviewDialog  # noqa: E402

setUpModule, tearDownModule = dialogs.setUpModule, dialogs.tearDownModule

ENTRY = o(1, BUY, "Market", 2, 4100, "09:00:00")
STOP = o(3, SELL, "Stop Loss", 2, 4090, "09:00:00", WORKING)
TARGET = o(2, SELL, "Take Profit", 2, 4110, "09:00:00", WORKING)
OPEN = [ENTRY, TARGET, STOP]
# One out at 4105, the other at 4110: $50 + $100.
OUT_1, OUT_2 = o(4, SELL, "Limit", 1, 4105, "09:20:00"), o(5, SELL, "Limit", 1, 4110, "09:30:00")
STOP_GONE, TARGET_GONE = STOP[:-2] + (OUT_2[5], CANCELLED), TARGET[:-2] + (OUT_1[5], CANCELLED)
CLOSED = [ENTRY, TARGET_GONE, STOP_GONE, OUT_1, OUT_2]


class Case(dialogs.DialogCase):
    def bring(self, orders, taken="16:00:00", busy=None, apply=True) -> FillReviewDialog:
        """A screenshot arrives (main.review_fills), and Apply is pressed on what its review offers by itself."""
        sent = payload(orders, taken)
        self.db.add_sightings(fs.sightings_of(fs.parse_payload(sent), fs.known_positions(self.db)))
        dialog = FillReviewDialog(self.db, sent, busy)
        self.addCleanup(dialog.deleteLater)
        if apply:
            dialog._apply()
        return dialog

    def only(self) -> Trade:
        (t,) = self.db.trades(open_too=True)
        return t

    def opened(self, orders=OPEN) -> Trade:
        self.bring(orders, "09:10:00")
        t = self.only()
        self.assertTrue(t.is_open)
        return t

    def assertClosed(self, t: Trade, entry=4100.0, contracts=2.0, exit_price=4107.5, at="09:30", pnl=150.0):
        self.assertEqual((t.is_open, t.entry_price, t.contracts, t.exit_price, t.exit_time, t.pnl),
                         (False, entry, contracts, exit_price, at, pnl))


# ---- the screenshot import ---------------------------------------------------------------------------------------------------

class ReadWhileOpen(Case):
    def test_created_open_with_what_its_orders_prove_and_no_result(self):
        t = self.opened()
        self.assertEqual((t.trade_date, t.trade_time, t.entry_price, t.contracts), (DAY, "09:00", 4100.0, 2.0))
        self.assertEqual((t.stop_price, t.target_price, t.risk_amount), (4090.0, 4110.0, 200.0))
        self.assertEqual((t.exit_price, t.exit_time, t.amount, t.r_multiple), (None, "", 0.0, None))

    def test_without_a_working_order_it_asks(self):
        dialog = self.bring([ENTRY])
        self.assertEqual(self.db.trades(open_too=True), [])
        (card,) = dialog.cards
        self.assertTrue(self.can_create(card))
        card.combo.setCurrentIndex(card.combo.findData(NEW_TRADE))
        dialog._apply()
        self.assertTrue(self.only().is_open)

    def test_twice_while_open_then_closed(self):
        tid = self.opened().id
        before = self.db.trade(tid)
        self.bring(OPEN, "09:15:00")
        self.assertEqual(self.only(), before)
        self.bring(CLOSED)
        t = self.only()
        self.assertEqual(t.id, tid)
        self.assertClosed(t)
        self.assertEqual([(x.kind, x.price, x.size, x.pnl) for x in t.exits],
                         [("partial", 4105.0, 1.0, 50.0), ("runner", 4110.0, 1.0, 100.0)])
        self.assertEqual([(x.price, x.qty, x.pnl, x.r) for x in self.db.track(tid).exits],
                         [(4105.0, 1.0, 50.0, 0.25), (4110.0, 1.0, 100.0, 0.5)])
        self.assertEqual((t.risk_amount, t.r_multiple), (200.0, 0.75))
        self.assertEqual(len(self.db.trade_fills(tid)), 3)
        # once more: nothing new, nothing changes
        self.bring(CLOSED)
        self.assertEqual(self.only(), t)
        self.assertEqual(len(self.db.trade_fills(tid)), 3)

    def test_what_you_cleared_is_not_filled_in_again(self):
        for opened in (True, False):
            for name in ("stop_price", "target_price"):
                with self.subTest(name, opened=opened):
                    for t in self.db.trades(open_too=True):
                        self.db.delete_trade(t.id)
                    if opened:
                        self.opened()
                    else:
                        self.bring(CLOSED)
                    t = self.only()
                    self.assertIsNotNone(getattr(t, name))
                    setattr(t, name, None)
                    self.db.save_trade(t)
                    self.bring(CLOSED)
                    self.assertEqual(self.bring(CLOSED).cards, [])
                    self.assertIsNone(getattr(self.only(), name))

    def test_what_you_left_unticked_is_not_filled_in_later(self):
        for first in (OPEN, CLOSED):
            with self.subTest(len(first)):
                for t in self.db.trades(open_too=True):
                    self.db.delete_trade(t.id)
                dialog = self.bring(first, "09:10:00" if first is OPEN else "16:00:00", apply=False)
                dialog.cards[0].boxes["target_price"].setChecked(False)
                dialog._apply()
                self.bring(CLOSED)
                self.assertEqual(self.bring(CLOSED).cards, [])
                self.assertIsNone(self.only().target_price)

    def test_a_blank_you_leave_on_a_read_trade_is_offered_once(self):
        self.bring([ENTRY, STOP_GONE, OUT_1, OUT_2])
        t = self.only()
        with self.db.conn:
            self.db.conn.execute("DELETE FROM trade_evidence WHERE state = 'offered'")   # read by an older version
        t.target_price = None
        self.db.save_trade(t)
        dialog = self.bring(CLOSED, apply=False)
        box = dialog.cards[0].boxes["target_price"]
        self.assertTrue(box.isChecked())
        for one in dialog.cards[0].boxes.values():
            one.setChecked(False)
        dialog._apply()
        self.assertEqual(self.bring(CLOSED).cards, [])

    def test_one_exit_is_no_list_of_partials(self):
        self.opened()
        self.bring([ENTRY, TARGET[:-2] + (OUT_2[5], "Filled"), STOP_GONE])
        self.assertClosed(self.only(), exit_price=4110.0, pnl=200.0)
        self.assertEqual(self.only().exits, [])

    def test_scaled_in_and_partly_out_between_screenshots(self):
        tid = self.opened().id
        more = o(6, BUY, "Market", 2, 4104, "09:12:00")
        self.bring([ENTRY, more, OUT_1, STOP], "09:25:00")
        t = self.only()
        self.assertTrue(t.is_open)
        self.assertEqual((t.id, t.entry_price, t.contracts), (tid, 4102.0, 4.0))
        out = o(7, SELL, "Market", 3, 4110, "09:40:00")
        self.bring([ENTRY, more, OUT_1, STOP_GONE, out])
        # (4105 - 4102) * 1 + (4110 - 4102) * 3 = 27 points
        self.assertClosed(self.only(), 4102.0, 4.0, 4108.75, "09:40", 270.0)

    def test_the_entry_row_has_left_the_table(self):
        tid = self.opened().id
        self.bring([OUT_1, OUT_2, STOP_GONE])
        self.assertEqual(self.only().id, tid)
        self.assertClosed(self.only())

    def test_flipped_the_other_way(self):
        tid = self.opened().id
        flip = o(6, SELL, "Market", 3, 4108, "09:20:00")
        stop = o(8, BUY, "Stop Loss", 1, 4115, "09:20:00", WORKING)
        self.bring([ENTRY, STOP_GONE, flip, stop], "09:25:00")
        self.assertClosed(self.db.trade(tid), exit_price=4108.0, at="09:20", pnl=160.0)
        (short,) = [t for t in self.db.trades(open_too=True) if t.id != tid]
        self.assertEqual((short.is_open, short.entry_price, short.contracts), (True, 4108.0, 1.0))
        back = o(9, BUY, "Market", 1, 4100, "09:50:00")
        self.bring([ENTRY, STOP_GONE, flip, stop[:-2] + (back[5], CANCELLED), back])
        self.assertEqual(len(self.db.trades()), 2)
        self.assertClosed(self.db.trade(short.id), 4108.0, 1.0, 4100.0, "09:50", 80.0)

    def test_closed_by_hand_first(self):
        t = self.opened()
        t.exit_time, t.exit_price, t.outcome, t.amount = "09:30", 4107.5, "win", 144.0   # (after commissions)
        self.db.close_trade(t)
        for orders in (CLOSED, [OUT_1, OUT_2, STOP_GONE]):
            self.bring(orders)
            self.assertClosed(self.only(), pnl=144.0)

    def test_deleted_while_open(self):
        self.db.delete_trade(self.opened().id)
        self.assertEqual(self.db.conn.execute("SELECT COUNT(*) FROM trade_evidence").fetchone()[0], 0)
        self.bring(CLOSED)   # a closed trade that isn't in the journal, like any other
        self.assertClosed(self.only())

    def test_deleted_while_its_exit_is_being_reviewed(self):
        tid = self.opened().id
        dialog = self.bring(CLOSED, apply=False)
        self.db.delete_trade(tid)
        dialog._apply()
        self.assertEqual(self.db.trades(open_too=True), [])
        self.assertIn("no longer exists", dialogs.BOXES[-1][-1])

    def test_only_the_exit_of_a_position_that_was_never_saved_makes_no_trade(self):
        self.bring(OPEN, "09:10:00", apply=False)   # the review was closed without Apply
        dialog = self.bring([o(5, SELL, "Market", 2, 4110, "09:30:00")])
        self.assertEqual(self.db.trades(open_too=True), [])
        self.assertIn("saw a long one open", self.texts(dialog))

    def test_what_you_typed_stays(self):
        t = self.opened()
        t.stop_price, t.notes = 4095.0, "made-up note"
        self.db.save_trade(t)
        self.bring(CLOSED)
        self.assertClosed(self.only())
        self.assertEqual((self.only().stop_price, self.only().notes), (4095.0, "made-up note"))
        self.assertIn("Stop loss stays 4095 (yours)", dialogs.BOXES[-1][-1])

    def test_another_position_cannot_close_it(self):
        tid = self.opened().id
        other = [o(11, SELL, "Market", 1, 4200, "12:00:00"), o(12, BUY, "Market", 1, 4190, "12:10:00")]
        (trip,) = fs.round_trips(fs.parse_payload(payload(other)).fills)
        with self.assertRaisesRegex(ValueError, "it is another trade"):
            fs.apply(self.db, tid, trip, set())
        self.assertTrue(self.only().is_open)

    def test_all_of_it_is_saved_or_nothing(self):
        before = self.opened()
        fills = [tuple(r) for r in self.db.trade_fills(before.id)]
        with mock.patch.object(Database, "save_track", side_effect=RuntimeError("the disk is full")):
            self.bring(CLOSED)
        self.assertIn("the disk is full", dialogs.BOXES[-1][-1])
        self.assertEqual(self.only(), before)
        self.assertEqual([tuple(r) for r in self.db.trade_fills(before.id)], fills)
        self.bring(CLOSED)
        self.assertClosed(self.only())


class NeverTheWrongTrade(Case):
    """Rows leave the table, orders fill further, and the next trade can look like the exit of the last one."""
    FLIP = o(6, SELL, "Market", 3, 4108, "09:20:00")
    SHORT_STOP = o(8, BUY, "Stop Loss", 1, 4115, "09:20:00", WORKING)

    def trades(self) -> list[tuple]:
        return [(t.trade_time, t.is_open, t.contracts, t.pnl) for t in self.db.trades(open_too=True)]

    def test_a_flip_whose_first_half_has_left_the_table(self):
        self.opened([o(1, BUY, "Market", 1, 4100, "09:00:00"), o(3, SELL, "Stop Loss", 1, 4090, "09:00:00", WORKING)])
        gone = o(3, SELL, "Stop Loss", 1, 4090, "09:20:00", CANCELLED)
        flip, stop = o(6, SELL, "Market", 2, 4108, "09:20:00"), self.SHORT_STOP
        for taken in ("09:25:00", "09:30:00"):
            self.bring([gone, flip, stop], taken)
            self.assertEqual(sorted(self.trades()), [("09:00", False, 1.0, 80.0), ("09:20", True, 1.0, 0.0)])

    def test_the_next_trade_is_not_its_exit(self):
        """It closed and its rows have all left the table: a trade the other way, as big, isn't how it closed."""
        before = self.opened()
        self.bring([o(21, SELL, "Limit", 2, 4150, "15:00:00"), o(22, BUY, "Stop", 2, 4160, "15:00:00", WORKING)])
        self.assertEqual(self.db.trade(before.id), before)

    def test_one_closed_by_hand_gives_its_exit_to_no_other_trade(self):
        t = self.opened()
        t.outcome, t.amount = "win", 77.0
        self.db.close_trade(t)
        before = self.db.trade(t.id)
        self.bring([o(21, SELL, "Limit", 2, 4150, "15:00:00"), o(22, BUY, "Stop", 2, 4160, "15:00:00", WORKING)])
        self.assertEqual(self.db.trade(t.id), before)

    def test_a_new_trade_after_one_whose_entry_row_is_gone(self):
        tid = self.opened().id
        self.bring(CLOSED)
        before = self.db.trade(tid)
        entry, stop = o(21, BUY, "Market", 2, 4112, "15:00:00"), o(22, SELL, "Stop", 2, 4100, "15:00:00", WORKING)
        self.bring([OUT_1, OUT_2, entry, stop])
        self.assertEqual(self.db.trade(tid), before)
        self.assertEqual(sorted(self.trades())[1:], [("15:00", True, 2.0, 0.0)])

    def test_the_new_trades_orders_stay_off_the_old_one(self):
        tid = self.opened([ENTRY, STOP]).id
        target = o(7, BUY, "Take Profit", 1, 4095, "09:20:00", WORKING)
        self.bring([ENTRY, STOP_GONE, self.FLIP, target, self.SHORT_STOP], "09:25:00")
        before = self.db.trade(tid), self.db.track(tid)
        self.bring([STOP_GONE, self.FLIP, target, self.SHORT_STOP], "09:30:00")
        self.assertEqual((self.db.trade(tid), self.db.track(tid)), before)
        self.assertIsNone(before[0].target_price)

    def test_more_came_out_than_went_in(self):
        """Added to between two screenshots, and that row has gone too: a trade of 3 can't be told from one of 2, so it asks."""
        before = self.opened([ENTRY, TARGET])
        dialog = self.bring([o(2, SELL, "Take Profit", 3, 4120, "09:30:00")])
        self.assertEqual(self.only(), before)
        self.assertIn(fs.TOO_BIG, self.texts(dialog))

    def test_its_stop_is_still_working(self):
        """The row that added to it has gone, and one contract is out: the fills look flat, but its stop says otherwise."""
        before = self.opened([o(1, BUY, "Market", 1, 4100, "09:00:00"),
                              o(3, SELL, "Stop Loss", 1, 4090, "09:00:00", WORKING)])
        dialog = self.bring([o(3, SELL, "Stop Loss", 1, 4090, "09:30:00", WORKING),
                            o(9, SELL, "Market", 1, 4110, "09:30:00")])
        self.assertEqual(self.only(), before)
        self.assertIn(fs.STILL_WORKING, self.texts(dialog))

    def test_fewer_contracts_than_its_stop_is_for(self):
        """The first rows of a cut-off table: what is listed isn't the whole position, so it isn't saved as one."""
        dialog = self.bring([o(5, BUY, "Market", 1, 4104, "09:12:00"),
                            o(3, SELL, "Stop Loss", 3, 4090, "09:12:00", WORKING)])
        self.assertEqual(self.db.trades(open_too=True), [])
        self.assertIn(fs.TOO_SMALL, self.texts(dialog))

    def test_a_flip_of_a_position_that_grew_unseen(self):
        """3 became 5, then one order sold 6: the fills shown make it a short of 3, its stop says 1."""
        before = self.opened([o(1, BUY, "Market", 3, 4100, "09:00:00"),
                              o(3, SELL, "Stop Loss", 3, 4090, "09:00:00", WORKING)])
        dialog = self.bring([o(6, SELL, "Market", 6, 4108, "15:00:00"),
                            o(8, BUY, "Stop Loss", 1, 4115, "15:00:00", WORKING)])
        self.assertEqual(self.only(), before)
        self.assertIn(fs.SIZE_UNSURE, self.texts(dialog))

    def test_a_row_in_the_middle_that_was_cut_off_before(self):
        tid = self.opened().id
        more, again = o(5, BUY, "Market", 1, 4101, "09:12:00"), o(6, BUY, "Market", 1, 4104, "09:14:00")
        self.bring([again, STOP], "09:15:00")
        self.bring([ENTRY, more, again, STOP_GONE, o(9, SELL, "Market", 4, 4110, "09:40:00")])
        self.assertEqual(self.only().id, tid)
        self.assertClosed(self.only(), 4101.25, 4.0, 4110.0, "09:40", 350.0)

    def test_the_clocks_changed_before_the_next_screenshot(self):
        self.bring([r[:5] + (at("10:00:00"), r[6]) for r in OPEN], "10:10:00")
        tid = self.only().id
        later = [o(6, SELL, "Market", 2, 4120, "14:00:00"), o(7, BUY, "Market", 2, 4119, "14:10:00")]
        self.bring(CLOSED + later)      # the same orders, now shown an hour earlier
        self.assertClosed(self.db.trade(tid))

    def test_an_entry_that_fills_further(self):
        one = [o(1, BUY, "Limit", 1, 4100, "09:00:00"), o(3, SELL, "Stop Loss", 1, 4090, "09:00:00", WORKING)]
        tid = self.opened(one).id
        self.bring([o(1, BUY, "Limit", 3, 4100, "09:03:00"), STOP], "09:15:00")
        self.assertEqual(self.trades(), [("09:00", True, 3.0, 0.0)])
        self.bring([STOP_GONE, o(9, SELL, "Market", 3, 4110, "09:30:00")])
        self.assertEqual(self.only().id, tid)
        self.assertClosed(self.only(), 4100.0, 3.0, 4110.0, "09:30", 300.0)

    def test_the_exit_of_a_trade_that_is_not_listed_is_no_part_of_the_next_one(self):
        """A cut-off table: 3 bought back to close a short, then 3 bought. It reads as a long of 6, its stop says 3."""
        dialog = self.bring([o(5, BUY, "Market", 3, 4095, "09:14:00"), o(6, BUY, "Market", 3, 4091, "09:21:00"),
                            o(7, SELL, "Stop Loss", 3, 4081, "09:21:00", WORKING),
                            o(8, SELL, "Take Profit", 3, 4111, "09:21:00", WORKING)])
        self.assertEqual(self.db.trades(open_too=True), [])
        self.assertIn(fs.TOO_MANY, self.texts(dialog))

    def test_a_flip_whose_first_half_was_never_read_is_not_all_one_trade(self):
        """Short 2, then one order bought 3: with the first row gone it reads as a long of 3, its stop says 1."""
        dialog = self.bring([o(6, BUY, "Market", 3, 4108, "09:20:00"),
                            o(8, SELL, "Stop Loss", 1, 4095, "09:20:00", WORKING)])
        self.assertEqual(self.db.trades(open_too=True), [])
        self.assertIn(fs.TOO_MANY, self.texts(dialog))

    def test_a_stop_from_before_its_entry_is_of_something_older(self):
        """Long 3, rows gone. 1 out and 1 back in, then 1 more: it reads as a closed short and a new long of 1."""
        self.bring([o(5, SELL, "Limit", 1, 4097, "09:23:00"), o(6, BUY, "Market", 1, 4091, "09:32:00"),
                   o(7, BUY, "Market", 1, 4086, "09:45:00"), o(3, SELL, "Take Profit", 4, 4124, "09:45:00", WORKING)])
        self.assertEqual(self.db.trades(open_too=True), [])

    def test_one_stop_for_each_entry_is_a_stop_for_all_of_it(self):
        self.bring([ENTRY, STOP, o(5, BUY, "Market", 1, 4104, "09:12:00"),
                   o(7, SELL, "Stop Loss", 1, 4094, "09:12:00", WORKING)])
        self.assertEqual(self.trades(), [("09:00", True, 3.0, 0.0)])

    def test_the_next_trade_is_not_added_to_one_that_closed_unseen(self):
        """3 were held and 1 came out unseen. 1 more, 3 out (flat), then 3 again: it reads as 4 still held."""
        before = self.opened([o(1, BUY, "Market", 3, 4100, "09:00:00"),
                              o(3, SELL, "Stop Loss", 3, 4090, "09:00:00", WORKING)])
        dialog = self.bring([o(11, BUY, "Market", 1, 4102, "12:00:00"), o(12, SELL, "Limit", 3, 4122, "12:10:00"),
                            o(13, BUY, "Market", 3, 4130, "12:20:00"),
                            o(14, SELL, "Stop Loss", 3, 4115, "12:20:00", WORKING)])
        self.assertEqual(self.only(), before)
        self.assertIn(fs.TOO_MANY, self.texts(dialog))

    def test_what_was_cleared_or_left_unticked_stays_blank(self):
        dialog = self.bring(OPEN, "09:10:00", apply=False)
        dialog.cards[0].boxes["stop_price"].setChecked(False)
        dialog._apply()
        t = self.only()
        t.target_price = None
        self.db.save_trade(t)
        self.bring(CLOSED)
        self.assertClosed(self.only())
        self.assertEqual((self.only().stop_price, self.only().target_price), (None, None))
        self.assertIn("Stop loss stays blank, as you left it", dialogs.BOXES[-1][-1])

    def test_a_stop_moved_while_open_is_kept(self):
        tid = self.opened().id
        (card,) = self.bring([ENTRY, TARGET, o(3, SELL, "Stop Loss", 2, 4098, "09:12:00", WORKING)], "09:15:00").cards
        self.assertEqual(card.p.status, fs.CLEAR)
        track = self.db.track(tid)
        self.assertEqual((track.stop, track.final[0].price, track.moved), (4090.0, 4098.0, True))
        self.assertEqual(self.only().stop_price, 4090.0)


# ---- the trade editor ---------------------------------------------------------------------------------------------

class InTheEditor(Case):
    def editor(self, trade: Trade) -> journal_view.TradeEditor:
        ed = journal_view.TradeEditor(self.db)
        self.addCleanup(ed.deleteLater)
        ed.load(trade)
        return ed

    def test_saved_open_stays_open_without_a_result_being_asked(self):
        t = self.opened()
        ed = self.editor(t)
        ed.notes.setPlainText("made-up note")
        self.assertTrue(ed.save())
        self.assertEqual((self.only().is_open, self.only().notes), (True, "made-up note"))

    def test_its_empty_exit_time_shows_no_example(self):
        t = self.opened()
        ed = self.editor(t)
        self.assertEqual((ed.exit_time.text(), ed.exit_time.placeholderText()), ("", ""))
        self.bring(CLOSED)
        ed.load(self.only())
        self.assertEqual(ed.exit_time.placeholderText(), "10:45 am")

    def test_a_result_closes_it(self):
        t = self.opened()
        ed = self.editor(t)
        ed._set_outcome("win")
        with mock.patch.object(journal_view.QMessageBox, "question", return_value=dialogs.QMessageBox.No):
            self.assertFalse(ed.save())               # now what a closed trade needs is asked: its amount
        self.assertTrue(self.only().is_open)
        t.strategy = "Reversal"
        self.db.save_trade(t)
        ed = self.editor(self.only())
        ed._set_outcome("win")
        ed.amount.setText("144")
        self.assertTrue(ed.save())
        self.assertEqual((self.only().is_open, self.only().pnl), (False, 144.0))

    def test_the_runners_price_follows_its_level_unless_it_really_closed_elsewhere(self):
        for price, target, then in ((110, 110, 115), (None, None, 115), (109.5, 110, 109.5)):
            with self.subTest(price=price, target=target):
                tid = self.db.save_trade(Trade(
                    trade_date="2026-11-20", symbol="MGC", contract="MGCZ2026", strategy="Reversal", outcome="win", amount=150, entry_price=100,
                    stop_price=90, target_price=target, contracts=2, risk_amount=200,
                    exits=[TradeExit("partial", 105, 1, 50, True), TradeExit("runner", price, 1, 100, True, "tp")]))
                ed = self.editor(self.db.trade(tid))
                self.assertTrue(ed.save())
                self.assertEqual(self.db.trade(tid).exits[1].price, price)
                ed.target.setText("115")
                self.assertTrue(ed.save())
                self.assertEqual(self.db.trade(tid).exits[1].price, then)

    def test_a_result_taken_back_keeps_it_open(self):
        t = self.opened()
        t.strategy = "Reversal"
        self.db.save_trade(t)
        ed = self.editor(self.only())

        def picked() -> tuple:
            return ed._outcome(), ed.amount.text(), "Saving will close" in ed.pnl_info.text(), ed._stays_open()

        def clear():
            next(b for b in ed.exit_outcome.findChildren(dialogs.QPushButton) if b.text() == "Clear").click()

        ed.win_btn.click()
        self.assertEqual(picked(), ("win", "", True, False))
        ed.win_btn.click()
        self.assertEqual(picked(), ("", "", False, True))
        ed.exit_outcome.set_value("Hit Take Profit")
        ed._refresh_pnl()
        self.assertEqual(ed.amount.text(), "200.00")
        clear()
        self.assertEqual(picked(), ("", "", False, True))
        ed.exits.toggle.click()
        ed.exits._partials[0].pnl.setText("50")
        ed.exits.runner.pnl.setText("20")
        self.assertIn("saving will close this trade", ed.subtitle.text())
        ed.exits.toggle.click()
        self.assertEqual(picked(), ("", "", False, True))
        self.assertEqual(ed.subtitle.text(), "Unsaved changes")
        self.assertTrue(ed.save())
        self.assertTrue(self.only().is_open)
        ed = self.editor(self.only())
        ed.amount.setText("50")                       # typed by you: it stays, and the form says what it does
        self.assertEqual(picked(), ("", "50", True, False))

    def test_a_trade_closed_while_it_was_open_here_is_never_written_over(self):
        ed = self.editor(self.opened())
        ed.notes.setPlainText("typed meanwhile")
        self.assertTrue(ed.dirty)
        self.bring(CLOSED, busy=None)
        with mock.patch.object(journal_view.QMessageBox, "warning") as said:
            self.assertFalse(ed.save())
        self.assertIn(CLOSED_MEANWHILE, said.call_args[0][2])
        self.assertClosed(self.only())

    def deleted_while_open_here(self, tagged: bool) -> tuple[journal_view.TradeEditor, int]:
        """A closed trade is open in the editor with a note typed; meanwhile its row is taken out of the journal (a
        plain DELETE, as nothing else here goes through the editor)."""
        tid = self.db.save_trade(Trade(
            trade_date="2026-11-20", symbol="MGC", contract="MGCZ2026", strategy="Reversal", outcome="win", amount=100,
            entry_price=4100, stop_price=4090, target_price=4110, contracts=1, risk_amount=100,
            tag_ids={self.db.tags()[0].id} if tagged else set()))
        ed = self.editor(self.db.trade(tid))
        ed.notes.setPlainText("typed meanwhile")
        with self.db.conn:
            self.db.conn.execute("DELETE FROM trades WHERE id = ?", (tid,))
        return ed, tid

    def test_a_trade_deleted_meanwhile_says_so_and_saves_nothing(self):
        for tagged in (True, False):   # with a tag the child rows used to fail; without one nothing was said at all
            with self.subTest(tagged=tagged):
                ed, tid = self.deleted_while_open_here(tagged)
                with mock.patch.object(journal_view.QMessageBox, "warning") as said:
                    self.assertFalse(ed.save())
                self.assertEqual(said.call_args[0][1], "Not saved")
                self.assertIn(DELETED_MEANWHILE, said.call_args[0][2])
                self.assertIsNone(self.db.trade(tid))
                self.assertEqual(ed.notes.toPlainText(), "typed meanwhile")   # still there to be copied
                self.assertEqual(self.db.conn.execute("SELECT COUNT(*) FROM trade_tags WHERE trade_id = ?",
                                                      (tid,)).fetchone()[0], 0)

    def test_saving_a_deleted_trade_is_refused_by_the_database_too(self):
        ed, tid = self.deleted_while_open_here(tagged=False)
        with self.assertRaisesRegex(ValueError, re.escape(DELETED_MEANWHILE)):
            self.db.save_trade(ed.collect())
        self.assertEqual(self.db.trades(open_too=True), [])

    def test_remembering_what_was_left_unticked_on_a_deleted_trade_does_nothing(self):
        tid = self.db.save_trade(Trade(trade_date="2026-11-20", symbol="MGC", outcome="win", amount=100))
        self.db.delete_trade(tid)
        self.db.set_offered(tid, ["stop_price"])   # the screenshot import's Apply, for a card whose trade went meanwhile
        self.assertEqual(self.db.conn.execute("SELECT COUNT(*) FROM trade_evidence").fetchone()[0], 0)

    def test_a_screenshot_leaves_a_trade_with_unsaved_changes_alone(self):
        t = self.opened()
        self.bring(CLOSED, busy=t.id)
        self.assertEqual(self.only(), t)

    def test_opening_and_saving_one_that_closed_in_parts_changes_nothing(self):
        t = self.opened()
        t.strategy = "Reversal"
        self.db.save_trade(t)
        self.bring(CLOSED)
        before = self.only()
        ed = self.editor(before)
        self.assertFalse(ed.dirty)
        self.assertTrue(ed.save())
        self.assertEqual(self.only(), before)


# ---- everything else that reads trades ----------------------------------------------------------------------------

class LeftOut(Case):
    def test_of_every_count_list_and_answer_until_it_closes(self):
        self.opened()
        db, month = self.db, (2026, 12)

        def seen() -> dict:
            out = Path(dialogs.WORK) / "export.csv"
            db.export_csv(str(out))
            with open(out, encoding="utf-8-sig", newline="") as f:
                exported = len(list(csv.reader(f))) - 1
            return {"trades": len(db.trades()), "years": len(db.years()), "months": len(db.month_counts(month[0])),
                    "to review": len(db.trades("WHERE needs_review = 1")), "symbols": sum(db.symbol_usage().values()),
                    "accounts": sum(db.account_usage().values()), "export": exported}
        self.assertEqual(set(seen().values()), {0}, seen())
        self.assertEqual(ti.unfinished_count(db), 0)
        self.assertEqual(len(db.trades_in_month(*month)), 1)   # the Journal's list has it
        self.bring(CLOSED)
        self.assertEqual(set(seen().values()), {1}, seen())

    def test_of_the_months_result(self):
        self.opened()
        view = journal_view.JournalView(self.db)
        self.addCleanup(view.deleteLater)
        view.show_month(2026, 12)
        self.assertEqual(view.list.count(), 1)
        row = view.list.itemWidget(view.list.item(0))
        self.assertIn("Open", [label.text() for label in row.findChildren(dialogs.QLabel)])
        self.assertIn("1 open", " ".join(label.text() for label in view.findChildren(dialogs.QLabel)))

    def test_the_rest_of_the_app_never_saves_an_open_trade_as_closed(self):
        t = self.opened()
        t.is_open = False
        with self.assertRaisesRegex(ValueError, "still open"):
            self.db.save_trade(t)
        self.assertTrue(self.only().is_open)

    def test_a_backup_has_it(self):
        self.opened()
        copy = Path(dialogs.WORK) / "open-trade-backup.db"
        self.db.backup_to(copy)
        kept = Database(copy)
        self.addCleanup(kept.conn.close)
        self.assertEqual(kept.trades(open_too=True), self.db.trades(open_too=True))


# ---- closed by a CSV file -----------------------------------------------------------------------------------------

class FileCase(Case):
    def file(self, route, orders) -> tuple:
        """What a route of test_positions hands to the import: (the table, its format, the other choices)."""
        taken = []
        real = ti.parse
        with mock.patch.object(ti, "parse", side_effect=lambda table, fmt, **how: taken.append((table, fmt, how))
                               or real(table, fmt, **how)):
            route(orders)
        return taken[0]

    def preview(self, route, orders, **more) -> ti.Preview:
        table, fmt, how = self.file(route, orders)
        return ti.preview(table, fmt, self.db, **how, **more)


class ClosedByAFile(FileCase):
    ROUTES = files.ROUTES[1:]   # (the first is the screenshot import)

    def fresh(self):
        super().setUp()
        return self.opened()

    def test_every_kind_of_file_closes_it_and_never_makes_a_second_trade(self):
        for route in self.ROUTES:
            for ticked in (False, True):
                with self.subTest(route.__name__, ticked=ticked):
                    tid = self.fresh().id
                    pv = self.preview(route, CLOSED)
                    (c,) = pv.candidates
                    self.assertIsNotNone(c.update, c.reason)
                    self.assertIsNotNone(c.update.closes, c.update.nothing)
                    c.include = ticked
                    saved = ti.save(self.db, pv.candidates, backup=False, updates=[] if ticked else [c.update])
                    self.assertEqual((saved.trade_ids, saved.updated_ids, saved.update_skipped), ([], [tid], []))
                    self.assertEqual(saved.closed_ids, [tid])
                    self.assertClosed(self.only())
                    self.assertEqual(self.only().stop_price, 4090.0)
                    self.assertEqual(sum(r["qty"] for r in self.db.trade_fills(tid)), 4)
                    # neither the file again nor a later sync finds anything new
                    again = self.preview(route, CLOSED)
                    self.assertEqual([c.status for c in again.candidates], [ti.DUPLICATE])
                    before = self.only()
                    self.bring(CLOSED)
                    self.assertEqual(self.only().pnl, before.pnl)
                    self.assertEqual(sum(r["qty"] for r in self.db.trade_fills(tid)), 4)

    def test_a_file_that_starts_after_its_entry(self):
        for route in (files.tradovate_fills, files.tradovate_orders, files.generic_fills):
            with self.subTest(route.__name__):
                tid = self.fresh().id
                pv = self.preview(route, [OUT_1, OUT_2])
                (c,) = pv.candidates
                ti.save(self.db, pv.candidates, backup=False, updates=[c.update])
                self.assertEqual(self.only().id, tid)
                self.assertClosed(self.only())

    def test_the_window_too_reads_a_file_that_starts_after_its_entry(self):
        """The Import window builds its own preview: it has to know the trade is open as well, or the file's first
        exits read as a short of their own, and every trade after them is paired wrong."""
        later = [o(6, BUY, "Market", 2, 4120, "10:00:00"), o(7, SELL, "Market", 2, 4125, "10:30:00")]   # +$100
        for route in (files.tradovate_fills, files.tradovate_orders):
            with self.subTest(route.__name__):
                tid = self.fresh().id
                table, _fmt, _how = self.file(route, [OUT_1, OUT_2, *later])
                dlg = import_view.ImportDialog(self.db, table, "tradovate")
                self.addCleanup(dlg.deleteLater)
                self.assertEqual(dlg.fill_in.text(), "Close 1 trade still open in your journal")
                self.assertEqual([(c.direction, c.entry_price, c.include) for _tick, c in dlg._ticks],
                                 [("long", 4100.0, False), ("long", 4120.0, True)])
                with mock.patch.object(import_view.QMessageBox, "information"), \
                        mock.patch.object(import_view.QMessageBox, "warning"):
                    dlg._import()
                first, second = sorted(self.db.trades(open_too=True), key=lambda t: t.trade_time)
                self.assertEqual(first.id, tid)
                self.assertClosed(first)
                self.assertEqual((second.is_open, second.entry_price, second.exit_price, second.pnl),
                                 (False, 4120.0, 4125.0, 100.0))

    def test_a_file_saved_to_another_account_does_not_go_on_with_it(self):
        """The same contract, open on one journal account (a Paper trade, say) and traded the other way round on another
        account in the file: that is a trade of its own, never the open one's exit."""
        short = [o(6, SELL, "Market", 1, 4120, "10:00:00"), o(7, BUY, "Market", 1, 4115, "10:30:00")]   # +$50
        t = self.opened()
        other = self.db.add_account("Real", 50000)
        pv = self.preview(files.tradovate_fills, short, account_ids={files.ACCOUNT: other})
        self.assertEqual([(c.status, c.direction, c.entry_price, c.exit_price, c.include) for c in pv.candidates],
                         [(ti.NEW, "short", 4120.0, 4115.0, True)])
        ti.save(self.db, pv.candidates, {files.ACCOUNT: other}, backup=False)
        self.assertEqual(self.db.trade(t.id), t)
        (made,) = [x for x in self.db.trades(open_too=True) if x.id != t.id]
        self.assertEqual((made.account_id, made.entry_price, made.exit_price, made.pnl), (other, 4120.0, 4115.0, 50.0))
        # saved to the account it is open on, the file goes on with the open trade (and doesn't end flat then)
        pv = self.preview(files.tradovate_fills, short, account_ids={files.ACCOUNT: t.account_id})
        self.assertEqual([(c.status, c.direction, c.entries[0].price) for c in pv.candidates],
                         [(ti.OPEN, "long", 4100.0)])

    def test_the_window_reads_the_file_again_for_the_account_picked(self):
        short = [o(6, SELL, "Market", 1, 4120, "10:00:00"), o(7, BUY, "Market", 1, 4115, "10:30:00")]
        t = self.opened()
        other = self.db.add_account("Real", 50000)
        table, _fmt, _how = self.file(files.tradovate_fills, short)
        dlg = import_view.ImportDialog(self.db, table, "tradovate")
        self.addCleanup(dlg.deleteLater)
        rows = lambda: [(c.direction, c.entry_price, c.include) for _tick, c in dlg._ticks]  # noqa: E731
        self.assertEqual(rows(), [])   # on the open trade's account the file goes on with it, and doesn't end flat
        box = dlg._account_boxes[files.ACCOUNT]
        box.setCurrentIndex(box.findData(other))
        self.assertEqual(rows(), [("short", 4120.0, True)])
        self.assertNotIn("doesn’t end flat", dlg.warnings.text())
        with mock.patch.object(import_view.QMessageBox, "information"),                 mock.patch.object(import_view.QMessageBox, "warning"):
            dlg._import()
        self.assertEqual(self.db.trade(t.id), t)
        (made,) = [x for x in self.db.trades(open_too=True) if x.id != t.id]
        self.assertEqual((made.account_id, made.entry_price, made.exit_price, made.pnl), (other, 4120.0, 4115.0, 50.0))

    def test_a_file_made_while_it_was_open_closes_nothing(self):
        t = self.opened()
        pv = self.preview(files.tradovate_fills, [ENTRY, OUT_1])
        ti.save(self.db, pv.candidates, backup=False, updates=[c.update for c in pv.candidates if c.update])
        self.assertEqual(self.only(), t)

    def test_one_made_after_a_flip_leaves_the_new_trade_alone(self):
        flip = o(2, SELL, "Market", 3, 4105, "09:10:00")
        stop = o(3, BUY, "Stop Loss", 1, 4115, "09:10:00", WORKING)
        for route in self.ROUTES:
            with self.subTest(route.__name__):
                super().setUp()
                self.bring([ENTRY, flip, stop], "09:25:00")
                (short,) = [t for t in self.db.trades(open_too=True) if t.is_open]
                pv = self.preview(route, [ENTRY, flip])
                ti.save(self.db, pv.candidates, backup=False, updates=[c.update for c in pv.candidates if c.update])
                self.assertEqual(self.db.trade(short.id), short)

    def test_a_file_that_cant_show_what_is_still_open_asks_first(self):
        """2 of 3 are out. A file of closed pairs looks the same as if that was all of it."""
        partly = [o(1, BUY, "Market", 3, 4100, "09:00:00"), OUT_1, OUT_2]
        for route in (files.tradovate_performance, files.tradovate_positions):
            with self.subTest(route.__name__):
                tid = self.fresh().id
                table, _fmt, _how = self.file(route, partly)
                dlg = import_view.ImportDialog(self.db, table, "tradovate")
                self.addCleanup(dlg.deleteLater)
                self.assertFalse(dlg.fill_in.isChecked())
                self.assertIn("only if you’re out of the whole position", dlg.fill_in.text())
                self.assertEqual((dlg.rows.item(0, import_view.C_STATUS).text(), dlg.go.isEnabled()),
                                 (import_view.OPEN_HERE, False))
                (tick, _c), = dlg._ticks
                self.assertEqual((dlg.go.text(), tick.toolTip()),       # the way forward
                                 ("Close 0 trades", "Use the box above the list to close this trade"))
                dlg.fill_in.setChecked(True)
                self.assertEqual((dlg.rows.item(0, import_view.C_STATUS).text(), dlg.go.text()),
                                 (import_view.CLOSES_IT, "Close 1 trade"))
                # ticked by mistake: the next sync that sees the rest of it puts it right
                with mock.patch.object(import_view.QMessageBox, "information"):
                    dlg._import()
                last = o(9, SELL, "Market", 1, 4103, "09:40:00")
                self.bring(partly + [last, STOP_GONE])
                self.assertEqual((self.only().id, self.only().pnl, self.only().contracts), (tid, 180.0, 3.0))

    def test_one_it_was_added_to_since_is_still_that_trade(self):
        """Its average price has moved a long way by the time it closed: what it opened with tells."""
        for route in self.ROUTES:
            with self.subTest(route.__name__):
                tid = self.fresh().id
                more = [o(6, BUY, "Market", 2, 4125, "10:00:00"), o(7, SELL, "Market", 4, 4130, "10:30:00")]
                pv = self.preview(route, [ENTRY, *more])
                ti.save(self.db, pv.candidates, backup=False, updates=[c.update for c in pv.candidates if c.update])
                self.assertEqual(self.only().id, tid)
                self.assertClosed(self.only(), 4112.5, 4.0, 4130.0, "10:30", 700.0)

    def test_the_trade_before_it_is_not_taken_for_it(self):
        """A short just before it, at the price it has now, isn't in the journal. The file has both."""
        before = [o(1, SELL, "Market", 1, 4103, "09:22:00"), o(2, BUY, "Market", 1, 4100, "09:29:00")]
        entries = [o(3, SELL, "Market", 3, 4101, "09:34:00"), o(4, SELL, "Market", 1, 4109, "09:40:00")]
        stop = o(5, BUY, "Stop Loss", 4, 4116, "09:40:00", WORKING)
        for route in (files.tradovate_performance, files.tradovate_positions, files.deepcharts, files.generic_trades):
            with self.subTest(route.__name__):
                Case.setUp(self)
                self.bring([*before, *entries, stop], "09:42:00")
                tid = self.only().id
                pv = self.preview(route, [*before, *entries, o(6, BUY, "Limit", 1, 4109, "09:45:00")])
                ti.save(self.db, pv.candidates, backup=False)
                self.assertEqual([t.trade_time for t in self.db.trades(open_too=True) if t.id != tid], ["09:22"])

    def test_never_when_a_sync_saw_it_open_after_the_files_last_exit(self):
        self.opened()
        more, stop = o(6, BUY, "Market", 1, 4104, "09:12:00"), o(3, SELL, "Stop Loss", 1, 4090, "09:30:00", WORKING)
        self.bring([ENTRY, more, OUT_1, OUT_2, stop], "09:35:00", apply=False)   # (the review was closed without Apply)
        (c,) = self.preview(files.tradovate_performance, [ENTRY, OUT_1, OUT_2]).candidates
        self.assertIsNone(c.update.closes)
        self.assertIn("still open when it was last seen", c.update.nothing)

    def test_not_while_it_has_unsaved_changes(self):
        t = self.opened()
        (c,) = self.preview(files.tradovate_fills, CLOSED, busy_id=t.id).candidates
        self.assertIsNone(c.update.closes)
        self.assertIn("unsaved changes", c.update.nothing)

    def test_one_closed_while_the_preview_was_open_is_left_alone(self):
        self.opened()
        (c,) = self.preview(files.tradovate_fills, CLOSED).candidates
        self.bring(CLOSED)
        before = self.only()
        saved = ti.save(self.db, [c], backup=False, updates=[c.update])
        self.assertEqual((saved.updated_ids, len(saved.update_skipped)), ([], 1))
        self.assertEqual(self.only(), before)

    def test_the_window_says_so_and_offers_no_second_trade(self):
        self.opened()
        table, _fmt, _how = self.file(files.tradovate_fills, CLOSED)
        dlg = import_view.ImportDialog(self.db, table, "tradovate")
        self.addCleanup(dlg.deleteLater)
        self.assertEqual(dlg.fill_in.text(), "Close 1 trade still open in your journal")
        ((tick, c),) = dlg._ticks
        self.assertEqual((tick.isEnabled(), c.include, dlg.go.isEnabled()), (False, False, True))
        self.assertIn("Closed in 2 exits at 4107.5", dlg._status_tip(c))
        with mock.patch.object(import_view.QMessageBox, "information") as said, \
                mock.patch.object(import_view.QMessageBox, "warning", said):
            dlg._import()
        self.assertIn("was still open in your journal. Closed in 2 exits", said.call_args[0][2])
        self.assertClosed(self.only())


class StartedByAFile(FileCase):
    """A file that only lists closed pairs was imported while some of the trade was still open, before any sync had it.
    The journal has it as a closed trade of 1 then. A later sync goes on with that trade: it never makes a second one."""
    ROUTES = (files.tradovate_performance, files.tradovate_positions, files.deepcharts, files.generic_trades)
    LEFT = [ENTRY, OUT_1, o(3, SELL, "Stop Loss", 1, 4090, "09:20:00", WORKING)]

    def started(self, route=files.tradovate_performance) -> Trade:
        """A new journal with what a file of `route` made of the first pair."""
        self.setUp()
        ti.save(self.db, self.preview(route, [ENTRY, OUT_1]).candidates, backup=False)
        t = self.only()
        self.assertEqual((t.is_open, t.contracts, t.pnl), (False, 1.0, 50.0))
        return t

    def held(self, trade_id: int) -> tuple:
        rows = self.db.trade_fills(trade_id)
        return tuple(sum(r["qty"] for r in rows if r["side"] == side) for side in (BUY, SELL))

    def test_the_sync_goes_on_with_it_and_closes_it(self):
        for route in self.ROUTES:
            with self.subTest(route.__name__):
                tid = self.started(route).id
                (card,) = self.bring(self.LEFT, "09:25:00").cards
                self.assertEqual((card.trade_id(), self.can_create(card)), (tid, True))
                self.assertIn("still open in these fills", dialogs.BOXES[-1][-1])
                t = self.only()
                self.assertEqual((t.id, t.contracts, t.stop_price, t.pnl), (tid, 2.0, 4090.0, 50.0))
                self.assertEqual(self.held(tid), (2, 1))
                self.assertEqual(self.bring(self.LEFT, "09:26:00").cards, [])   # nothing new, nothing asked
                self.bring(CLOSED)
                self.assertEqual((self.only().id, self.held(tid)), (tid, (2, 2)))
                self.assertClosed(self.only())
                # neither the whole file nor another sync finds anything new
                self.assertEqual([c.status for c in self.preview(route, CLOSED).candidates], [ti.DUPLICATE])
                self.bring(CLOSED)
                self.assertEqual((self.only().pnl, self.held(tid)), (150.0, (2, 2)))

    def test_the_whole_of_it_in_a_later_file_is_said(self):
        for route in self.ROUTES:
            with self.subTest(route=route.__name__):
                before = self.started(route)
                (c,) = self.preview(route, CLOSED).candidates
                self.assertEqual((c.status, c.include), (ti.DUPLICATE, False))
                self.assertIn("imported before all of it had closed", c.update.nothing)
                self.db.save_trade(replace(before, amount=150.0))      # corrected
                self.assertIsNone(self.preview(route, CLOSED).candidates[0].update)

    def test_added_to_and_partly_out_again_before_it_closes(self):
        tid = self.started().id
        self.bring(self.LEFT, "09:25:00")
        more, out = o(6, BUY, "Market", 2, 4104, "09:30:00"), o(7, SELL, "Limit", 1, 4106, "09:35:00")
        stop = o(3, SELL, "Stop Loss", 2, 4090, "09:35:00", WORKING)
        (card,) = self.bring([ENTRY, OUT_1, more, out, stop], "09:36:00").cards
        self.assertEqual((card.trade_id(), self.only().contracts), (tid, 3.0))
        last = o(8, SELL, "Market", 2, 4110, "09:40:00")
        self.bring([ENTRY, OUT_1, more, out, last, o(3, SELL, "Stop Loss", 2, 4090, "09:40:00", CANCELLED)])
        # bought 2 @ 4100 and 2 @ 4104; sold at 4105, 4106, 4110, 4110: 23 points
        self.assertClosed(self.only(), 4102.0, 3.0, 4107.75, "09:40", 230.0)

    def test_closed_before_the_next_sync(self):
        for route in self.ROUTES:
            with self.subTest(route.__name__):
                tid = self.started(route).id
                self.bring(CLOSED)
                self.assertEqual((self.only().id, self.held(tid)), (tid, (2, 2)))
                self.assertClosed(self.only())

    def test_its_entry_row_has_left_the_table_when_it_closes(self):
        tid = self.started().id
        self.bring(self.LEFT, "09:25:00")
        self.bring([OUT_1, OUT_2, STOP_GONE])
        self.assertEqual(self.only().id, tid)
        self.assertClosed(self.only())

    def test_another_one_is_made_only_when_you_choose_it(self):
        first = self.started()
        dialog = self.bring(self.LEFT, "09:25:00", apply=False)
        (card,) = dialog.cards
        card.combo.setCurrentIndex(card.combo.findData(NEW_TRADE))
        dialog._apply()
        self.assertEqual(self.db.trade(first.id), first)
        self.assertEqual([t.is_open for t in self.db.trades(open_too=True) if t.id != first.id], [True])

    def test_on_another_account_it_is_yours_to_say(self):
        t = self.started()
        t.account_id = next(a.id for a in self.db.accounts() if a.id != t.account_id)
        self.db.save_trade(t)
        (card,) = self.bring(self.LEFT, "09:25:00").cards
        self.assertEqual((card.trade_id(), self.only()), (None, t))
        self.assertGreaterEqual(card.combo.findData(t.id), 0)

    def test_a_result_you_typed_stays(self):
        t = self.started()
        t.amount = 47.5    # after commissions
        self.db.save_trade(t)
        self.bring(self.LEFT, "09:25:00")
        self.bring(CLOSED)
        self.assertEqual((self.only().id, self.only().pnl), (t.id, 47.5))

    def test_with_nothing_to_show_that_it_is_open_it_asks(self):
        t = self.started()
        dialog = self.bring([ENTRY, OUT_1], "09:25:00")
        self.assertEqual((dialog.cards[0].trade_id(), self.only()), (None, t))
        self.assertIn(fs.NOT_PROTECTED, self.texts(dialog))

    def test_after_a_flip(self):
        """Long 2, one order sold 4, and 1 was bought back when the file was made: the short of 2 goes on."""
        flip, back = o(6, SELL, "Market", 4, 4108, "09:20:00"), o(7, BUY, "Limit", 1, 4100, "09:30:00")
        self.setUp()
        ti.save(self.db, self.preview(files.tradovate_performance, [ENTRY, flip, back]).candidates, backup=False)
        long, short = sorted(self.db.trades(), key=lambda t: t.trade_time)
        stop = o(8, BUY, "Stop Loss", 1, 4115, "09:30:00", WORKING)
        cards = self.bring([ENTRY, flip, back, stop], "09:35:00").cards
        self.assertIn(short.id, [card.trade_id() for card in cards])
        last = o(9, BUY, "Market", 1, 4098, "09:50:00")
        self.bring([ENTRY, flip, back, stop[:-2] + (last[5], CANCELLED), last])
        self.assertEqual(len(self.db.trades(open_too=True)), 2)
        self.assertClosed(self.db.trade(short.id), 4108.0, 2.0, 4099.0, "09:50", 180.0)
        self.assertEqual(self.db.trade(long.id).pnl, 160.0)

    def test_a_flip_the_file_had_all_of_is_not_still_open(self):
        """Its first row has left the table: the order that turned a short of 2 into a long of 1 reads as a long of 3."""
        short, flip = o(4, SELL, "Market", 2, 4127, "09:34:00"), o(5, BUY, "Market", 3, 4125, "09:38:00")
        out = o(6, SELL, "Limit", 1, 4145, "09:43:00")
        self.setUp()
        ti.save(self.db, self.preview(files.tradovate_performance, [short, flip, out]).candidates, backup=False)
        before = self.db.trades()
        again = o(7, BUY, "Market", 2, 4152, "09:52:00")
        self.bring([flip, out, again, o(8, SELL, "Stop Loss", 2, 4140, "09:52:00", WORKING)], "09:55:00")
        self.assertEqual(self.db.trades(open_too=True), before)

    def test_a_trade_with_another_exit_is_another_trade(self):
        t = self.started()
        other = o(4, SELL, "Limit", 1, 4106.5, "09:20:00")
        (card,) = self.bring([ENTRY, other, self.LEFT[-1]], "09:25:00").cards
        self.assertEqual((card.trade_id(), self.only()), (None, t))


if __name__ == "__main__":
    unittest.main()
