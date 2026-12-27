"""Open trades (db.Trade.is_open, closing.py): a position read while it is still open becomes a trade, and the next screenshot
after it closes (or you) fills in how it ended. Never a second trade, never a made-up result.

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
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
for _p in (str(TESTS), str(TESTS.parent)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import test_fill_review_dialog as dialogs  # noqa: E402  (first: it sets the data folder and the one QApplication)
from test_tracking import BUY, CANCELLED, DAY, SELL, WORKING, at, o, payload  # noqa: E402

import fill_review as fs  # noqa: E402
import journal_view  # noqa: E402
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


if __name__ == "__main__":
    unittest.main()
