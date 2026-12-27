"""How a trade went (trade_exits.py, closing.put_ending): the partials, the Outcome and the words for them, from the
fills and orders, the same for the screenshot import, the CSV imports and the trade page.

Run (from anywhere):
    python -I -B -X utf8 -m unittest discover -s tests -p "test_partials.py" -v

Nothing here opens the live journal or the network: the data folder is a temporary one (see the modules the helpers come
from, which refuse to run otherwise). Every order below is made up, in the shape of real days. The expected numbers are
hand arithmetic: MGC makes $10 a point for each contract, MNQ $2.
"""
from __future__ import annotations

import sys
import unittest
from dataclasses import replace
from pathlib import Path

TESTS = Path(__file__).resolve().parent
for _p in (str(TESTS), str(TESTS.parent)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import test_open_trades as opened  # noqa: E402  (first: it sets the data folder and the one QApplication)
import test_positions as files  # noqa: E402
from test_fill_review_dialog import BOXES  # noqa: E402
from test_tracking import BUY, CANCELLED, DAY, SELL, WORKING, at, o, payload  # noqa: E402

from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QAbstractButton  # noqa: E402

import fill_review as fs  # noqa: E402
import fill_review_view  # noqa: E402
import journal_view  # noqa: E402
import trade_exits  # noqa: E402
import trade_import as ti  # noqa: E402
from db import Trade, TradeExit  # noqa: E402
from tracking import Exit, Target, Track  # noqa: E402

setUpModule, tearDownModule = opened.setUpModule, opened.tearDownModule


def day(exits: list[tuple], qty: int = 3, entry: float = 4100, stop: float = 4090,
        targets: tuple = ((4105, 1), (4110, 2))) -> list[tuple]:
    """A typical long day: a Buy Stop entry with a bracket, whose Take Profit is deleted a minute later and replaced by
    plain Sell Limits. `exits`: the orders that closed it. Whatever of the rest is left is cancelled just after."""
    filled = {(x[2], x[4]) for x in exits}
    out = [o(1, BUY, "Stop", qty, entry, "09:00:00"), o(2, SELL, "Take Profit", qty, entry + 20, "09:01:00", CANCELLED)]
    done = exits[-1][5].strftime("%H:%M:%S")
    if not any(x[2] in ("Stop", "Stop Loss") for x in exits):
        out.append(o(3, SELL, "Stop Loss", qty, stop, done, CANCELLED))
    out += [o(10 + n, SELL, "Limit", size, price, done, CANCELLED) for n, (price, size) in enumerate(targets)
            if ("Limit", price) not in filled]
    return out + exits


def mirrored(orders: list[tuple]) -> list[tuple]:
    """The same day the other way round: short, the prices as far on the other side of 4100."""
    return [(x[0], SELL if x[1] == BUY else BUY, x[2], x[3], 8200 - x[4], *x[5:]) for x in orders]


STOPPED = day([o(3, SELL, "Stop Loss", 3, 4090, "09:20:00")])
TWO_STOPS = day([o(20, SELL, "Stop", 1, 4090, "09:20:00"), o(21, SELL, "Stop", 2, 4090, "09:20:00")])
HELD_ONE = day([o(10, SELL, "Limit", 2, 4105, "09:20:00"), o(3, SELL, "Stop Loss", 1, 4100, "09:40:00")],
               targets=((4105, 2), (4110, 1)))
ALL_HIT = day([o(10, SELL, "Limit", 1, 4105, "09:20:00"), o(11, SELL, "Limit", 1, 4110, "09:25:00"),
               o(12, SELL, "Limit", 1, 4115, "09:30:00")], targets=((4105, 1), (4110, 1), (4115, 1)))
BY_HAND = day([o(10, SELL, "Limit", 2, 4105, "09:20:00"), o(30, SELL, "Market", 1, 4107, "09:40:00")],
              targets=((4105, 2), (4110, 1)))
ONE_TARGET = day([o(10, SELL, "Limit", 3, 4110, "09:20:00")], targets=((4110, 3),))
IN_PROFIT = day([o(3, SELL, "Stop Loss", 3, 4104, "09:20:00")], targets=((4110, 3),))
BOUGHT = STOPPED[0]
TWO_LEVELS = day([o(20, SELL, "Stop", 1, 4095, "09:20:00"), o(21, SELL, "Stop", 2, 4090, "09:20:01")])
PAST_ENTRY = day([o(10, SELL, "Limit", 2, 4105, "09:20:00"), o(3, SELL, "Stop Loss", 1, 4100.2, "09:40:00")],
                 targets=((4105, 2), (4110, 1)))
PULLED_IN = day([o(10, SELL, "Limit", 2, 4105, "09:20:00"), o(11, SELL, "Limit", 1, 4102.5, "09:40:00")], targets=())
GOT_OUT_FLAT = day([o(10, SELL, "Limit", 2, 4105, "09:20:00"), o(11, SELL, "Limit", 1, 4100, "09:40:00")], targets=())
DRAGGED_TO_A_LOSS = [BOUGHT, o(2, SELL, "Take Profit", 3, 4098, "09:20:00"),
                     o(3, SELL, "Stop Loss", 3, 4090, "09:20:00", CANCELLED)]
WICK = day([o(3, SELL, "Stop Loss", 2, 4090, "09:20:00"), o(10, SELL, "Limit", 1, 4105, "09:20:00")])
TOOK_OFF_THE_REST = [*BY_HAND[:2], o(3, SELL, "Stop Loss", 1, 4090, "09:39:45", CANCELLED),
                     o(11, SELL, "Limit", 1, 4110, "09:39:45", CANCELLED), *BY_HAND[-2:]]
SCALED_IN = [o(1, BUY, "Market", 1, 4100, "09:00:00"), o(4, BUY, "Market", 1, 4102, "09:05:00"),
             o(5, SELL, "Limit", 1, 4106, "09:20:00"), o(6, SELL, "Market", 1, 4104, "09:30:00")]

# name -> (orders, the partials as (price, size, points), how the runner ended, Outcome, total points, said)
DAYS = {
    "two targets placed, all stopped out": (STOPPED, [], "", "sl", -30,
        "Stopped out: all 3 contracts at 4090. Not hit: take profit 1 (4105), take profit 2 (4110)."),
    "two stops in the same second": (TWO_STOPS, [], "", "sl", -30,
        "Stopped out: all 3 contracts at 4090. Not hit: take profit 1 (4105), take profit 2 (4110)."),
    "2 at a target, 1 at break-even": (HELD_ONE, [(4105, 2, 10), (4100, 1, 0)], "be", "", 10,
        "3 contracts: 2 at 4105 (take profit 1), 1 at 4100 (stop, break-even). Not hit: take profit 2 (4110)."),
    "three targets all hit": (ALL_HIT, [(4105, 1, 5), (4110, 1, 10), (4115, 1, 15)], "tp", "", 30,
        "3 contracts: 1 at 4105 (take profit 1), 1 at 4110 (take profit 2), 1 at 4115 (take profit 3)."),
    "the last one closed by hand": (BY_HAND, [(4105, 2, 10), (4107, 1, 7)], "manual", "", 17,
        "3 contracts: 2 at 4105 (take profit 1), 1 at 4107 (closed by hand). Not hit: take profit 2 (4110)."),
    "one exit for everything": (ONE_TARGET, [], "", "tp", 30, "Take profit hit: all 3 contracts at 4110."),
    "the stop moved into profit": (IN_PROFIT, [], "", "sl", 12,
        "Stopped out in profit: all 3 contracts at 4104. Not hit: take profit (4110)."),
    "two stops at two prices in one fast candle": (TWO_LEVELS, [(4095, 1, -5), (4090, 2, -20)], "sl", "", -25,
        "3 contracts: 1 at 4095 (stop), 2 at 4090 (stop). Not hit: take profit 1 (4105), take profit 2 (4110)."),
    "the runner's stop 2 ticks past the entry": (PAST_ENTRY, [(4105, 2, 10), (4100.2, 1, .2)], "be", "", 10.2,
        "3 contracts: 2 at 4105 (take profit 1), 1 at 4100.2 (stop, break-even). Not hit: take profit 2 (4110)."),
    "the runner's target pulled in": (PULLED_IN, [(4105, 2, 10), (4102.5, 1, 2.5)], "tp", "", 12.5,
        "3 contracts: 2 at 4105 (take profit 1), 1 at 4102.5 (take profit 2)."),
    "the runner's target moved to the entry": (GOT_OUT_FLAT, [(4105, 2, 10), (4100, 1, 0)], "manual", "", 10,
        "3 contracts: 2 at 4105 (take profit), 1 at 4100 (closed by hand)."),
    "the take profit dragged into a loss": (DRAGGED_TO_A_LOSS, [], "", "manual", -6,
        "Closed by hand: all 3 contracts at 4098."),
    "a target and the stop in one second": (WICK, [(4105, 1, 5), (4090, 2, -20)], "sl", "", -15,
        "3 contracts: 1 at 4105 (take profit 1), 2 at 4090 (stop). Not hit: take profit 2 (4110)."),
    "the rest taken off just before closing by hand": (
        TOOK_OFF_THE_REST, [(4105, 2, 10), (4107, 1, 7)], "manual", "", 17,
        "3 contracts: 2 at 4105 (take profit 1), 1 at 4107 (closed by hand). Not hit: take profit 2 (4110)."),
    "a scale-in": (SCALED_IN, [(4106, 1, 5), (4104, 1, 3)], "manual", "", 8,
        "2 contracts: 1 at 4106 (take profit), 1 at 4104 (closed by hand)."),
}


class Case(opened.Case):
    root = "MGC"

    def review(self, orders, apply=True) -> fill_review_view.FillReviewDialog:
        sent = payload(orders)
        for row in sent["fills"] + sent["orders"]:
            row["symbol"] = f"{self.root}Z2026"
        self.db.add_sightings(fs.sightings_of(fs.parse_payload(sent), fs.known_positions(self.db)))
        dialog = fill_review_view.FillReviewDialog(self.db, sent)
        self.addCleanup(dialog.deleteLater)
        if apply:
            dialog._apply()
        return dialog

    def editor(self, t: Trade) -> journal_view.TradeEditor:
        editor = journal_view.TradeEditor(self.db)
        self.addCleanup(editor.deleteLater)
        editor.load(t)
        return editor

    def pick(self, row, name: str):
        button = next(b for b in row.findChildren(QAbstractButton) if b.text() == name)
        button.setChecked(False)
        button.click()

    def partials(self, t: Trade) -> list[tuple]:
        return [(x.price, x.size, x.pnl) for x in t.exits]


class TypicalDays(Case):
    def test_every_day_made_by_screenshot(self):
        for root, worth in (("MGC", 10), ("MNQ", 2)):
            for way in ("long", "short"):
                for name, (orders, exits, runner, outcome, points, said) in DAYS.items():
                    with self.subTest(root=root, way=way, day=name):
                        self.root = root
                        short = way == "short"
                        price = lambda p: 8200 - p if short else p
                        self.review(mirrored(orders) if short else orders)
                        t = self.only()
                        self.assertEqual(self.partials(t),
                                         [(price(p), n, round(pts * worth, 2)) for p, n, pts in exits])
                        self.assertEqual([x.kind for x in t.exits],
                                         ["partial"] * (len(exits) - 1) + ["runner"] * bool(exits))
                        self.assertEqual((t.exits[-1].result if t.exits else "", t.exit_outcome), (runner, outcome))
                        self.assertEqual((t.pnl, t.pnl_override), (round(points * worth, 2), bool(outcome)))
                        if not short:
                            self.assertEqual(trade_exits.story(self.db.track(t.id)), said)
                        self.opening_and_saving_changes_nothing(t)
                        self.db.delete_trade(t.id)

    def opening_and_saving_changes_nothing(self, t: Trade):
        t.strategy = "Reversal"    # what you still have to answer
        self.db.save_trade(t)
        before = self.db.trade(t.id)
        editor = self.editor(before)
        self.assertFalse(editor.dirty)
        self.assertTrue(editor.save(), BOXES[-1:])
        self.assertEqual(self.db.trade(t.id), before)

    def test_the_review_says_it_before_apply(self):
        for name, (orders, *_rest, said) in DAYS.items():
            with self.subTest(day=name):
                dialog = self.review(orders, apply=False)
                self.assertEqual(dialog.cards[0].story.text(), said)
                self.assertNotRegex(self.texts(dialog), r"@ \d+\.\d{4}", "an average, as if it had traded")
        self.assertEqual(self.db.trades(open_too=True), [])

    def test_the_orders_section_names_the_targets_the_same_way(self):
        for orders, second in ((HELD_ONE, (4110, "Not filled")), (PULLED_IN, (4102.5, "Filled"))):
            self.review(orders)
            t = self.only()
            rows = {r.name: (r.price, r.note) for r in self.editor(t).orders.rows}
            self.assertEqual((rows["Target 1"], rows["Target 2"]), ((4105, "Filled"), second))
            self.db.delete_trade(t.id)

    def test_several_take_profits_are_listed_as_the_plan(self):
        """The plan: Partials lists each take profit with its contracts and whether it was hit;
        "Took partials" only follows what really was closed in parts."""
        self.review(HELD_ONE)
        exits = self.editor(self.only()).exits
        self.assertFalse(exits.plan.isHidden())
        grid = exits._plan_grid
        cells = [[grid.itemAtPosition(r, c).widget().text() for c in range(4)] for r in range(1, grid.rowCount())]
        self.assertEqual(cells, [["Take profit 1", "4105", "2 contracts", "Hit"],
                                 ["Take profit 2", "4110", "1 contract", "Not hit"]])

    def test_one_take_profit_lists_no_plan(self):
        self.review([o(1, BUY, "Market", 2, 4100, "09:00:00"), o(2, SELL, "Limit", 2, 4110, "09:30:00")])
        self.assertTrue(self.editor(self.only()).exits.plan.isHidden())

    def test_a_break_even_stop_is_one_however_far_it_slipped(self):
        sent = payload(HELD_ONE)
        sent["fills"][0]["price"] = "4099.5"     # (its order was at 4100)
        dialog = fill_review_view.FillReviewDialog(self.db, sent)
        self.addCleanup(dialog.deleteLater)
        dialog._apply()
        self.assertEqual([(x.price, x.pnl, x.result) for x in self.only().exits], [(4105, 100, ""), (4099.5, -5, "be")])

    def test_a_trade_that_was_added_back_to(self):
        self.review([o(1, BUY, "Market", 2, 4100, "09:00:00"), o(2, SELL, "Market", 1, 4105, "09:10:00"),
                     o(3, BUY, "Market", 1, 4102, "09:15:00"), o(4, SELL, "Market", 2, 4110, "09:20:00")])
        exits = self.editor(self.only()).exits
        self.assertEqual(exits.story.text().splitlines()[0], "1 at 4105 (closed by hand), 2 at 4110 (closed by hand).")
        self.assertIn("Partials left empty: the fills closed 3 contracts and the trade is for 2", exits.story.text())
        self.assertTrue(exits.fill_btn.isHidden(), "it could only say that again")


class Closing(Case):
    def test_an_open_trade_that_closes_is_told_the_same_way(self):
        for name, (orders, exits, runner, outcome, _points, _said) in DAYS.items():
            if name == "a scale-in":
                continue
            with self.subTest(day=name):
                self.review([orders[0], o(40, SELL, "Stop Loss", 3, 4090, "09:00:00", WORKING)])
                self.assertTrue(self.only().is_open)
                self.review(orders)
                t = self.only()
                self.assertEqual(([x[:2] for x in self.partials(t)], t.exit_outcome), ([x[:2] for x in exits], outcome))
                self.assertEqual(t.exits[-1].result if t.exits else "", runner)
                again = self.only()
                self.review(orders)
                self.assertEqual(self.only(), again)
                self.db.delete_trade(t.id)


class AlreadyThere(Case):
    def typed(self, **more) -> int:
        return self.db.save_trade(Trade(**dict(
            trade_date=DAY, trade_time="09:00", exit_time="09:40", symbol="MGC", outcome="win", amount=100,
            entry_price=4100, contracts=3) | more))

    def test_screenshot_fills_in_the_partials_of_a_trade_you_typed(self):
        self.typed()
        dialog = self.review(HELD_ONE, apply=False)
        (card,) = dialog.cards
        self.assertEqual((card.boxes[fs.ENDING].text(), card.boxes[fs.ENDING].isChecked()),
                         ("Fill in 1 partial and the runner", True))
        dialog._apply()
        self.assertEqual(self.partials(self.only()), [(4105, 2, 100), (4100, 1, 0)])

    def test_only_when_ticked(self):
        self.typed()
        dialog = self.review(HELD_ONE, apply=False)
        dialog.cards[0].boxes[fs.ENDING].setChecked(False)
        dialog._apply()
        self.assertEqual(self.only().exits, [])

    def test_an_amount_you_never_entered_comes_from_the_fills(self):
        self.typed(amount=0)
        self.review(HELD_ONE)
        self.assertEqual((self.only().pnl, len(self.only().exits)), (100, 2))

    def test_what_you_typed_is_never_replaced(self):
        mine = [TradeExit("partial", 4104, 2, 80, True), TradeExit("runner", 4102, 1, 20, True, "manual")]
        for name, values in (("partials", dict(exits=mine)),
                             ("outcome", dict(exit_outcome="manual", pnl_override=True)),
                             ("P/L after commissions", dict(amount=96.4)), ("contracts", dict(contracts=2))):
            with self.subTest(name):
                tid = self.typed(**values)
                before = self.db.trade(tid)
                self.review(HELD_ONE)
                t = self.only()
                self.assertEqual((t.exits, t.exit_outcome, t.pnl, t.contracts),
                                 (before.exits, before.exit_outcome, before.pnl, before.contracts))
                self.db.delete_trade(tid)

    def test_a_result_you_marked_isnt_turned_round(self):
        self.typed(outcome="loss", amount=0)
        dialog = self.review(HELD_ONE)
        self.assertIn("How it ended is left empty: the exits come to +$100.00 before commissions and the trade’s "
                      "result is Loss.", self.texts(dialog))
        t = self.only()
        self.assertEqual((t.outcome, t.amount, t.exits), ("loss", 0, []))

    def test_it_says_when_the_amount_is_filled_in_too(self):
        self.typed(amount=0)
        (card,) = self.review(HELD_ONE, apply=False).cards
        self.assertEqual(card.boxes[fs.ENDING].text(), "Fill in 1 partial and the runner, and the P/L: +$100.00")

    def test_it_says_why_they_stay_empty(self):
        self.typed(amount=96.4)
        dialog = self.review(HELD_ONE, apply=False)
        self.assertIn("How it ended is left empty: the exits come to +$100.00 before commissions and the trade’s P/L is "
                      "+$96.40.", self.texts(dialog))

    def emptied(self) -> Trade:
        """A trade read before partials were filled in."""
        self.review(HELD_ONE)
        t = self.only()
        t.exits, t.strategy = [], "Reversal"
        self.db.save_trade(t)
        return self.db.trade(t.id)

    def test_the_button_fills_them_in_and_nothing_changes_until_saved(self):
        t = self.emptied()
        editor = self.editor(t)
        self.assertFalse(editor.exits.fill_btn.isHidden())
        editor.exits.fill_btn.click()
        self.assertTrue(editor.dirty and editor.exits.fill_btn.isHidden())
        self.assertEqual(self.db.trade(t.id), t)
        self.assertTrue(editor.save())
        self.assertEqual(self.db.trade(t.id).exits, [TradeExit("partial", 4105, 2, 100, True),
                                                     TradeExit("runner", 4100, 1, 0, True, "be")])

    def test_saying_how_the_runner_ended_leaves_its_real_price(self):
        t = self.emptied()
        t.stop_price, t.target_price, t.risk_amount = 4090, 4110, 300
        self.db.save_trade(t)
        for ending in ("Hit Stop Loss", "Hit Take Profit", "Break-even", "Closed Manually"):
            editor = self.editor(self.db.trade(t.id))
            editor.exits.fill_btn.click()
            self.pick(editor.exits.result, ending)
            runner = editor.exits.exits()[-1]
            self.assertEqual((runner.price, runner.pnl, editor.collect().pnl), (4100, 0, 100), ending)

    def test_saying_how_it_ended_leaves_the_fills_p_l(self):
        for price, pnl in ((4091, -270), (4104, 120)):
            (c,) = files.tradovate_performance([files.o(1, BUY, "Market", 3, 4100, "09:00:00"),
                                                files.o(2, SELL, "Market", 3, price, "09:20:00")])
            ti.save(self.db, [c], backup=False)
            t = self.only()
            t.stop_price, t.target_price, t.risk_amount, t.strategy = 4090, 4110, 300, "Reversal"
            self.db.save_trade(t)
            editor = self.editor(self.only())
            self.pick(editor.exit_outcome, "Hit Stop Loss")
            self.assertTrue(editor.save())
            self.assertEqual((self.only().pnl, self.only().exit_outcome, self.only().pnl_typed), (pnl, "sl", False))
            self.db.delete_trade(t.id)

    def test_the_opposite_result_isnt_from_the_fills(self):
        self.review(STOPPED)
        editor = self.editor(self.only())
        editor.win_btn.click()
        self.assertIn("overrid", editor.amount_label.text().lower())
        self.assertFalse(editor.pnl_override.isHidden())
        editor.loss_btn.click()
        self.assertIn("from the fills", editor.amount_label.text().lower())

    def test_ticking_took_partials_by_mistake_loses_nothing(self):
        t = self.emptied()
        t.amount = 96.4
        self.db.save_trade(t)
        editor = self.editor(self.db.trade(t.id))
        editor.exits.toggle.click()
        editor.exits.toggle.click()
        self.assertEqual((editor.amount.text(), editor._outcome()), ("96.40", "win"))
        editor.exits.fill_btn.click()
        self.assertEqual((editor.exits.active(), editor.collect().pnl), (False, 96.4))

    def test_the_button_stays_while_the_rows_are_blank(self):
        editor = self.editor(self.emptied())
        editor.exits.toggle.click()
        self.assertFalse(editor.exits.fill_btn.isHidden())
        editor.exits.fill_btn.click()
        self.assertTrue(editor.exits.fill_btn.isHidden())
        self.assertEqual(self.partials(editor.collect()), [(4105, 2, 100), (4100, 1, 0)])

    def test_the_button_never_changes_your_p_l(self):
        t = self.emptied()
        t.amount = 96.4
        self.db.save_trade(t)
        editor = self.editor(t)
        editor.exits.fill_btn.click()
        self.assertFalse(editor.exits.active() or editor.dirty)
        self.assertIn("Partials left empty: the exits come to +$100.00", editor.exits.story.text())

    def test_what_stands_in_the_way_is_said_at_once_with_the_way_out(self):
        t = self.emptied()
        t.amount, t.exit_outcome, t.pnl_override = 96.4, "manual", True
        self.db.save_trade(t)
        editor = self.editor(self.db.trade(t.id))
        editor.exits.fill_btn.click()
        self.assertIn("trade’s P/L is +$96.40. To fill them in, clear the Outcome and change the amount to 100.",
                      editor.exits.story.text())
        editor.exit_outcome.set_value("")
        editor.amount.setText("100")
        editor.exits.fill_btn.click()
        self.assertEqual(self.partials(editor.collect()), [(4105, 2, 100), (4100, 1, 0)])

    def test_fills_from_before_orders_were_kept_leave_the_runners_ending_to_you(self):
        t = self.emptied()
        with self.db.conn:
            for table in ("trade_evidence", "trade_exit_fills", "trade_orders"):
                self.db.conn.execute(f"DELETE FROM {table}")
        editor = self.editor(t)
        self.assertEqual(editor.exits.story.text(), "3 contracts: 2 at 4105, 1 at 4100.")
        editor.exits.fill_btn.click()
        self.assertTrue(editor.save())
        self.assertEqual(self.db.trade(t.id).exits[-1].result, "")

    def test_no_button_and_no_line_without_two_exits(self):
        self.review(STOPPED)
        self.assertTrue(self.editor(self.only()).exits.fill_btn.isHidden())
        for t in (Trade(), self.db.trade(self.typed())):
            editor = self.editor(t)
            self.assertTrue(editor.exits.fill_btn.isHidden() and editor.exits.story.isHidden())

    def test_a_changed_target_doesnt_move_a_real_exit(self):
        self.review(ALL_HIT)
        t = self.only()
        t.target_price, t.strategy = 4115, "Reversal"
        self.db.save_trade(t)
        editor = self.editor(self.only())
        editor.target.setText("4130")
        editor.stop.setText("4080")
        self.assertTrue(editor.save())
        self.assertEqual((self.partials(self.only()), self.only().pnl), (self.partials(t), 300))

    def test_a_changed_stop_doesnt_change_the_p_l_of_one_that_was_stopped_out(self):
        for orders, pnl in ((STOPPED, -300), (IN_PROFIT, 120)):
            self.review(orders)
            t = self.only()
            t.strategy = "Reversal"
            self.db.save_trade(t)
            editor = self.editor(t)
            self.assertNotIn("overrid", editor.amount_label.text().lower() + editor.subtitle.text().lower()
                             + editor.pnl_info.text().lower())
            self.assertFalse(self.only().pnl_typed, "a P/L from the fills isn't marked as typed in the lists")
            editor.stop.setText("4070")
            editor.risk.setText("900")
            self.assertTrue(editor.save())
            self.assertEqual(self.only().pnl, pnl)
            self.db.delete_trade(t.id)

    def test_an_amount_you_type_over_the_fills_is_yours(self):
        self.review(STOPPED)
        t = self.only()
        t.strategy = "Reversal"
        self.db.save_trade(t)
        editor = self.editor(t)
        editor.amount.clear()
        QTest.keyClicks(editor.amount, "310")
        self.assertIn("overrid", editor.amount_label.text().lower())
        self.assertFalse(editor.pnl_override.isHidden())
        self.assertTrue(editor.save())
        self.assertEqual((self.only().pnl, self.only().pnl_typed), (-310, True))


class Files(Case):
    def test_every_csv_format_gives_the_partials(self):
        orders = [(n, side, "Market", qty, price, when, "Filled") for n, side, _k, qty, price, when, _s in
                  (x for x in HELD_ONE if x[-1] == "Filled")]
        for read in (files.tradovate_fills, files.tradovate_orders, files.tradovate_performance,
                     files.tradovate_positions, files.deepcharts, files.generic_fills, files.generic_trades):
            with self.subTest(read.__name__):
                (c,) = read([files.o(x[0] % 100, *x[1:5], x[5].strftime("%H:%M:%S")) for x in orders])
                saved = ti.save(self.db, [c], backup=False)
                self.assertEqual(saved.failed, [])
                t = self.only()
                if read is files.tradovate_positions and not t.exits:   # (it may give one average exit)
                    self.assertEqual(len(c.exits), 1)
                else:
                    self.assertEqual(self.partials(t), [(4105, 2, 100), (4100, 1, 0)])
                    self.assertIn(t.exits[-1].result, ("", "manual"))    # no order or a market order: never "stopped"
                self.db.delete_trade(t.id)

    def test_a_file_whose_p_l_isnt_the_fills_leaves_them_empty(self):
        (c,) = files.tradovate_fills([files.o(1, BUY, "Market", 2, 4100, "09:00:00"),
                                      files.o(2, SELL, "Market", 1, 4105, "09:20:00"),
                                      files.o(3, SELL, "Market", 1, 4110, "09:30:00")])
        c.file_pnl = 146.0
        ti.save(self.db, [c], backup=False)
        self.assertEqual((self.only().exits, self.only().pnl), ([], 146.0))


def orders_report(orders: list[tuple]):
    """The Orders file with the prices its stops and limits were at."""
    return files.grouped("tradovate_orders", files.header("tradovate_orders.csv"), [
        {"Order ID": number, "Account": files.ACCOUNT, "B/S": side.title(), "Quantity": qty, "Contract": "MGCZ6",
         "Type": kind, "Status": "Canceled" if status == CANCELLED else status, "Timestamp": files.clock(at_),
         **({"Stop Price" if kind == "Stop" else "Limit Price": price} if kind != "Market" else {}),
         **({"avgPrice": price, "filledQty": qty, "Fill Time": files.clock(at_)} if status != CANCELLED else {})}
        for number, side, kind, qty, price, at_, status in
        [(*x[:2], {"Stop Loss": "Stop", "Take Profit": "Limit"}.get(x[2], x[2]), *x[3:]) for x in orders]])


class OneAfterTheOther(opened.FileCase, Case):
    """The same trade from a file and from the screenshot import: what one knows better is added, and nothing true is lost."""

    def file_in(self, route, orders):
        preview = self.preview(route, orders)
        saved = ti.save(self.db, preview.candidates, backup=False,
                        updates=[c.update for c in preview.candidates if c.update is not None])
        self.assertEqual((saved.failed, saved.update_skipped), ([], []))

    def story(self) -> str:
        return trade_exits.story(self.db.track(self.only().id))

    def test_a_stop_that_slipped_is_one_exit_in_every_file(self):
        slipped = [o(1, BUY, "Market", 3, 4100, "09:00:00"), o(2, SELL, "Market", 1, 4095, "09:20:00"),
                   o(3, SELL, "Market", 2, 4094.9, "09:20:00")]
        for route in (files.tradovate_fills, files.tradovate_performance, files.tradovate_positions, files.deepcharts):
            self.file_in(route, slipped)
            t = self.only()
            self.assertEqual((t.exits, t.exit_outcome, t.pnl), ([], "", -152), route.__name__)
            self.assertEqual(self.story(), "Closed in one go: all 3 contracts at about 4094.93.")
            self.db.delete_trade(t.id)

    def test_sync_says_how_the_runner_of_a_file_ended(self):
        self.file_in(files.tradovate_fills, HELD_ONE)
        self.assertEqual(self.only().exits[-1].result, "")
        dialog = self.review(HELD_ONE, apply=False)
        (card,) = dialog.cards
        self.assertEqual(card.boxes[fs.ENDING].text(), "Fill in how the runner ended: Break-even")
        dialog._apply()
        self.assertEqual(self.only().exits[-1].result, "be")
        self.assertEqual(self.review(HELD_ONE, apply=False).cards, [])

    def test_a_target_hit_after_the_last_sync_isnt_called_missed(self):
        bracket = [o(1, BUY, "Market", 2, 4100, "09:00:00"), o(2, SELL, "Take Profit", 2, 4110, "09:00:00", WORKING),
                   o(3, SELL, "Stop Loss", 2, 4090, "09:00:00", WORKING)]
        hit = [bracket[0], o(2, SELL, "Take Profit", 2, 4110, "09:20:00"),
               o(3, SELL, "Stop Loss", 2, 4090, "09:20:00", CANCELLED)]
        for route in (files.tradovate_fills, files.tradovate_performance):
            self.bring(bracket, "09:10:00")
            self.file_in(route, hit)
            self.assertFalse(self.only().is_open)
            self.assertEqual(self.story(), "Closed in one go: all 2 contracts at 4110.")
            if route is files.tradovate_fills:
                self.review(hit)
                self.assertEqual((self.story(), self.only().exit_outcome),
                                 ("Take profit hit: all 2 contracts at 4110.", "tp"))
            self.db.delete_trade(self.only().id)

    def test_an_orders_file_doesnt_bring_a_deleted_target_back(self):
        self.review(HELD_ONE)
        said = self.story()
        self.file_in(orders_report, HELD_ONE)
        self.assertEqual(self.story(), said)
        self.db.delete_trade(self.only().id)
        self.file_in(orders_report, HELD_ONE)   # alone, it can't say which target was deleted when
        self.assertEqual(self.story(), "3 contracts: 2 at 4105 (take profit), 1 at 4100 (stop, break-even).")

    def test_partials_you_took_out_stay_out(self):
        for first in (lambda: self.review(HELD_ONE), lambda: self.file_in(orders_report, HELD_ONE)):
            first()
            t = self.only()
            self.assertEqual(len(t.exits), 2)
            t.strategy = "Reversal"
            self.db.save_trade(t)
            editor = self.editor(self.only())
            editor.exits.toggle.click()
            self.assertTrue(editor.save())
            self.file_in(orders_report, HELD_ONE)
            self.assertEqual(self.only().exits, [])
            self.db.delete_trade(t.id)

    def test_answering_how_it_ended_doesnt_stop_a_sync_from_finishing_it(self):
        whole = [o(1, BUY, "Market", 3, 4100, "09:00:00"), o(2, SELL, "Limit", 1, 4105, "09:05:00"),
                 o(4, SELL, "Limit", 1, 4110, "09:20:00"), o(5, SELL, "Stop", 1, 4098, "09:40:00")]
        for closed in (1, 2):
            self.file_in(files.tradovate_performance, [(*whole[0][:3], closed, *whole[0][4:]), *whole[1:closed + 1]])
            t = self.only()
            t.strategy = "Reversal"
            self.db.save_trade(t)
            editor = self.editor(self.only())
            self.pick(editor.exits.result if t.exits else editor.exit_outcome, "Hit Take Profit")
            self.assertTrue(editor.save())
            self.review(whole)
            t = self.only()
            self.assertEqual((t.contracts, t.pnl, [(x.price, x.pnl, x.result) for x in t.exits]),
                             (3, 130, [(4105, 50, ""), (4110, 100, ""), (4098, -20, "sl")]))
            self.db.delete_trade(t.id)


class WhatCountsAsOne(unittest.TestCase):
    def parts(self, *exits: Exit, targets=()) -> list[tuple]:
        return [(p.price, p.qty, p.how) for p in trade_exits.parts(Track(exits=exits, targets=targets))]

    def x(self, price, when, order="", how="", qty=1) -> Exit:
        return Exit(f"{order}{price}{when}", price, qty, at(when), 10.0, order_id=order, how=how)

    def test_one_order_in_pieces(self):
        self.assertEqual(self.parts(self.x(4105, "09:20:00", "7", "hand"), self.x(4106, "09:25:00", "7", "hand")),
                         [(4105.5, 2, "hand")])

    def test_two_stops_that_slipped_apart(self):
        self.assertEqual(self.parts(self.x(4090, "09:20:00", "7", "stop"), self.x(4089.8, "09:20:01", "8", "stop")),
                         [(4089.9, 2, "stop")])

    def test_two_targets_in_the_same_second_are_two_exits(self):
        self.assertEqual(len(self.parts(self.x(4105, "09:20:00", "7", "target"),
                                        self.x(4110, "09:20:00", "8", "target"))), 2)

    def test_a_stop_and_a_target_in_the_same_second_are_two_exits(self):
        self.assertEqual(len(self.parts(self.x(4105, "09:20:00", "7", "target"),
                                        self.x(4105, "09:20:00", "8", "stop"))), 2)

    def test_dollars_add_up_to_the_cent(self):
        made = [trade_exits.Part(1, 1, v, at("09:00:00"), "") for v in (3.333333, 3.333333, 3.333334)]
        self.assertEqual(trade_exits.dollars(made), [3.33, 3.33, 3.34])

    def test_contracts_that_dont_add_up_are_refused(self):
        made = trade_exits.parts(Track(exits=(self.x(1, "09:00:00"), self.x(2, "09:05:00"))))
        self.assertEqual(trade_exits.left_empty(made, 2, 20), "")
        self.assertIn("closed 2 contracts and the trade is for 1", trade_exits.left_empty(made, 1, 20))
        self.assertIn("no P/L", trade_exits.left_empty([replace(made[0], pnl=None)], 1, 20))

    def test_a_target_nobody_can_vouch_for_isnt_called_missed(self):
        track = Track(exits=(self.x(4090, "09:20:00", "7", "stop"),), targets=(Target(4105, 1, None),))
        self.assertEqual(trade_exits.story(track), "Stopped out in profit: 1 contract at 4090.")


if __name__ == "__main__":
    unittest.main()
