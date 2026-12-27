"""Order patterns that were once read wrongly: targets deleted and replaced, a stop split by making it
smaller, breakeven trades, and a position turned round by one order.

Run (from anywhere):
    python -I -B -X utf8 -m unittest discover -s tests -p "test_tricky_orders.py" -v

Nothing here opens the live journal or the network (see the modules the helpers come from). Every order below is made up.
The expected numbers are hand arithmetic: MGC makes $10 a point for each contract.
"""
from __future__ import annotations

import sys
import unittest
from datetime import date
from pathlib import Path

TESTS = Path(__file__).resolve().parent
for _p in (str(TESTS), str(TESTS.parent)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import test_fill_review_dialog as dialogs  # noqa: E402  (first: it sets the data folder and the one QApplication)
import test_tracking as orders  # noqa: E402
from test_fill_review_dialog import NEW_TRADE  # noqa: E402
from test_tracking import BUY, CANCELLED, DAY, SELL, WORKING, o  # noqa: E402

import test_order_match as files  # noqa: E402
import fill_review as fs  # noqa: E402
import fill_review_view  # noqa: E402
import config  # noqa: E402
from db import Trade  # noqa: E402
from orders_panel import order_rows  # noqa: E402

setUpModule, tearDownModule = dialogs.setUpModule, dialogs.tearDownModule
E2 = o(1, BUY, "Market", 2, 4100, "09:00:00")
STOP = o(3, SELL, "Stop Loss", 2, 4095, "09:00:00", WORKING)


class TargetsReplaced(orders.Case):
    TP = o(2, SELL, "Take Profit", 2, 4105, "09:01:00", CANCELLED)        # nearer than the two that replaced it
    OPEN = [E2, TP, STOP, o(4, SELL, "Limit", 1, 4108, "09:01:00", WORKING),
            o(5, SELL, "Limit", 1, 4110, "09:01:00", WORKING)]
    CLOSED = [E2, TP, o(3, SELL, "Stop Loss", 1, 4095, "09:10:00", CANCELLED), o(4, SELL, "Limit", 1, 4108, "09:05:00"),
              o(5, SELL, "Limit", 1, 4110, "09:10:00")]

    def panel(self, trade, track) -> list[tuple]:
        rows = order_rows(track, date.fromisoformat(DAY), trade.is_open, trade.stop_price, trade.target_price)
        return [(r.name, r.price, r.note) for r in rows if r.name.startswith(("Target", "Cancelled target"))]

    def test_a_deleted_target_is_not_the_take_profit(self):
        ((trade, track),) = self.saved(self.CLOSED)
        self.assertEqual((trade.target_price, trade.rr), (4110, 2.0))      # the furthest: 10 points over 5
        listed = [("Cancelled target", 4105, "Cancelled while the trade was open"), ("Target 1", 4108, "Filled"),
                  ("Target 2", 4110, "Filled")]
        self.assertEqual(self.panel(trade, track), listed)

    def test_not_while_the_trade_is_open_either(self):
        ((_trip, planned),) = self.arrive(self.OPEN, "09:02:00")
        self.assertEqual(planned.prices["target_price"][0], 4110)
        self.assertIn("This position still had 2 take profit orders. ", " ".join(planned.notes))

    def test_nor_when_the_entry_row_shows_it_in_a_column(self):
        sent = orders.payload(self.CLOSED)
        next(r for r in sent["orders"] if r["type"] == "Market")["takeProfit"] = "4105"
        parsed = fs.parse_payload(sent)
        trips = fs.round_trips(parsed.fills, parsed.orders)
        self.assertEqual(fs.planned_prices(trips[0], trips, parsed.orders).prices["target_price"][0], 4110)

    def test_it_counts_when_there_is_nothing_else_and_says_it_was_cancelled(self):
        ((trade, track),) = self.saved([E2, self.TP, o(3, SELL, "Stop Loss", 2, 4095, "09:10:00")])
        self.assertEqual(trade.target_price, 4105)
        self.assertEqual(self.panel(trade, track), [("Cancelled target", 4105, "Cancelled while the trade was open")])
        ((_trip, planned),) = self.arrive([E2, self.TP, o(3, SELL, "Stop Loss", 2, 4095, "09:10:00")])
        self.assertIn("(cancelled 9:01:00 am)", planned.prices["target_price"][1])

    def test_targets_cancelled_by_the_stop_out_still_count(self):
        ((trade, _track),) = self.saved([E2, self.TP, o(3, SELL, "Stop Loss", 2, 4095, "09:10:00"),
                                         o(4, SELL, "Limit", 1, 4108, "09:10:01", CANCELLED),
                                         o(5, SELL, "Limit", 1, 4110, "09:10:01", CANCELLED)])
        self.assertEqual(trade.target_price, 4110)

    def test_one_deleted_long_before_the_last_ones_is_not_used(self):
        """The last targets and the stop are cancelled by hand a few seconds before the market exit."""
        ((trade, _track),) = self.saved([E2, self.TP, o(3, SELL, "Stop Loss", 2, 4095, "09:09:56", CANCELLED),
                                         o(4, SELL, "Limit", 1, 4107, "09:09:52", CANCELLED),
                                         o(5, SELL, "Limit", 1, 4110, "09:09:55", CANCELLED),
                                         o(6, SELL, "Market", 2, 4102, "09:10:00")])
        self.assertEqual(trade.target_price, 4110)

    def test_nor_from_an_orders_file(self):
        p = files.P()                                                      # long from 25600, 10:00:00 to 10:05:00
        rows = [files.limit(25610, "10:01:00", "l1"), files.limit(25630, "10:04:52", "l2"),
                files.limit(25640, "10:04:55", "l3")]
        read = files.om.match([p], files.frame(p) + rows, files.src(files.T_LAST_CHANGE))[0]
        self.assertEqual(read.targets, (25630, 25640))

    def test_a_further_target_beside_the_one_in_the_entry_rows_column(self):
        """With several take profits the furthest from the entry is the Take profit: the column's 4115 both times."""
        rows = [E2, o(2, SELL, "Take Profit", 1, 4115, "09:10:00"), o(4, SELL, "Limit", 1, 4105, "09:05:00"),
                o(3, SELL, "Stop Loss", 1, 4095, "09:10:00", CANCELLED)]
        for listed, expected in ((rows, 4115), ([rows[0], rows[1], rows[3]], 4115)):
            sent = orders.payload(listed)
            next(r for r in sent["orders"] if r["type"] == "Market")["takeProfit"] = "4115"
            parsed = fs.parse_payload(sent)
            trips = fs.round_trips(parsed.fills, parsed.orders)
            planned = fs.planned_prices(trips[0], trips, parsed.orders)
            self.assertEqual(planned.prices["target_price"][0], expected)


class StopSplitByMakingItSmaller(orders.Case):
    SPLIT = [E2, o(3, SELL, "Stop Loss", 1, 4095, "09:01:00", WORKING),
             o(4, SELL, "Stop", 1, 4097, "09:01:00", WORKING)]
    HALF_OUT = [E2, SPLIT[1], o(4, SELL, "Stop", 1, 4097, "09:05:00")]
    OUT = [E2, o(3, SELL, "Stop Loss", 1, 4095, "09:06:00"), HALF_OUT[2]]

    def test_the_second_stop_is_never_part_of_the_initial_one(self):
        # (5 x 2 x $10 = 100; -30 - 50 = -80)
        for name, earlier in (("after the split", (self.SPLIT, "09:01:30")),
                              ("half of it out", (self.HALF_OUT, "09:05:30")),
                              ("only after the close", None)):
            with self.subTest(first_shot=name):
                self.setUp()
                if earlier:
                    self.arrive(*earlier)
                ((trade, track),) = self.saved(self.OUT)
                self.assertEqual((trade.stop_price, trade.risk_amount, trade.pnl, round(trade.r_multiple, 6)),
                                 (4095, 100, -80, -0.8))
                self.assertEqual(([(leg.price, leg.qty) for leg in track.initial], track.moved), ([(4095, 2)], True))

    def test_nor_when_the_first_was_a_plain_stop(self):
        """Its row then says no more than the second's: it is left blank, unless a screenshot saw it before the split."""
        split = [E2, o(3, SELL, "Stop", 1, 4095, "09:01:00", WORKING), self.SPLIT[2]]
        out = [E2, o(3, SELL, "Stop", 1, 4095, "09:06:00"), self.HALF_OUT[2]]
        before = [E2, o(3, SELL, "Stop", 2, 4095, "09:00:10", WORKING)]
        for first, taken, expected in ((split, "09:01:30", (None, None)), (before, "09:00:30", (4095, 100))):
            with self.subTest(taken=taken):
                self.setUp()
                self.arrive(first, taken)
                ((trade, track),) = self.saved(out)
                self.assertEqual((trade.stop_price, trade.risk_amount), expected)
        self.setUp()
        self.arrive(split, "09:01:30")
        ((_trade, track),) = self.saved(out)
        self.assertEqual(track.method, "several stops, and nothing says which was there at the start")


class NotMoved(orders.Case):
    def moved(self, rows: list[tuple], first: list[tuple]) -> bool | None:
        self.arrive(first, "09:00:20")
        ((_trade, track),) = self.saved(rows)
        self.assertEqual(([leg.price for leg in track.initial], track.state), ([4095], "proved"))
        return track.moved

    def test_a_stop_replaced_by_two_at_its_own_price(self):
        rows = [E2, o(3, SELL, "Stop Loss", 2, 4095, "09:01:00", CANCELLED), o(4, SELL, "Stop", 1, 4095, "09:05:00"),
                o(5, SELL, "Stop", 1, 4095, "09:05:00")]
        self.assertIs(self.moved(rows, [E2, STOP]), False)

    def test_a_stop_that_went_with_its_own_target(self):
        first = [o(1, BUY, "Market", 1, 4100, "09:00:00"), o(3, SELL, "Stop Loss", 1, 4095, "09:00:00", WORKING)]
        rows = [first[0], o(2, SELL, "Take Profit", 1, 4105, "09:05:00"),
                o(3, SELL, "Stop Loss", 1, 4095, "09:05:00", CANCELLED),
                o(4, BUY, "Limit", 1, 4102, "09:01:00"), o(5, SELL, "Take Profit", 1, 4110, "09:10:00"),
                o(6, SELL, "Stop Loss", 1, 4095, "09:10:00", CANCELLED)]
        self.assertIs(self.moved(rows, first), False)

    def test_not_known_when_some_was_left_without_a_stop(self):
        rows = [E2, o(3, SELL, "Stop Loss", 2, 4095, "09:01:00", CANCELLED), o(4, SELL, "Stop", 1, 4095, "09:05:00"),
                o(5, SELL, "Market", 1, 4096, "09:06:00")]
        self.assertIsNone(self.moved(rows, [E2, STOP]))

    def test_not_known_when_only_a_stop_that_had_filled_was_left(self):
        first = [o(1, BUY, "Market", 1, 4100, "09:00:00"), o(3, SELL, "Stop Loss", 1, 4095, "09:00:00", WORKING)]
        rows = [first[0], o(3, SELL, "Stop Loss", 1, 4095, "09:06:00", CANCELLED),
                o(4, BUY, "Limit", 1, 4102, "09:01:00"), o(6, SELL, "Stop Loss", 1, 4097.5, "09:05:00"),
                o(7, SELL, "Market", 1, 4096, "09:08:00")]
        self.assertIsNone(self.moved(rows, first))


class DirectionFromTheFills(orders.Case):
    def test_a_breakeven_trade_read_after_the_close(self):
        for side, out, way in ((BUY, SELL, "long"), (SELL, BUY, "short")):
            with self.subTest(way):
                self.setUp()
                ((trade, _track),) = self.saved([o(1, side, "Market", 2, 4100, "09:00:00"),
                                                 o(3, out, "Stop Loss", 2, 4100, "09:05:00")])
                self.assertEqual((trade.stop_price, trade.risk_amount), (None, None))      # no stop is invented
                self.assertIn(f"·  {way}  ·  Breakeven", fill_review_view._trade_label(trade))
                self.assertEqual(config.direction(trade.entry_price, trade.stop_price, trade.opened), way)

    def test_a_typed_entry_and_stop_still_decide(self):
        ((trade, _track),) = self.saved([E2, o(3, SELL, "Stop Loss", 2, 4100, "09:05:00")])
        trade.stop_price = 4105.0
        self.db.save_trade(trade)
        self.assertIn("short", fill_review_view._trade_label(self.db.trade(trade.id)))

    def test_a_trade_of_the_other_direction_is_no_duplicate(self):
        ((trade, _track),) = self.saved([E2, o(3, SELL, "Stop Loss", 2, 4100, "09:05:00")])
        ((trip, _planned),) = self.arrive([o(11, SELL, "Market", 2, 4100, "09:00:30"),
                                          o(12, BUY, "Market", 2, 4099, "09:05:00")])
        self.assertIsNone(fs.probable_duplicate(trip, [trade]))
        typed = Trade(id=9, trade_date=DAY, trade_time="09:00", symbol=trade.symbol, entry_price=4100.0, contracts=2)
        self.assertIsNotNone(fs.probable_duplicate(trip, [typed]))


class Flip(dialogs.DialogCase):
    """Buy 2 at 4100, sell 4 at 4105, buy 2 at 4100: a long and a short, $100 each."""
    ROWS = [dialogs.row("MGCZ2026", "Buy", 2, "4,100.0", "09:00:00", 101),
            dialogs.row("MGCZ2026", "Sell", 4, "4,105.0", "09:05:00", 102),
            dialogs.row("MGCZ2026", "Buy", 2, "4,100.0", "09:10:00", 103)]

    def chosen(self, dialog) -> list:
        return [(c.p.trip.direction, self.choice(c)) for c in dialog.cards]

    def test_both_trades_are_set_to_be_created(self):
        dialog = self.open(self.ROWS)
        self.assertEqual(self.chosen(dialog), [("long", NEW_TRADE), ("short", NEW_TRADE)])
        self.assertEqual(dialog.older_cards, [])
        dialog._apply()
        self.assertEqual([(t.trade_time, t.pnl) for t in reversed(self.db.trades())], [("09:00", 100), ("09:05", 100)])
        self.assertIn("Created 2 new trades", dialogs.BOXES[0][2])
        self.assertEqual(self.open(self.ROWS).cards, [])


    def test_only_the_latest_when_the_other_half_may_be_in_the_journal(self):
        self.add_trade("09:00", entry_price=4100.0, contracts=2)
        dialog = self.open(self.ROWS)
        self.assertNotIn(("long", NEW_TRADE), self.chosen(dialog))

    def test_positions_before_the_flip_are_left_alone(self):
        before = [dialogs.row("MGCZ2026", "Buy", 1, "4,090.0", "07:00:00", 91),
                  dialogs.row("MGCZ2026", "Sell", 1, "4,091.0", "07:10:00", 92)]
        self.assertEqual(self.chosen(self.open(before + self.ROWS)),
                         [("long", None), ("long", NEW_TRADE), ("short", NEW_TRADE)])


if __name__ == "__main__":
    unittest.main()
