"""Order tracking (tracking.py): the stops, targets and exits a trade really had, read from its orders and
kept with the trade.

Run (from anywhere):
    python -I -B -X utf8 -m unittest discover -s tests -p "test_tracking.py" -v

Nothing here opens the live journal: AFTERBELL_JOURNAL_DIR points at a temporary folder before any app module is imported.
Every order below is made up. The expected numbers are hand arithmetic: MGC makes $10 a point for each contract.
"""
from __future__ import annotations

import atexit
import itertools
import os
import shutil
import sys
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

CODE = Path(__file__).resolve().parents[1]
TESTS = Path(__file__).resolve().parent
TMP = Path(tempfile.mkdtemp(prefix="tj-tracking-"))
atexit.register(shutil.rmtree, TMP, ignore_errors=True)

# The data folder has to be chosen before config.py is imported (it reads the environment once).
if "config" not in sys.modules:                   # else another test module of the same run got there first
    os.environ["AFTERBELL_JOURNAL_DIR"] = str(TMP)
for _p in (str(TESTS), str(CODE)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import config  # noqa: E402
import trader  # noqa: E402, F401

assert Path(config.DATA_DIR).resolve().is_relative_to(Path(tempfile.gettempdir()).resolve()), \
    f"config.DATA_DIR is not a temp folder: {config.DATA_DIR}"

import fill_review as fs  # noqa: E402
import trade_exits  # noqa: E402
import tracking  # noqa: E402
import trade_import as ti  # noqa: E402
from db import Database, Trade  # noqa: E402

DAY = "2026-12-03"
BUY, SELL = "buy", "sell"
FILLED, CANCELLED, WORKING = "Filled", "Cancelled", "Working"
FIRST = 480000000100   # a broker's order numbers have 12 digits and rise as orders are placed
BRACKET = {"stop_price", "target_price", "risk_amount"}
_numbers = itertools.count(1)


def o(number: int, side: str, kind: str, qty: int, price: float, time: str, status: str = FILLED) -> tuple:
    """One row of the panel's Orders table, as it shows last (Sydney time); a filled one filled at its price."""
    return FIRST + number, side, kind, qty, price, at(time), status


def at(time: str) -> datetime:
    return datetime.fromisoformat(f"{DAY} {time}")


def payload(orders: list[tuple], taken: str = "16:00:00", columns: dict | None = None) -> dict:
    """The message for these orders. `columns`: order number -> (Stop Loss, Take Profit) its row shows in
    those columns (a bracket's entry order)."""
    rows, listed, columns = [], [], columns or {}
    for n, (number, side, kind, qty, price, when, status) in enumerate(reversed(orders)):   # newest first, as on screen
        done = status == FILLED
        cells = {"table": "table 1", "row": n, "symbol": "MGCZ2026", "side": side.title(), "qty": str(qty),
                 "status": status, "time": str(when), "orderId": str(number)}
        stop = "Stop" in kind
        listed.append(dict(cells, type=kind, limitPrice="" if stop or kind == "Market" else str(price),
                           stopPrice=str(price) if stop else "", filledQty=str(qty if done else 0)))
        if number - FIRST in columns:
            listed[-1].update(zip(("stopLoss", "takeProfit"), (str(v or "") for v in columns[number - FIRST])))
        if done:
            rows.append(dict(cells, price=str(price)))
    return {"source": "tradingview", "locale": "en-AU",
            "readAt": f"{at(taken) - timedelta(hours=11)}Z".replace(" ", "T"),
            "timeZone": {"kind": "offset", "minutes": 660, "shown": "UTC+11"}, "fills": rows, "orders": listed}


class Case(unittest.TestCase):
    def setUp(self):
        self.db = Database(TMP / f"journal-{next(_numbers)}.db")
        self.addCleanup(self.db.conn.close)

    def arrive(self, orders: list[tuple], taken: str = "16:00:00",
               columns: dict | None = None) -> list[tuple[fs.RoundTrip, fs.Planned]]:
        """A screenshot arrives and is worked out, as main.review_fills and the review window do."""
        parsed = fs.parse_payload(payload(orders, taken, columns))
        self.assertEqual(parsed.problems, [])
        self.db.add_sightings(fs.sightings_of(parsed))
        trips = fs.round_trips(parsed.fills, parsed.orders)
        return [(t, fs.planned_prices(t, trips, parsed.orders, self.db.sightings(fs.sighted_as(t))))
                for t in trips]

    def saved(self, orders: list[tuple], taken: str = "16:00:00", columns: dict | None = None) -> list:
        """Each trade of the screenshot, created in the journal: (the trade, what was kept of its orders)."""
        out = []
        for trip, planned in self.arrive(orders, taken, columns):
            self.assertEqual(trip.doubts, [])
            trade_id, _notes = fs.create(self.db, trip, fields=BRACKET, planned=planned)
            out.append((self.db.trade(trade_id), self.db.track(trade_id)))
        return out

    def check(self, track: tracking.Track, initial, final, moved, targets, exits, risk, total):
        """`initial` / `final`: (price, quantity); `moved`: (moved?, between, at); `targets`: (price, quantity, filled);
        `exits`: (price, quantity, time, dollars, R); `total`: (dollars, R)."""
        self.assertEqual([(leg.price, leg.qty) for leg in track.initial], initial)
        self.assertEqual([(leg.price, leg.qty) for leg in track.final], final)
        self.assertEqual((track.moved, track.moved_from, track.moved_at), moved)
        self.assertEqual([(t.price, t.qty, t.filled) for t in track.targets], targets)
        self.assertEqual([(x.price, x.qty, x.at, x.pnl, x.r if x.r is None else round(x.r, 6)) for x in track.exits],
                         exits)
        self.assertEqual(track.risk, risk)
        self.assertEqual((track.pnl, track.r if track.r is None else round(track.r, 6)), total)


UNTOLD = (None, None, None)
BRACKET_ROWS = lambda out, stop=4090, target=4110: [   # long 2 from 4100 with a bracket, as it ended at `out`
    o(1, BUY, "Market", 2, 4100, "09:00:00"), o(2, SELL, "Take Profit", 2, target, "09:02:00", CANCELLED),
    o(3, SELL, "Stop Loss", 2, stop, out, CANCELLED)]
NOVEMBER_25 = [
    o(1, SELL, "Limit", 2, 4100, "10:00:00"),
    o(3, BUY, "Stop Loss", 2, 4110, "10:03:00", CANCELLED), o(2, BUY, "Take Profit", 2, 4090, "10:04:00", CANCELLED),
    o(4, BUY, "Limit", 1, 4095, "10:10:00", CANCELLED), o(5, BUY, "Limit", 1, 4088, "10:10:00", CANCELLED),
    o(6, BUY, "Stop", 1, 4106, "10:10:00"), o(7, BUY, "Stop", 1, 4106, "10:10:00")]


class OwnersCases(Case):
    maxDiff = None

    def test_1_take_profit_replaced_by_two_both_hit(self):
        ((trade, track),) = self.saved(BRACKET_ROWS("09:10:01") + [
            o(4, SELL, "Limit", 1, 4105, "09:05:00"), o(5, SELL, "Limit", 1, 4115, "09:10:00")])
        # risk 10 x 2 x $10 = 200; 5 x $10 = 50 and 15 x $10 = 150
        self.check(track, [(4090, 2)], [(4090, 2)], UNTOLD, [(4105, 1, 1), (4110, 2, 0), (4115, 1, 1)],
                   [(4105, 1, at("09:05:00"), 50, 0.25), (4115, 1, at("09:10:00"), 150, 0.75)], 200, (200, 1))
        # the furthest of the two that replaced it is the Take profit (the rule for several targets); the Partials
        # section names both, and not the one deleted
        self.assertEqual((trade.stop_price, trade.target_price, trade.risk_amount, trade.pnl), (4090, 4115, 200, 200))
        self.assertEqual(track.state, tracking.LAST)
        self.assertEqual(trade_exits.story(track, trade.contracts),
                         "2 contracts: 1 at 4105 (take profit 1), 1 at 4115 (take profit 2).")

    def test_2_one_take_profit_hit_and_the_rest_stopped_out(self):
        orders = [o(1, BUY, "Market", 2, 4100, "09:30:00"), o(2, SELL, "Take Profit", 2, 4110, "09:32:00", CANCELLED),
                  o(4, SELL, "Limit", 1, 4106, "09:35:00"), o(3, SELL, "Stop Loss", 1, 4090, "09:40:00"),
                  o(5, SELL, "Limit", 1, 4115, "09:40:01", CANCELLED)]
        ((trade, track),) = self.saved(orders)
        # the stop's row shows the 1 contract that was left, but it came with an entry for 2: 10 x 2 x $10 = 200
        self.check(track, [(4090, 2)], [(4090, 1)], UNTOLD, [(4106, 1, 1), (4110, 2, 0), (4115, 1, 0)],
                   [(4106, 1, at("09:35:00"), 60, 0.3), (4090, 1, at("09:40:00"), -100, -0.5)], 200, (-40, -0.2))
        self.assertEqual((trade.risk_amount, trade.pnl, round(trade.r_multiple, 6)), (200, -40, -0.2))

    def test_3_stop_split_into_two(self):
        bracket = BRACKET_ROWS("09:20:00")
        ((trade, track),) = self.saved(bracket + [
            o(4, SELL, "Stop", 1, 4092, "09:35:00"), o(5, SELL, "Stop", 1, 4090, "09:37:00")])
        self.check(track, [(4090, 2)], [(4092, 1), (4090, 1)], (True, at("09:20:00"), at("09:35:00")), [(4110, 2, 0)],
                   [(4092, 1, at("09:35:00"), -80, -0.4), (4090, 1, at("09:37:00"), -100, -0.5)], 200, (-180, -0.9))
        self.assertEqual((trade.stop_price, trade.risk_amount), (4090, 200))

    def test_3_split_at_the_same_price_is_not_a_move(self):
        ((_trade, track),) = self.saved(BRACKET_ROWS("09:20:00") + [
            o(4, SELL, "Stop", 1, 4090, "09:35:00"), o(5, SELL, "Stop", 1, 4090, "09:35:00")])
        self.assertEqual((track.moved, track.pnl, track.r), (None, -200, -1))

    def test_4_split_stops_merged_back_into_one(self):
        ((_trade, track),) = self.saved(BRACKET_ROWS("09:20:00") + [
            o(4, SELL, "Stop", 1, 4090, "09:30:00", CANCELLED), o(5, SELL, "Stop", 1, 4090, "09:30:00", CANCELLED),
            o(6, SELL, "Stop", 2, 4092, "09:40:00")])
        # the last stop's row only shows where it ended, so it moved some time after the first was cancelled: 8 x 2 x $10
        self.check(track, [(4090, 2)], [(4092, 2)], (True, at("09:20:00"), at("09:40:00")), [(4110, 2, 0)],
                   [(4092, 2, at("09:40:00"), -160, -0.8)], 200, (-160, -0.8))

    def test_4_two_stops_from_the_start_are_averaged(self):
        ((trade, track),) = self.saved([
            o(1, BUY, "Market", 3, 4100, "09:00:00"),
            o(2, SELL, "Stop Loss", 1, 4090, "09:30:00", CANCELLED),
            o(3, SELL, "Stop Loss", 2, 4084, "09:30:00", CANCELLED),
            o(4, SELL, "Stop", 3, 4092, "09:40:00")])
        # (1 x 4090 + 2 x 4084) / 3 = 4086; 14 x 3 x $10 = 420; 8 x 3 x $10 = 240
        self.check(track, [(4090, 1), (4084, 2)], [(4092, 3)], (True, at("09:30:00"), at("09:40:00")), [],
                   [(4092, 3, at("09:40:00"), -240, round(-240 / 420, 6))], 420, (-240, round(-240 / 420, 6)))
        self.assertEqual((trade.stop_price, trade.risk_amount), (4086, 420))
        self.assertIn("average of 2 stops", track.method)

    BREAKEVEN = [o(1, BUY, "Market", 2, 4100, "09:00:00"), o(2, SELL, "Take Profit", 2, 4110, "09:20:01", CANCELLED)]

    def test_5_stop_dragged_to_breakeven_seen_only_once(self):
        ((trade, track),) = self.saved(self.BREAKEVEN + [o(3, SELL, "Stop Loss", 2, 4100, "09:20:00")])
        # where it started is nowhere to be seen: blank, and flagged as moved some time before it filled
        self.check(track, [], [(4100, 2)], (True, at("09:00:00"), at("09:20:00")), [(4110, 2, 0)],
                   [(4100, 2, at("09:20:00"), 0, None)], None, (0, None))
        self.assertEqual((trade.stop_price, trade.risk_amount, trade.needs_review), (None, None, True))

    def test_5_stop_dragged_to_breakeven_seen_before(self):
        self.arrive([self.BREAKEVEN[0], o(2, SELL, "Take Profit", 2, 4110, "09:00:00", WORKING),
                     o(3, SELL, "Stop Loss", 2, 4090, "09:00:00", WORKING)], "09:05:00")
        ((trade, track),) = self.saved(self.BREAKEVEN + [o(3, SELL, "Stop Loss", 2, 4100, "09:20:00")])
        self.check(track, [(4090, 2)], [(4100, 2)], (True, at("09:05:00"), at("09:20:00")), [(4110, 2, 0)],
                   [(4100, 2, at("09:20:00"), 0, 0)], 200, (0, 0))
        self.assertEqual((trade.stop_price, trade.risk_amount, track.state), (4090, 200, tracking.PROVED))

    def test_5_stop_replaced_at_breakeven(self):
        ((trade, track),) = self.saved(self.BREAKEVEN + [
            o(3, SELL, "Stop Loss", 2, 4090, "09:12:00", CANCELLED), o(4, SELL, "Stop", 2, 4100, "09:20:00")])
        self.check(track, [(4090, 2)], [(4100, 2)], (True, at("09:12:00"), at("09:20:00")), [(4110, 2, 0)],
                   [(4100, 2, at("09:20:00"), 0, 0)], 200, (0, 0))
        self.assertEqual((trade.stop_price, trade.risk_amount), (4090, 200))

    def scaled(self, second_stop: float) -> list[tuple]:
        return [o(1, BUY, "Market", 1, 4100, "09:00:00"), o(2, SELL, "Stop Loss", 1, 4090, "09:30:01", CANCELLED),
                o(3, BUY, "Limit", 1, 4098, "09:05:00"), o(4, SELL, "Stop Loss", 1, second_stop, "09:20:00", CANCELLED),
                o(5, SELL, "Limit", 1, 4106, "09:20:00"), o(6, SELL, "Limit", 1, 4110, "09:30:00")]

    def test_6_scale_in_with_partial_exits(self):
        ((trade, track),) = self.saved(self.scaled(4090))
        # average 4099: 9 x 2 x $10 = 180; 7 x $10 = 70 and 11 x $10 = 110
        self.check(track, [(4090, 1)], [(4090, 1)], UNTOLD, [(4106, 1, 1), (4110, 1, 1)],
                   [(4106, 1, at("09:20:00"), 70, round(70 / 180, 6)),
                    (4110, 1, at("09:30:00"), 110, round(110 / 180, 6))],
                   180, (180, 1))
        self.assertEqual((trade.contracts, trade.stop_price, trade.risk_amount), (2, 4090, 180))

    def test_6_the_second_entrys_own_stop_is_not_the_initial_one(self):
        ((trade, track),) = self.saved(self.scaled(4085))
        self.assertEqual((trade.stop_price, trade.risk_amount), (4090, None))     # it covered 1 of the 2 contracts
        self.assertEqual(([leg.price for leg in track.initial], track.moved, track.risk), ([4090], None, None))
        self.assertEqual(([x.r for x in track.exits], track.pnl, track.r), ([None, None], 180, None))

    def test_7_a_flip_gives_each_trade_its_own_orders(self):
        long, short = self.saved([
            o(1, BUY, "Market", 2, 4100, "13:00:00"),
            o(2, SELL, "Take Profit", 2, 4120, "13:10:00", CANCELLED),
            o(3, SELL, "Stop Loss", 2, 4090, "13:10:00", CANCELLED),
            o(4, SELL, "Market", 3, 4105, "13:10:00"),
            o(5, BUY, "Take Profit", 1, 4095, "13:20:00"), o(6, BUY, "Stop Loss", 1, 4115, "13:20:01", CANCELLED)])
        self.check(long[1], [(4090, 2)], [(4090, 2)], UNTOLD, [(4120, 2, 0)],
                   [(4105, 2, at("13:10:00"), 100, 0.5)], 200, (100, 0.5))
        self.check(short[1], [(4115, 1)], [(4115, 1)], UNTOLD, [(4095, 1, 1)],
                   [(4095, 1, at("13:20:00"), 100, 1)], 100, (100, 1))
        self.assertEqual([(t.stop_price, t.target_price) for t, _track in (long, short)], [(4090, 4120), (4115, 4095)])

    def test_the_shape_of_25_november(self):
        ((trade, track),) = self.saved(NOVEMBER_25)
        self.check(track, [(4110, 2)], [(4106, 1), (4106, 1)], (True, at("10:03:00"), at("10:10:00")),
                   [(4095, 1, 0), (4090, 2, 0), (4088, 1, 0)],
                   [(4106, 1, at("10:10:00"), -60, -0.3), (4106, 1, at("10:10:00"), -60, -0.3)], 200, (-120, -0.6))
        self.assertEqual((trade.stop_price, trade.target_price, trade.risk_amount), (4110, 4088, 200))   # the furthest

    def test_two_take_profits_closed_by_hand(self):
        """A partials day: short 2 by market, two buy limits of 1 as take profits,
        closed by hand before either was reached. The furthest is the Take profit; the Partials section names both."""
        orders = [o(1, SELL, "Market", 2, 2471.6, "21:47:16"), o(2, BUY, "Limit", 1, 2468.1, "21:47:35", CANCELLED),
                  o(3, BUY, "Limit", 1, 2466.2, "21:47:35", CANCELLED), o(4, BUY, "Market", 2, 2472.3, "21:47:35")]
        ((_trip, planned),) = self.arrive(orders, "21:47:41")
        self.assertEqual(planned.prices["target_price"][0], 2466.2)
        self.assertIn("This position had 2 take profit orders. The furthest from the entry, 2466.2, is used as the "
                      "Take profit; the other was at 2468.1 (in Partials).", planned.notes)
        ((trade, track),) = self.saved(orders, "21:47:41")
        self.assertEqual((trade.target_price, trade.stop_price, trade.risk_amount), (2466.2, None, None))
        self.assertEqual(trade_exits.story(track, trade.contracts), "Closed by hand: all 2 contracts at 2472.3. "
                                                                    "Not hit: take profit 1 (2468.1), take profit 2 "
                                                                    "(2466.2).")

    def test_a_take_profit_replaced_by_two(self):
        """A paper trading day: short 2, a take profit of 2 replaced by two of 1 while the trade was on,
        closed by hand before either was reached. The replaced one is never the Take profit nor part of the plan."""
        orders = [o(1, SELL, "Market", 2, 61.40, "09:41:12"), o(2, BUY, "Limit", 2, 59.85, "09:41:25", CANCELLED),
                  o(3, BUY, "Limit", 1, 60.95, "09:41:35", CANCELLED), o(4, BUY, "Limit", 1, 60.35, "09:41:35", CANCELLED),
                  o(5, BUY, "Market", 2, 61.40, "09:41:35")]
        ((trade, track),) = self.saved(orders, "09:41:45")
        self.assertEqual(trade.target_price, 60.35)
        self.assertEqual(trade_exits.plan(track), [
            trade_exits.PlannedTarget("Take profit 1", 60.95, 1, "Not hit"),
            trade_exits.PlannedTarget("Take profit 2", 60.35, 1, "Not hit")])

    def test_one_take_profit_is_no_plan(self):
        ((_trade, track),) = self.saved([o(1, BUY, "Market", 2, 4100, "09:00:00"),
                                         o(2, SELL, "Limit", 2, 4110, "09:30:00")])
        self.assertEqual(trade_exits.plan(track), [])

    def test_a_plan_says_which_take_profit_was_hit(self):
        ((_trade, track),) = self.saved([o(1, BUY, "Market", 2, 4100, "09:00:00"),
                                         o(2, SELL, "Limit", 1, 4105, "09:10:00"),
                                         o(3, SELL, "Limit", 1, 4110, "09:20:00", CANCELLED),
                                         o(4, SELL, "Market", 1, 4102, "09:20:00")])
        self.assertEqual([(t.name, t.price, t.state) for t in trade_exits.plan(track)],
                         [("Take profit 1", 4105, "Hit"), ("Take profit 2", 4110, "Not hit")])

    def test_the_review_says_the_stop_was_moved_and_when(self):
        ((_trip, planned),) = self.arrive(NOVEMBER_25)
        self.assertIn("Your stop loss order ended at 4106 — it was moved after the entry (between 10:03:00 am "
                      "and 10:10:00 am), so the original 4110 is used.", planned.notes)


class WhatIsNeverGuessed(Case):
    def test_stops_nothing_ties_to_the_entry_stay_blank(self):
        # placed by hand some time later (their numbers don't follow the entry's), at two prices
        ((trade, track),) = self.saved([
            o(1, BUY, "Market", 2, 4100, "09:00:00"), o(30, SELL, "Stop", 1, 4092, "09:35:00"),
            o(31, SELL, "Stop", 1, 4088, "09:37:00")])
        self.assertEqual((trade.stop_price, track.initial, track.moved, track.risk), (None, (), None, None))
        self.assertEqual([leg.price for leg in track.final], [4092, 4088])

    def test_the_only_stop_came_with_the_second_entry(self):
        ((trade, track),) = self.saved([
            o(1, BUY, "Market", 1, 4100, "09:00:00"), o(10, BUY, "Market", 1, 4102, "09:05:00"),
            o(11, SELL, "Stop Loss", 1, 4095, "09:30:00", CANCELLED), o(12, SELL, "Market", 2, 4110, "09:30:00")])
        self.assertEqual((trade.stop_price, track.initial), (None, ()))

    def test_a_plain_stop_whose_number_follows_the_entrys_came_with_it(self):
        ((trade, _track),) = self.saved([
            o(1, BUY, "Market", 1, 4100, "09:00:00"), o(2, SELL, "Stop", 1, 4090, "09:10:00", CANCELLED),
            o(9, SELL, "Stop", 1, 4097, "09:30:00")])
        self.assertEqual(trade.stop_price, 4090)


E2 = o(1, BUY, "Market", 2, 4100, "09:00:00")   # long 2 from 4100; every case below starts with it


class WhichStopCameFirst(Case):
    def stop(self, orders: list[tuple], *earlier: tuple[list[tuple], str]) -> tuple:
        """(stop loss, risk, was it moved?) of one trade, after `earlier` screenshots of it."""
        for rows, when in earlier:
            self.arrive(rows, when)
        ((trade, track),) = self.saved(orders)
        self.assertEqual((track.stop, track.risk), (trade.stop_price, trade.risk_amount))
        return trade.stop_price, trade.risk_amount, track.moved

    def test_a_stop_that_replaced_another_is_never_averaged_with_it(self):
        first = o(3, SELL, "Stop Loss", 1, 4090, "09:20:00", CANCELLED)   # 1 was left of it when the target had filled
        for name, target, number in (("a much later number", 2, 500), ("the next number", 2, 4)):
            with self.subTest(name):
                self.setUp()
                self.assertEqual(self.stop([E2, o(target, SELL, "Take Profit", 1, 4106, "09:15:00"), first,
                                            o(number, SELL, "Stop Loss", 1, 4098, "09:40:00")]), (4090, 200, True))

    def test_two_plain_stops_that_followed_one_another_stay_blank(self):
        orders = [E2, o(2, SELL, "Stop", 1, 4090, "09:10:00", CANCELLED), o(3, SELL, "Stop", 1, 4096, "09:30:00"),
                  o(4, SELL, "Market", 1, 4095, "09:31:00")]
        self.assertEqual(self.stop(orders), (None, None, None))
        (c,) = tradovate_with_prices(orders)
        self.assertEqual((ti.tracked(c).stop, c.protection.stop), (None, None))

    def test_a_plain_stop_added_beside_the_bracket_is_not_part_of_it(self):
        self.assertEqual(self.stop([E2, o(2, SELL, "Stop Loss", 1, 4090, "09:31:00"),
                                    o(3, SELL, "Stop", 1, 4096, "09:30:00")]), (4090, 200, True))

    def test_a_bracket_with_only_a_stop_split_in_two(self):
        orders = [E2, o(2, SELL, "Stop Loss", 2, 4090, "09:20:00", CANCELLED), o(3, SELL, "Stop", 1, 4092, "09:35:00"),
                  o(4, SELL, "Stop", 1, 4090, "09:37:00")]
        self.assertEqual(self.stop(orders), (4090, 200, True))
        (c,) = tradovate_with_prices(orders)
        self.assertEqual((c.protection.stop, c.protection.risk), (4090, 200))

    def test_a_bracket_with_only_a_stop_replaced_at_breakeven(self):
        orders = [E2, o(2, SELL, "Stop Loss", 2, 4090, "09:12:00", CANCELLED), o(3, SELL, "Stop", 2, 4100, "09:20:00")]
        self.assertEqual(self.stop(orders), (4090, 200, True))

    def test_the_stop_an_earlier_screenshot_proved_wins(self):
        working = [E2, o(3, SELL, "Stop Loss", 2, 4090, "09:00:00", WORKING)]
        self.assertEqual(self.stop([E2, o(3, SELL, "Stop Loss", 2, 4095, "09:20:00", CANCELLED),
                                    o(500, SELL, "Stop Loss", 2, 4098, "09:40:00")], (working, "09:05:00")),
                         (4090, 200, True))

    def test_a_replacement_the_first_screenshot_saw_is_not_the_initial_stop(self):
        first = o(5, SELL, "Stop", 2, 4090, "09:10:00", CANCELLED)
        self.assertEqual(self.stop([E2, first, o(6, SELL, "Stop", 2, 4098, "09:30:00")],
                                   ([E2, first, o(6, SELL, "Stop", 2, 4098, "09:10:00", WORKING)], "09:15:00")),
                         (None, None, None))

    def test_a_stop_the_first_screenshot_did_not_list_came_later(self):
        for number in (3, 90):   # the number after the entry's says nothing then
            with self.subTest(number=number):
                self.setUp()
                self.assertEqual(self.stop([E2, o(number, SELL, "Stop", 2, 4095, "09:40:00")], ([E2], "09:10:00"),
                                           ([E2, o(number, SELL, "Stop", 2, 4095, "09:20:00", WORKING)], "09:25:00")),
                                 (None, None, None))

    def test_a_view_that_lists_only_filled_orders_does_not_show_there_was_no_stop(self):
        parsed = fs.parse_payload(payload([E2], "09:10:00") | {"ordersFilter": "Filled"})
        self.assertEqual(fs.sightings_of(parsed), [])

    def test_a_plain_stop_for_part_of_the_position_leaves_the_risk_blank(self):
        orders = [E2, o(2, SELL, "Stop", 1, 4090, "09:30:00", CANCELLED), o(3, SELL, "Market", 2, 4105, "09:30:00")]
        self.assertEqual(self.stop(orders), (4090, None, None))
        (c,) = tradovate_with_prices(orders)
        self.assertEqual((c.protection.stop, c.protection.risk), (4090, None))

    def test_a_bracket_that_grew_with_the_position_covers_it_all(self):
        # average 4100.67: 10.67 x 3 x $10 = 320
        self.assertEqual(self.stop([E2, o(3, SELL, "Stop Loss", 3, 4090, "09:30:00"),
                                    o(9, BUY, "Market", 1, 4102, "09:10:00")]), (4090, 320, None))

    def test_an_order_with_a_bracket_of_its_own_is_for_another_trade(self):
        bracket = [o(2, SELL, "Take Profit", 2, 4110, "09:30:00"),
                   o(3, SELL, "Stop Loss", 2, 4090, "09:30:01", CANCELLED)]
        for kind, price in (("Limit", 4105), ("Stop", 4095)):   # an entry the other way that never filled
            with self.subTest(kind):
                self.setUp()
                ((trade, track),) = self.saved([E2, *bracket, o(40, SELL, kind, 2, price, "09:10:00", CANCELLED),
                                                o(41, BUY, "Take Profit", 2, 4080, "09:10:00", CANCELLED),
                                                o(42, BUY, "Stop Loss", 2, 4115, "09:10:00", CANCELLED)])
                self.assertEqual((trade.stop_price, trade.target_price, track.moved), (4090, 4110, None))
                self.assertEqual([t.price for t in track.targets], [4110])


class WhenItMoved(Case):
    def test_all_stops_replaced_by_one_after_a_scale_in(self):
        self.arrive([E2, o(2, SELL, "Stop Loss", 2, 4090, "09:00:00", WORKING)], "09:01:00")
        ((_trade, track),) = self.saved([E2, o(2, SELL, "Stop Loss", 2, 4090, "09:09:00", CANCELLED),
                                         o(3, BUY, "Market", 1, 4104, "09:02:00"),
                                         o(4, SELL, "Stop", 3, 4098, "09:40:00")])
        self.assertEqual((track.moved, track.moved_from, track.moved_at), (True, at("09:09:00"), at("09:40:00")))

    def test_stops_placed_by_hand_after_an_add_are_not_its_own(self):
        """The add takes the next number, and so do the stops placed later."""
        bought = [o(1, BUY, "Market", 1, 4100, "09:00:00"), o(4, BUY, "Market", 1, 4102, "09:02:00")]
        self.arrive([bought[0], o(3, SELL, "Stop Loss", 1, 4095, "09:00:00", WORKING)], "09:01:00")
        ((_trade, track),) = self.saved([*bought, o(3, SELL, "Stop Loss", 1, 4095, "09:04:00", CANCELLED),
                                         o(5, SELL, "Stop", 1, 4098, "09:40:00"),
                                         o(6, SELL, "Stop", 1, 4098, "09:40:00")])
        self.assertEqual((track.stop, [leg.price for leg in track.final]), (4095, [4098, 4098]))
        self.assertEqual((track.moved, track.moved_from, track.moved_at), (True, at("09:04:00"), at("09:40:00")))

    def test_the_first_stop_stayed_and_one_for_what_was_added_came_later(self):
        bought = [E2, o(4, BUY, "Market", 1, 4102, "09:02:00")]
        self.arrive([E2, o(3, SELL, "Stop Loss", 2, 4095, "09:00:00", WORKING)], "09:01:00")
        added = o(5, SELL, "Stop", 1, 4098, "09:02:03", WORKING)
        rows = [*bought, o(3, SELL, "Stop Loss", 2, 4095, "09:41:00"), o(5, SELL, "Stop", 1, 4098, "09:40:00")]
        ((trade, track),) = self.saved(rows)
        self.assertIsNone(track.moved)          # it can have been for what was added, or not
        self.db.delete_trade(trade.id)
        self.arrive([*bought, o(3, SELL, "Stop Loss", 2, 4095, "09:00:00", WORKING), added], "09:03:00")
        ((_trade, track),) = self.saved(rows)
        self.assertFalse(track.moved)           # seen as it was placed with it

    def test_one_that_was_not_moved(self):
        self.arrive([E2, o(3, SELL, "Stop Loss", 2, 4090, "09:00:00", WORKING)], "09:05:00")
        ((_trade, track),) = self.saved([E2, o(3, SELL, "Stop Loss", 2, 4090, "09:20:00")])
        self.assertEqual((track.moved, [leg.price for leg in track.final]), (False, [4090]))

    def test_the_second_it_was_dragged_is_known_when_a_screenshot_saw_it_there(self):
        self.arrive([E2, o(3, SELL, "Stop Loss", 2, 4090, "09:00:00", WORKING)], "09:05:00")
        self.arrive([E2, o(3, SELL, "Stop Loss", 2, 4096, "09:07:00", WORKING)], "09:10:00")
        ((_trade, track),) = self.saved([E2, o(3, SELL, "Stop Loss", 2, 4096, "09:20:00")])
        self.assertEqual((track.moved, track.moved_from, track.moved_at), (True, None, at("09:07:00")))

    def test_where_a_stop_that_is_no_longer_listed_ended_is_not_known(self):
        self.arrive([E2, o(3, SELL, "Stop Loss", 2, 4090, "09:00:00", WORKING)], "09:05:00")
        ((trade, track),) = self.saved([E2, o(8, SELL, "Market", 2, 4110, "09:30:00")])
        self.assertEqual((trade.stop_price, trade.risk_amount, track.final, track.moved), (4090, 200, (), None))

    def test_not_even_when_the_trade_was_read_while_it_was_open(self):
        trade_id = self.db.save_trade(Trade(trade_date=DAY, trade_time="09:00", symbol="Micro Gold (COMEX)",
                                            entry_price=4100.0, amount=0))
        for orders, when in (([E2, o(30, SELL, "Stop", 2, 4090, "09:00:02", WORKING)], "09:05:00"),
                             ([E2, o(39, SELL, "Market", 2, 4110, "09:40:00")], "10:00:00")):
            ((trip, planned),) = self.arrive(orders, when)
            fs.apply(self.db, trade_id, trip, {"stop_price"}, planned=planned)
        track = self.db.track(trade_id)
        self.assertEqual((track.stop, track.final, track.moved, len(track.exits)), (4090, (), None, 1))


class Sightings(Case):
    def rows(self) -> list:
        return self.db.conn.execute("SELECT * FROM order_sightings ORDER BY id").fetchall()

    OPEN = [o(1, BUY, "Market", 2, 4100, "09:00:00"), o(3, SELL, "Stop Loss", 2, 4090, "09:00:00", WORKING)]

    def test_only_a_row_that_changed_is_written_again(self):
        def arrive(price, when, taken):
            parsed = fs.parse_payload(payload([self.OPEN[0], o(3, SELL, "Stop Loss", 2, price, when, WORKING)], taken))
            return self.db.add_sightings(fs.sightings_of(parsed))

        # the first time there is a row for the open position as well
        self.assertEqual([arrive(4090, "09:00:00", "09:05:00"), arrive(4090, "09:00:00", "09:06:00"),
                          arrive(4095, "09:07:00", "09:08:00"), arrive(4090, "09:09:00", "09:10:00")], [2, 0, 1, 1])
        seen = self.db.sightings(f"MGCZ2026|{FIRST + 1}")
        self.assertEqual([(s.price, s.seen_at, s.at, s.order_id) for s in seen], [
            (4100, at("09:05:00"), at("09:00:00"), str(FIRST + 1)),
            (4090, at("09:05:00"), at("09:00:00"), str(FIRST + 3)),
            (4095, at("09:08:00"), at("09:07:00"), str(FIRST + 3)),
            (4090, at("09:10:00"), at("09:09:00"), str(FIRST + 3))])

    def test_a_stop_the_table_no_longer_lists_is_still_known(self):
        self.arrive(self.OPEN, "09:05:00")
        ((trade, track),) = self.saved([self.OPEN[0], o(8, SELL, "Market", 2, 4110, "09:30:00")])
        self.assertEqual((trade.stop_price, trade.risk_amount, track.state), (4090, 200, tracking.PROVED))

    def test_orders_of_another_account_do_not_come_back(self):
        # the same trade copied on a second account, read first: the panel doesn't say whose orders it lists
        self.arrive([o(51, BUY, "Market", 2, 4100, "09:00:00"), o(53, SELL, "Stop Loss", 2, 4080, "09:00:00", WORKING)],
                    "09:05:00")
        ((trade, _track),) = self.saved([self.OPEN[0], o(60, SELL, "Market", 2, 4110, "09:30:00")])
        self.assertIsNone(trade.stop_price)

    def test_the_bracket_of_an_entry_that_rested_for_hours_is_still_its_own(self):
        ((_trip, planned),) = self.arrive([o(1, BUY, "Limit", 2, 4100, "09:00:00"),
                                           o(3, SELL, "Stop Loss", 2, 4090, "06:00:00", WORKING)], "09:05:00")
        self.assertEqual(planned.prices["stop_price"][0], 4090)

    def test_they_are_written_when_a_screenshot_arrives_even_if_it_is_turned_away(self):
        import main

        class Window:   # as much of the main window as an arriving screenshot needs, with a review already open
            db = self.db
            reviewed = 0

            def _review_fills(self, _payload):
                self.reviewed += 1

        window = Window()
        main.MainWindow.review_fills(window, payload(self.OPEN, "09:05:00"))
        self.assertEqual((len(self.rows()), window.reviewed), (2, 1))

    def test_a_bracket_also_seen_before_its_entry_filled(self):
        resting = [o(2, SELL, "Take Profit", 2, 4110, "08:30:00", WORKING),
                   o(3, SELL, "Stop Loss", 2, 4090, "08:30:00", WORKING)]
        self.arrive([o(-1, BUY, "Market", 1, 4100, "07:00:00"), o(0, SELL, "Market", 1, 4101, "07:10:00"),
                     o(1, BUY, "Limit", 2, 4100, "08:30:00", WORKING), *resting], "08:40:00")
        entry = o(1, BUY, "Limit", 2, 4100, "09:00:00")
        self.arrive([entry, *resting], "09:05:00")
        ((trade, track),) = self.saved([entry, o(2, SELL, "Take Profit", 2, 4110, "09:20:01", CANCELLED),
                                        o(3, SELL, "Stop Loss", 2, 4098, "09:20:00")])
        self.assertEqual((trade.stop_price, trade.risk_amount, track.state, track.moved),
                         (4090, 200, tracking.PROVED, True))

    def test_plain_orders_come_back_too_once_the_table_no_longer_lists_them(self):
        self.arrive([E2, o(9, SELL, "Limit", 2, 4110, "09:01:00", WORKING),
                     o(10, SELL, "Stop", 2, 4090, "09:01:00", WORKING)], "09:05:00")
        ((trade, _track),) = self.saved([E2, o(15, SELL, "Market", 2, 4105, "09:40:00")])
        self.assertEqual((trade.stop_price, trade.target_price), (4090, 4110))

    def test_a_table_without_order_numbers(self):
        def arrive(orders, taken):
            sent = payload(orders, taken)
            for row in sent["fills"] + sent["orders"]:
                row["orderId"] = ""
            parsed = fs.parse_payload(sent)
            self.db.add_sightings(fs.sightings_of(parsed))
            trips = fs.round_trips(parsed.fills, parsed.orders)
            return fs.planned_prices(trips[0], trips, parsed.orders, self.db.sightings(fs.sighted_as(trips[0])))

        arrive([E2, o(3, SELL, "Stop", 2, 4090, "09:00:00", WORKING)], "09:05:00")
        planned = arrive([E2, o(3, SELL, "Stop", 2, 4090, "09:20:00", CANCELLED),
                          o(4, SELL, "Stop", 2, 4097, "09:40:00", CANCELLED), o(5, SELL, "Market", 2, 4110, "09:40:00")],
                         "10:00:00")
        self.assertEqual(planned.prices["stop_price"][0], 4090)

    def test_an_order_number_used_again_another_day_is_another_order(self):
        seen = tracking.Sighting("", "MGCZ2026", str(FIRST + 3), at("09:05:00") - timedelta(days=1), SELL, "Stop Loss",
                                 "stop", WORKING, 4000, 2, 0, at("09:00:00") - timedelta(days=1))
        self.db.add_sightings([seen])
        ((trade, _track),) = self.saved(BRACKET_ROWS("09:10:01") + [o(5, SELL, "Limit", 2, 4115, "09:10:00")])
        self.assertEqual(trade.stop_price, 4090)


class Kept(Case):
    def counts(self) -> list[int]:
        return [self.db.conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                for t in ("trade_orders", "trade_exit_fills", "trade_evidence")]

    def test_deleting_the_trade_takes_it_along_and_it_can_be_made_again(self):
        ((trade, track),) = self.saved(NOVEMBER_25)
        self.assertEqual(self.counts(), [6, 2, 10])   # (with what closed each exit, how it ended and what was offered)
        self.db.delete_trade(trade.id)
        self.assertEqual(self.counts(), [0, 0, 0])
        ((_trade, again),) = self.saved(NOVEMBER_25)
        self.assertEqual(again, track)

    def test_a_screenshot_that_shows_less_takes_nothing_away(self):
        ((trade, track),) = self.saved(NOVEMBER_25)
        with self.db.conn:
            self.db.conn.execute("DELETE FROM order_sightings")
        ((trip, planned),) = self.arrive([x for x in NOVEMBER_25 if x[-1] == FILLED])
        fs.apply(self.db, trade.id, trip, set(), planned=planned)
        self.assertEqual(self.db.track(trade.id), track)

    def test_exits_are_named_by_the_keys_their_fills_are_stored_under(self):
        ((trade, track),) = self.saved(NOVEMBER_25)
        stored = {r["fill_key"] for r in self.db.trade_fills(trade.id) if r["side"] == BUY}
        self.assertEqual({x.key for x in track.exits}, stored)
        renamed = replace(track, exits=tuple(replace(x, key=f"csv:{n}", side=BUY) for n, x in enumerate(track.exits)))
        self.db.save_track(trade.id, renamed)
        self.assertEqual({x.key for x in self.db.track(trade.id).exits}, stored)

    def test_the_risk_is_not_kept_when_the_position_grew(self):
        trade_id = self.db.save_trade(Trade(trade_date=DAY, trade_time="09:00", symbol="Micro Gold (COMEX)",
                                            entry_price=4100.0, amount=0))
        first = o(1, BUY, "Market", 1, 4100, "09:00:00")
        ((trip, planned),) = self.arrive([first, o(3, SELL, "Stop Loss", 1, 4090, "09:00:00", WORKING)], "09:05:00")
        fs.apply(self.db, trade_id, trip, {"stop_price", "risk_amount"}, planned=planned)
        self.assertEqual(self.db.track(trade_id).risk, 100)
        with self.db.conn:
            self.db.conn.execute("DELETE FROM order_sightings")
        ((trip, planned),) = self.arrive([first, o(7, BUY, "Market", 1, 4104, "09:10:00"),
                                          o(9, SELL, "Market", 2, 4110, "09:40:00")])
        fs.apply(self.db, trade_id, trip, set(), planned=planned)
        track = self.db.track(trade_id)
        self.assertEqual((track.stop, track.risk, [x.r for x in track.exits]), (4090, None, [None]))


class BracketColumns(Case):
    """The Take Profit / Stop Loss columns of a bracket's entry row show where its orders are NOW: the real table moved
    them with a dragged stop. They are never proof of where the trade started."""
    ENTRY, TP = o(1, BUY, "Market", 2, 4100, "09:00:00"), o(2, SELL, "Take Profit", 2, 4110, "09:00:00", WORKING)
    SL = o(3, SELL, "Stop Loss", 2, 4090, "09:00:00", WORKING)
    DRAGGED = [ENTRY, o(2, SELL, "Take Profit", 2, 4106, "09:20:00", WORKING),
               o(3, SELL, "Stop Loss", 2, 4098, "09:20:00", WORKING)]

    def test_an_earlier_screenshot_wins_over_the_columns_of_dragged_orders(self):
        self.arrive([self.ENTRY, self.TP, self.SL], "09:05:00", {1: (4090, 4110)})
        ((trip, planned),) = self.arrive(self.DRAGGED, "09:30:00", {1: (4098, 4106)})
        self.assertEqual((planned.prices["stop_price"][0], planned.prices["target_price"][0]), (4090, 4110))
        trade_id, _notes = fs.create(self.db, trip, fields=BRACKET, planned=planned)
        trade, track = self.db.trade(trade_id), self.db.track(trade_id)
        self.assertEqual((trade.stop_price, trade.target_price, trade.risk_amount), (4090, 4110, 200))  # 10 x 2 x $10
        self.assertEqual((track.stop, track.state), (4090, tracking.PROVED))
        self.assertNotIn("column", track.method)

    def test_without_one_the_column_is_never_proof(self):
        ((_trip, planned),) = self.arrive(self.DRAGGED, "09:30:00", {1: (4098, 4106)})
        self.assertEqual(planned.prices["stop_price"][0], 4098)
        self.assertNotIn("column", planned.prices["stop_price"][1])
        self.assertEqual(planned.proved, set())
        self.assertNotEqual(planned.track.state, tracking.PROVED)

    def test_with_no_order_listed_the_column_is_only_its_price_now(self):
        ((_trip, planned),) = self.arrive([self.ENTRY], "09:30:00", {1: (4098, 4106)})
        for name, price in (("stop_price", 4098), ("target_price", 4106)):
            with self.subTest(name):
                self.assertEqual(planned.prices[name][0], price)
                self.assertIn("column of your entry order", planned.prices[name][1])
                self.assertIn("isn't where it started", planned.prices[name][1])
        self.assertEqual(planned.proved, set())
        self.assertEqual((planned.track.stop, planned.track.state), (4098, tracking.LAST))

    def test_a_further_take_profit_column_beats_a_nearer_partial_that_is_listed(self):
        """The bracket's own take profit isn't listed, a manual partial nearer the entry is: the furthest target is
        the Take profit, so the column's 4120 is used (only as its price now), not the partial's 4105."""
        ((_trip, planned),) = self.arrive([self.ENTRY, o(4, SELL, "Limit", 1, 4105, "09:10:00", WORKING)], "09:30:00",
                                          {1: (4090, 4120)})
        price, how = planned.prices["target_price"]
        self.assertEqual(price, 4120)
        self.assertIn("column of your entry order", how)
        self.assertNotIn("target_price", planned.proved)

    def test_a_listed_take_profit_further_than_the_column_is_used(self):
        ((_trip, planned),) = self.arrive([self.ENTRY, o(4, SELL, "Limit", 1, 4125, "09:10:00", WORKING)], "09:30:00",
                                          {1: (4090, 4120)})
        price, how = planned.prices["target_price"]
        self.assertEqual(price, 4125)
        self.assertNotIn("column", how)

    def test_a_column_stop_covers_only_the_first_entry(self):
        """Each entry's own bracket: 1 at 4100 with a stop at 4090, 1 at 4105 with one at 4100. The first entry's column
        says nothing of the second contract, so the risk is left blank, as for a stop order that covered 1 of 2."""
        ((trip, planned),) = self.arrive([o(1, BUY, "Limit", 1, 4100, "09:00:00"),
                                          o(4, BUY, "Limit", 1, 4105, "09:05:00"),
                                          o(6, SELL, "Market", 2, 4110, "09:30:00")], "09:40:00",
                                         {1: (4090, None), 4: (4100, None)})
        self.assertEqual(planned.prices["stop_price"][0], 4090)
        self.assertEqual(fs.risk_change(trip, Trade(), planned),
                         (None, "the stop order covered 1 of 2 contracts, so type the risk in"))


class StopQuantityNotKnown(Case):
    def test_a_stop_for_the_first_contract_that_is_no_longer_listed_leaves_the_risk_blank(self):
        """Long 1 at 4100 with a bracket stop for 1, seen by a screenshot; 1 more bought at 4105 with no stop of its own.
        The closing screenshot no longer lists the bracket, so whether the stop grew with the position can't be told."""
        first = o(1, BUY, "Limit", 1, 4100, "09:00:00")
        self.arrive([first, o(2, SELL, "Take Profit", 1, 4120, "09:00:00", WORKING),
                     o(3, SELL, "Stop Loss", 1, 4090, "09:00:00", WORKING)], "09:01:00")
        ((trip, planned),) = self.arrive([first, o(4, BUY, "Market", 1, 4105, "09:05:00"),
                                          o(5, SELL, "Market", 2, 4110, "09:20:00")], "09:30:00")
        self.assertEqual((planned.prices["stop_price"][0], planned.stop_qty), (4090, None))
        self.assertEqual(fs.risk_change(trip, Trade(), planned),
                         (None, "the stop order’s quantity couldn’t be read, so type the risk in"))


class FromAFile(Case):
    def test_the_orders_report_gives_the_same_as_the_sync(self):
        for name, orders in (("25 November", NOVEMBER_25),
                             ("targets hit", BRACKET_ROWS("09:10:00") + [o(4, SELL, "Limit", 1, 4105, "09:05:00"),
                                                                         o(5, SELL, "Limit", 1, 4115, "09:10:00")])):
            with self.subTest(name):
                ((_trade, synced),) = self.saved(orders)
                (c,) = tradovate_with_prices(orders)
                journal = Database(TMP / f"journal-{next(_numbers)}.db")
                self.addCleanup(journal.close)
                saved = ti.save(journal, [c], backup=False)
                self.assertEqual((saved.trade_ids, saved.failed), ([1], []))
                track = ti.tracked(c)
                kept = journal.track(1)      # all of it, with what closed each exit and which targets were cancelled
                self.assertEqual((kept, [x.how for x in kept.exits], [t.dropped for t in kept.targets]),
                                 (track, [x.how for x in track.exits], [t.dropped for t in track.targets]))
                self.assertTrue(all(x.how for x in kept.exits))
                self.assertEqual((track.stop, track.risk, track.pnl, track.r),
                                 (synced.stop, synced.risk, synced.pnl, synced.r))
                self.assertEqual(sorted((t.price, t.qty, t.filled) for t in track.targets),
                                 sorted((t.price, t.qty, t.filled) for t in synced.targets))


    def test_the_risk_is_worked_out_from_the_exact_entry(self):
        orders = [o(1, BUY, "Market", 2, 4100, "09:00:00"), o(2, BUY, "Market", 1, 4101, "09:01:00"),
                  o(3, SELL, "Stop", 3, 4095, "09:30:00")]
        (c,) = tradovate_with_prices(orders)
        ((trade, _track),) = self.saved(orders)
        self.assertEqual((c.entry_price, c.protection.risk, trade.risk_amount), (4100.33, 160.0, 160.0))

    def test_a_target_each_row_says_again_is_one_target(self):
        text = ("Instrument,Direction,Size,Opened,Closed,Entry Price,Exit Price,SL,TP\n"
                "MGCZ6,Long,2,2026-12-03 10:00:00,2026-12-03 10:05:00,4100,4105,4095,4110\n"
                "MGCZ6,Long,1,2026-12-03 10:00:00,2026-12-03 10:09:00,4100,4100,4095,4110\n")
        table = ti.read_table(text)
        (c,) = ti.preview(table, ti.detect_format(table) or "generic", self.db).candidates
        self.assertEqual([t.price for t in ti.tracked(c).targets], [4110.0])


def tradovate_with_prices(orders: list[tuple]) -> list[ti.Candidate]:
    """The same orders as Tradovate's Orders report lists them, with each one's own price."""
    from test_positions import ACCOUNT, clock, header
    types = {"Stop Loss": "Stop", "Take Profit": "Limit"}
    columns = header("tradovate_orders.csv")
    lines = [",".join(columns)]
    for number, side, kind, qty, price, when, status in orders:
        kind = types.get(kind, kind)
        row = {"Order ID": number, "Account": ACCOUNT, "B/S": side.title(), "Quantity": qty, "Contract": "MGCZ6",
               "Type": kind, "Status": "Canceled" if status == CANCELLED else status, "Timestamp": clock(when)}
        if kind != "Market":
            row |= {"decimalStop" if kind == "Stop" else "decimalLimit": price,
                    "Stop Price" if kind == "Stop" else "Limit Price": price}
        if status == FILLED:
            row |= {"avgPrice": price, "filledQty": qty, "Fill Time": clock(when)}
        lines.append(",".join(str(row.get(name, "")) for name in columns))
    parsed = ti.parse(ti.read_table("\n".join(lines) + "\n"), "tradovate_orders", pc_offset=660)
    cands = ti.build(parsed)
    ti.protect(parsed, cands)
    return cands


if __name__ == "__main__":
    unittest.main()
