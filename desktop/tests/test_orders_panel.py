"""The Orders section of the trade page (orders_panel.py), the flags beside empty boxes, and how an open trade is shown.

Run (from anywhere):
    python -I -B -X utf8 -m unittest discover -s tests -p "test_orders_panel.py" -v

Nothing here opens the live journal or the network (see the modules the helpers come from). Every trade and order below is
made up. The expected numbers are hand arithmetic: MGC makes $10 a point for each contract.
"""
from __future__ import annotations

import sys
import unittest
from datetime import date, datetime
from pathlib import Path

TESTS = Path(__file__).resolve().parent
for _p in (str(TESTS), str(TESTS.parent)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import test_open_trades as opened  # noqa: E402  (first: it sets the data folder and the one QApplication)
from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from test_fill_review_dialog import NEW_TRADE, QLabel  # noqa: E402
from test_tracking import BUY, CANCELLED, DAY, SELL, at, o  # noqa: E402

import fill_review as fs  # noqa: E402
import journal_view  # noqa: E402
import tracking  # noqa: E402
from db import Trade  # noqa: E402
from orders_panel import ENTER_IT, MAY_HAVE_MOVED, OrdersPanel, Row, _prices_text, order_rows  # noqa: E402
from tracking import Exit, Leg, Target, Track  # noqa: E402

setUpModule, tearDownModule = opened.setUpModule, opened.tearDownModule

PROVED = dict(initial=(Leg(4090, 2),), stop=4090, state=tracking.PROVED, final=(Leg(4090, 2),), moved=False)
TWO_EXITS = (Exit("a", 4105, 1, at("09:20:00"), 50), Exit("b", 4110, 1, at("09:30:00"), 100))


def lines(track: Track, **known) -> dict[str, tuple]:
    """Each line's name -> (price, quantity, dollars, R, note, flagged)."""
    rows = order_rows(track, date.fromisoformat(DAY), **known)
    return {r.name: (r.price, r.qty, r.pnl, r.r, r.note, r.flag) for r in rows}


class WhatIsSaid(unittest.TestCase):
    def test_a_proved_stop_is_said_quietly(self):
        said = lines(Track(**PROVED))
        self.assertEqual(said["Initial stop"], (4090, 2, None, None, "", False))
        self.assertEqual(said["Final stop"], (4090, 2, None, None, "Not moved", False))

    def test_when_the_stop_was_moved(self):
        for since, when, note in (
                (None, at("09:10:00"), "Moved at 9:10:00 am"),
                (at("09:05:00"), at("09:10:00"), "Moved between 9:05:00 am and 9:10:00 am"),
                (at("09:05:00"), None, "Moved after 9:05:00 am"),
                (None, datetime(2026, 12, 4, 1, 0), "Moved at 4 Dec 1:00:00 am"),
                (None, None, "Moved, time not known")):
            track = Track(**PROVED | dict(final=(Leg(4101, 1),), moved=True, moved_from=since, moved_at=when))
            self.assertEqual(lines(track)["Final stop"], (4101, 1, None, None, note, False))

    def test_only_the_last_price_is_known(self):
        said = lines(Track(**PROVED | dict(state=tracking.LAST, moved=None)))
        self.assertEqual(said["Initial stop"][4:], (MAY_HAVE_MOVED, True))
        self.assertEqual(said["Final stop"][4:], ("", False))        # said once

    def test_no_stop_could_be_proved(self):
        track = Track(method=tracking.WHY_NOT[tracking.TRAILING], moved=True, final=(Leg(4101, 1),))
        self.assertEqual(lines(track)["Initial stop"],
                         (None, None, None, None, ENTER_IT + ". A trailing stop: only where it ended is shown", True))
        self.assertTrue(lines(track, stop=4090)["Initial stop"][4].startswith("Not found in the orders."))
        self.assertNotIn("Final stop", lines(Track(method="no stop order")))

    def test_two_first_stops_and_two_last_ones(self):
        track = Track(initial=(Leg(4090, 1), Leg(4094, 1)), stop=4092, state=tracking.PROVED, moved=None,
                      final=(Leg(4095, 1), Leg(4095, 1)))
        self.assertEqual(lines(track)["Initial stop"], (4092, 2, None, None, "Average of 4090 × 1, 4094 × 1", False))
        self.assertEqual(lines(track)["Final stop"], (4095, 2, None, None, "Not known whether it was moved", True))

    def test_targets(self):
        said = lines(Track(targets=(Target(4105, 1, 1), Target(4110, 2, 1), Target(4115, 1, 0), Target(4120, 1, None))))
        self.assertEqual([said[f"Target {n}"][4:] for n in (1, 2, 3, 4)],
                         [("Filled", False), ("1 of 2 filled", False), ("Not filled", False),
                          ("Not known whether it filled", True)])
        self.assertEqual(lines(Track())["Target"][4:], (ENTER_IT, True))

    def test_every_exit_and_their_total(self):
        said = lines(Track(**PROVED, exits=TWO_EXITS), risk=200)
        self.assertEqual(said["Exit 1"], (4105, 1, 50, 0.25, "9:20:00 am", False))
        self.assertEqual(said["Exit 2"], (4110, 1, 100, 0.5, "9:30:00 am", False))
        self.assertEqual(said["Total"], (None, 2, 150, 0.75, "before commissions", False))
        self.assertIn("Total so far", lines(Track(exits=TWO_EXITS), is_open=True))

    def test_one_exit_is_its_own_total(self):
        said = lines(Track(exits=TWO_EXITS[:1]), risk=200)
        self.assertEqual(said["Exit"], (4105, 1, 50, 0.25, "9:20:00 am · before commissions", False))
        self.assertNotIn("Total", said)

    def test_r_comes_from_the_trades_own_risk_and_is_never_made_up(self):
        track = Track(exits=TWO_EXITS).with_risk(200)
        self.assertEqual(lines(track, risk=300)["Total"][3], 0.5)
        self.assertEqual(lines(track)["Total"][3:], (None, "R not known: enter the risk", True))

    def test_a_contract_with_no_known_value(self):
        said = lines(Track(exits=(Exit("a", 10, 1, at("09:20:00"), None),)), risk=200)
        self.assertEqual(said["Exit"][2:], (None, None, "9:20:00 am", False))     # its time isn't what's in doubt
        self.assertIn("P/L not known", said[""][4])
        self.assertTrue(said[""][5])

    def test_a_file_without_times_shows_none(self):
        track = Track(**PROVED | dict(moved=True, moved_from=at("00:00:00")), exits=(
            Exit("csv:a", 4105, 1, at("00:00:00"), 50), Exit("csv:b", 4110, 1, at("00:00:00"), 100)))
        for row in order_rows(track, date.fromisoformat(DAY), risk=200):
            self.assertNotIn("12:00:00", row.note)


    def test_an_order_moved_past_the_entry_to_get_out_is_no_target_that_was_hit(self):
        out = Exit("a", 4098, 3, at("09:20:00"), -60, order_id="9", how="hand")
        track = Track(**PROVED, targets=(Target(4098, 3, 3, "9", None),), exits=(out,))
        self.assertEqual(lines(track)["Target"][4], "Filled to close by hand, not as a target")


class Figures(unittest.TestCase):
    def test_the_prices_of_a_column_have_as_many_decimals_each(self):
        for prices, shown in (
                ([4090.5, 4090, None, 4110.5], ["4090.5", "4090.0", None, "4110.5"]),
                ([21450, 21450.5, 21450.25], ["21450.00", "21450.50", "21450.25"]),
                ([4090.333333, 4090, 4091], ["4090.33", "4090.00", "4091.00"]),     # an average of three stops
                ([1.08555, 1.08], ["1.08555", "1.08000"]),
                ([4090, 4105], ["4090", "4105"]),
                ([None], [None])):
            self.assertEqual(_prices_text(prices), shown)

    def test_a_loss_is_on_the_same_line_as_a_win(self):
        """The Terminal look's font has no minus sign, so Windows takes one from a taller font."""
        panel = OrdersPanel()
        self.addCleanup(panel.deleteLater)
        panel.setStyleSheet("QLabel { font-family: 'Bahnschrift'; font-size: 13px; }")
        panel.show_rows([Row("Exit 1", 4094, 1, -60), Row("Exit 2", 4106, 1, 60)])
        heights = {label.text(): label.sizeHint().boundedTo(label.maximumSize()).height()
                   for label in panel.findChildren(QLabel)}
        self.assertEqual(heights["−$60.00"], heights["+$60.00"])


class TradePage(opened.Case):
    def editor(self, t: Trade) -> journal_view.TradeEditor:
        editor = journal_view.TradeEditor(self.db)
        self.addCleanup(editor.deleteLater)
        editor.load(t)
        return editor

    def flags(self, editor) -> list[bool]:
        return [not f.isHidden() for f in (editor.stop_flag, editor.target_flag, editor.risk_flag)]

    def test_a_trade_with_nothing_tracked_shows_no_section_and_no_flag(self):
        typed = self.db.save_trade(Trade(trade_date=DAY, symbol="MGC", notes="made-up"))
        for t in (self.db.trade(typed), Trade()):
            editor = self.editor(t)
            self.assertTrue(editor.orders_card.isHidden())
            self.assertEqual(self.flags(editor), [False] * 3)

    def test_what_was_kept_is_shown_and_never_marks_the_trade_as_edited(self):
        self.opened()
        self.bring(opened.CLOSED)
        editor = self.editor(self.only())
        self.assertFalse(editor.orders_card.isHidden())
        self.assertEqual([r.name for r in editor.orders.rows],
                         ["Initial stop", "Final stop", "Cancelled target", "Target 1", "Target 2", "Exit 1", "Exit 2", "Total"])
        shown = [w.text() for w in editor.orders.findChildren(QLabel) if not w.isHidden()]
        for text in ("4090", "+$50.00", "+0.25R", "+$150.00", "+0.75R"):
            self.assertIn(text, shown)
        self.assertEqual(self.flags(editor), [False] * 3)
        self.assertFalse(editor.dirty)
        editor.load(Trade())        # the next trade doesn't keep it
        self.assertTrue(editor.orders_card.isHidden())

    def test_an_empty_box_is_flagged_until_it_is_filled_in(self):
        self.bring([o(1, BUY, "Market", 1, 4100, "09:00:00"), o(5, SELL, "Market", 1, 4110, "09:30:00")])
        editor = self.editor(self.only())
        self.assertEqual(self.flags(editor), [True] * 3)
        self.assertEqual(editor.risk_flag.text(), "Needs the stop loss")
        editor.stop.setText("4090")
        self.assertEqual(self.flags(editor), [False, True, True])
        self.assertEqual((editor.risk_flag.text(), editor.risk.text()), ("Works out at $100.00", ""))
        editor.contracts.clear()
        self.assertEqual(editor.risk_flag.text(), ENTER_IT)
        self.assertTrue(editor.orders.rows[0].note.startswith("Not found in the orders"))
        editor.risk.setText("100")
        self.assertEqual(self.flags(editor), [False, True, False])
        self.assertEqual(editor.orders.rows[-1].r, 1.0)

    def test_the_flag_gives_what_the_orders_show(self):
        editor = self.editor(self.opened())
        for box in (editor.stop, editor.target, editor.risk):
            box.clear()
        self.assertEqual([f.text() for f in (editor.stop_flag, editor.target_flag, editor.risk_flag)],
                         ["The orders show 4090", "The orders show 4110", "The orders show $200.00"])
        self.assertEqual(self.flags(editor), [True] * 3)

    def test_closed_by_hand_its_last_orders_are_only_how_they_stood(self):
        t = self.opened()
        self.assertEqual(self.editor(t).exact_times.text(), "Filled 9:00:00 am → still open")
        t.outcome, t.amount = "win", 144.0
        self.db.close_trade(t)
        editor = self.editor(self.only())
        said = {r.name: r.note for r in editor.orders.rows}
        self.assertEqual((said["Last stop seen"], said["Target"]), ("Seen at 9:10:00 am", "Not known whether it filled"))
        self.assertEqual(editor.exact_times.text(), "Filled 9:00:00 am")
        self.bring(opened.CLOSED)    # the exits are seen after all
        said = {r.name: r.note for r in self.editor(self.only()).orders.rows}
        self.assertEqual((said["Final stop"], said["Target 1"]), ("Not moved", "Filled"))

    def test_an_open_trade_says_so(self):
        editor = self.editor(self.opened())
        self.assertIn("open", editor.result_label.text().lower())
        self.assertIn("no result yet", editor.pnl_info.text())
        self.assertIn("Open", editor.subtitle.text())
        self.assertEqual(editor.orders.rows[1].name, "Stop now")
        row = journal_view.EntryRow(self.only(), {})
        self.addCleanup(row.deleteLater)
        (state,) = [w for w in row.findChildren(QLabel) if w.text() == "Open"]
        self.assertEqual(state.objectName(), "pnlOpen")
        editor.load(Trade())
        self.assertNotIn("open", editor.result_label.text().lower())

    def test_saving_that_will_close_it_is_said_louder(self):
        t = self.opened()
        editor = self.editor(t)
        self.assertEqual(editor.pnl_info.objectName(), "caption")
        editor.exit_price.setText("4110")
        self.assertIn("Saving will close this trade", editor.pnl_info.text())
        self.assertEqual(editor.pnl_info.objectName(), "fieldFlag")
        editor.exit_price.clear()
        self.assertEqual(editor.pnl_info.objectName(), "caption")
        editor.exit_price.setText("4110")
        editor.load(Trade())        # the next trade doesn't keep it
        self.assertEqual(editor.pnl_info.objectName(), "caption")

    def test_the_line_under_its_name_is_only_split_between_two_parts(self):
        taken = self.opened()
        typed = self.db.trade(self.db.save_trade(Trade(trade_date=DAY, symbol="MGC", notes="made-up")))
        for t in (taken, typed):
            text = self.editor(t).subtitle.text()
            self.assertTrue(all(" ·" in part for part in text.split("  ")[:-1]))
            self.assertNotIn(" ", text.replace("·  ", ""))

    def test_the_side_of_a_trade_without_a_stop_comes_from_its_fills(self):
        self.bring([o(1, SELL, "Market", 1, 4100, "09:00:00"), o(5, BUY, "Market", 1, 4090, "09:30:00")])
        editor = self.editor(self.only())
        self.assertEqual(editor.stop.text(), "")
        self.assertIn("short", editor.pnl_info.text())

    def test_the_and_sign_of_a_button_is_shown(self):
        self.assertEqual(self.editor(Trade()).read_btn.text(), "Read prices && times")

    def test_the_list_beside_it_still_shows_every_result(self):
        """A tracked trade can need a wider page: the rows of the list follow when that makes the list narrower."""
        self.opened()
        view = journal_view.JournalView(self.db)
        self.addCleanup(view.deleteLater)
        view.setAttribute(Qt.WA_DontShowOnScreen)
        view.resize(1460, 900)
        view.show()
        view.show_month(2026, 12)
        opened.dialogs.APP.processEvents()
        view.list.setFixedWidth(view.list.width() - 40)
        QTest.qWait(300)  # Qt waits a moment before it lays them out again
        self.assertLessEqual(view.list.itemWidget(view.list.item(0)).width(), view.list.viewport().width())


class Review(opened.Case):
    def shown(self, review) -> dict[str, str]:
        return {w.text(): w.objectName() for w in review.findChildren(QLabel)}

    def test_what_apply_will_do_is_the_main_message(self):
        self.opened()
        said = self.shown(self.bring(opened.CLOSED, apply=False))
        self.assertIn("Apply will close this trade:", said)
        (closed,) = [text for text in said if text.startswith("Closed")]
        self.assertEqual(said[closed], "rowTitle")
        self.assertTrue(self.only().is_open)

    def test_nothing_is_said_twice_about_an_open_trade(self):
        text = " ".join(self.shown(self.bring(opened.OPEN, "09:10:00", apply=False)))
        self.assertEqual(text.count("Contract: MGC"), 1)
        self.assertEqual(text.count("fills in its exits"), 1)

    def test_a_missing_picture_is_a_plain_note_not_a_warning(self):
        for orders in ([opened.ENTRY], opened.OPEN):
            said = self.shown(self.bring(orders, "09:10:00", apply=False))
            self.assertEqual([said[text] for text in said if "no chart picture to attach" in text], ["caption"])

    def test_proved_open_it_is_set_to_create_as_open(self):
        (card,) = self.bring(opened.OPEN, "09:10:00", apply=False).cards
        self.assertEqual((card.trade_id(), card.combo.currentText()), (NEW_TRADE, "+  Create as open"))
        self.assertEqual(card.no_create.text(), fs.PROVED_OPEN)

    def test_otherwise_it_asks(self):
        (card,) = self.bring([opened.ENTRY], "09:10:00", apply=False).cards
        self.assertIsNone(card.trade_id())
        self.assertEqual(card.no_create.text(), fs.ASK_OPEN)
        self.assertTrue(card.no_create.text().startswith("Are you still in this trade?"))
        self.assertGreaterEqual(card.combo.findText("+  Create as open"), 0)

    def test_a_closed_one_is_created_as_before(self):
        stop = o(3, SELL, "Stop Loss", 2, 4090, "09:30:00", CANCELLED)
        (card,) = self.bring([opened.ENTRY, stop, o(5, SELL, "Market", 2, 4110, "09:30:00")], apply=False).cards
        self.assertEqual(card.combo.currentText(), "+  Create a new trade from these fills")


if __name__ == "__main__":
    unittest.main()
