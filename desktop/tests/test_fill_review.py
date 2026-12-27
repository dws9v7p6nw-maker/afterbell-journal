"""The screenshot import, the logic (fill_review.py): reading the rows of an Orders table, grouping fills into positions, matching
them to journal trades, which position may become a new trade, and what is written.

Run (from anywhere):
    python -I -B -X utf8 -m unittest discover -s tests -p "test_fill_review.py" -v

Nothing here opens the live journal: AFTERBELL_JOURNAL_DIR points at a temporary folder before any app module is
imported, every database is a new file inside it.

The rows are written the way a table is handed over: every cell as text, exactly
as TradingView shows it. Expected values are hand arithmetic, not what fill_review.py returns today.
"""
from __future__ import annotations

import atexit
import itertools
import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

CODE = Path(__file__).resolve().parents[1]
TESTS = Path(__file__).resolve().parent
ROOT = Path(tempfile.mkdtemp(prefix="tj-fill-screenshot-"))
atexit.register(shutil.rmtree, ROOT, ignore_errors=True)

# The data folder has to be chosen before config.py is imported (it reads the environment once).
_CONFIG_WAS_LOADED = "config" in sys.modules   # another test module of the same run got there first
if not _CONFIG_WAS_LOADED:
    (ROOT / "data").mkdir()
    os.environ["AFTERBELL_JOURNAL_DIR"] = str(ROOT / "data")
for _path in (str(TESTS), str(CODE)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import config  # noqa: E402
import trader  # noqa: E402, F401


def _inside(child: Path, parent: Path) -> bool:
    try:
        Path(child).resolve().relative_to(Path(parent).resolve())
        return True
    except ValueError:
        return False


_LIVE = Path(os.environ.get("APPDATA") or Path.home()) / "TradingJournal"
if Path(config.__file__).resolve().parent != CODE:
    raise RuntimeError(f"config.py was imported from {config.__file__}, not from the copy under test ({CODE})")
if (_inside(config.DATA_DIR, _LIVE) or _inside(_LIVE, config.DATA_DIR)
        or "TradingJournal" in Path(config.DATA_DIR).parts):
    raise RuntimeError(f"config.DATA_DIR is the live journal ({config.DATA_DIR}): refusing to run")
if not _inside(config.DATA_DIR, Path(tempfile.gettempdir())):
    raise RuntimeError(f"config.DATA_DIR is {config.DATA_DIR}, not a temporary folder: refusing to run")

import fill_review as fs  # noqa: E402
import recovery  # noqa: E402
from db import Database, Trade  # noqa: E402

READ_AT = "2026-12-03T05:00:00Z"          # 4:00 pm on Thu 3 Dec 2026 in Sydney (UTC+11)
SYDNEY = {"kind": "offset", "minutes": 660, "shown": "UTC+11"}
DAY = "2026-12-03"
GOLD = "Micro Gold (COMEX)"                 # the journal's name for MGC (config.TV_SYMBOLS)


def row(symbol, side, qty, price, time, order_id=None, table="table 1", status="Filled") -> dict:
    """One filled row of the Orders table, cells as text."""
    r = {"symbol": symbol, "side": side, "qty": str(qty), "price": str(price),
         "time": time if " " in time or not time else f"{DAY} {time}", "status": status, "table": table}
    if order_id is not None:
        r["orderId"] = str(order_id)
    return r


def order(symbol, side, kind, time, status, order_id, limit="", stop="", tp="", sl="") -> dict:
    return {"table": "table 1", "symbol": symbol, "side": side, "type": kind, "qty": "2", "limitPrice": str(limit),
            "stopPrice": str(stop), "takeProfit": str(tp), "stopLoss": str(sl), "status": status,
            "time": f"{DAY} {time}", "orderId": str(order_id)}


def message(rows, orders=None, zone=SYDNEY, **extra) -> dict:
    out = {"source": "tradingview", "readAt": READ_AT, "timeZone": zone,
           "locale": "en-AU", "fills": rows}
    if orders is not None:
        out["orders"] = orders
    out.update(extra)
    return out


def read(rows, **kw) -> fs.Payload:
    return fs.parse_payload(message(rows, **kw))


def positions(rows, **kw) -> list[fs.RoundTrip]:
    return fs.round_trips(read(rows, **kw).fills)


def shape(trip: fs.RoundTrip) -> tuple:
    """(contract, direction, contracts, entry price, exit price, closed)"""
    return (trip.contract, trip.direction, trip.contracts, trip.entry_price, trip.exit_price, trip.complete)


def trade(tid: int, time: str, symbol: str = GOLD, day: str = DAY, **kw) -> Trade:
    t = Trade(trade_date=day, trade_time=time, symbol=symbol, **kw)
    t.id = tid
    return t


def proposed(rows, trades=(), in_journal=None, order_links=None, **kw) -> tuple[list[fs.Proposal], fs.Payload]:
    parsed = read(rows, **kw)
    proposals = fs.propose(fs.round_trips(parsed.fills, parsed.orders), list(trades), in_journal or {}, order_links)
    fs.validate(proposals, parsed)
    return proposals, parsed


# Three closed gold trades on one contract, oldest first, each with Tradovate-style order numbers.
THREE_CLOSED = [
    row("MGCZ2026", "Buy", 1, "4,100.0", "09:00:00", 101), row("MGCZ2026", "Sell", 1, "4,102.0", "09:10:00", 102),
    row("MGCZ2026", "Sell", 1, "4,110.0", "10:00:00", 103), row("MGCZ2026", "Buy", 1, "4,108.0", "10:20:00", 104),
    row("MGCZ2026", "Buy", 2, "4,105.0", "11:00:00", 105), row("MGCZ2026", "Sell", 2, "4,111.0", "11:30:00", 106),
]


# ---- 1. reading the rows ------------------------------------------------------------------------

class ParsePayload(unittest.TestCase):
    def test_a_row_becomes_a_fill(self):
        parsed = read([row("MNQZ2026", "Buy", 2, "29,875.25", "09:31:05", 5001)])
        self.assertEqual(parsed.problems, [])
        self.assertEqual(parsed.blocks, {})
        (f,) = parsed.fills
        self.assertEqual((f.symbol, f.root, f.contract, f.side, f.qty, f.price, f.at, f.order_id),
                         ("MNQZ2026", "MNQ", "MNQZ2026", "buy", 2.0, 29875.25, datetime(2026, 12, 3, 9, 31, 5), "5001"))
        self.assertEqual(f.signed_qty, 2.0)

    def test_not_a_fill_message_is_refused(self):
        for bad in (None, [], {}, {"fills": "x"}, {"fills": None}):
            with self.subTest(message=bad), self.assertRaises(ValueError):
                fs.parse_payload(bad)

    def test_times_are_converted_to_sydney_from_the_chart_zone(self):
        utc = read([row("MGCZ2026", "Sell", 1, 4100, "2026-12-02 22:15:30", 1)],
                   zone={"kind": "offset", "minutes": 0, "shown": "UTC", "browser": "Etc/UTC"})
        self.assertEqual(utc.fills[0].at, datetime(2026, 12, 3, 9, 15, 30))       # UTC + 11 h
        self.assertEqual(utc.blocks, {})
        new_york = read([row("MGCZ2026", "Sell", 1, 4100, "2026-12-02 17:15:30", 1)],
                        zone={"kind": "iana", "name": "America/New_York"})
        self.assertEqual(new_york.fills[0].at, datetime(2026, 12, 3, 9, 15, 30))  # EST is UTC-5: +16 h
        self.assertEqual(new_york.blocks, {})

    def test_sides_and_number_shapes_tradingview_shows(self):
        for text, want in (("29,875.25", 29875.25), ("4100.5", 4100.5), ("4,100", 4100.0), ("2", 2.0),
                           ("1,234,567.5", 1234567.5), ("29 875.25", 29875.25), ("29 875.25", 29875.25),
                           ("−1", -1.0), ("-1.5", -1.5), (" 12 ", 12.0), (3, 3.0), (2.5, 2.5)):
            with self.subTest(text=text):
                self.assertEqual(fs.parse_number(text), want)
        for text, want in (("Buy", "buy"), ("SELL", "sell"), ("Long", "buy"), ("Short", "sell"), ("", None),
                           ("Hold", None)):
            with self.subTest(side=text):
                self.assertEqual(fs.parse_side(text), want)

    def test_a_number_that_is_not_a_plain_number_is_not_read(self):
        # European "29.875,25" used to come out as 29.87525, "4,100.5 USD" as 4100.5: the first number found.
        for text in ("29.875,25", "29 875,25", "4,100.5 USD", "USD 4100.5", "$4,100.50", "4100.5 (2)", "1,5", "4.100.5",
                     "41,00.5", "12,3456", "", "abc", "—", "4100.", ".5", "1e3", None, True, float("nan"),
                     float("inf")):
            with self.subTest(text=text):
                self.assertIsNone(fs.parse_number(text))

    def test_a_row_with_a_european_price_is_an_unreadable_row(self):
        parsed = read([row("MNQZ2026", "Buy", 1, "29.875,25", "09:31:05", 1)])
        self.assertEqual(parsed.fills, [])
        self.assertEqual(len(parsed.problems), 1)
        self.assertIn("couldn't read the price", parsed.problems[0])
        self.assertIn("29.875,25", parsed.problems[0])

    def test_quantity_shown_as_filled_of_total(self):
        self.assertEqual(fs.parse_quantity("2/2"), 2.0)
        self.assertEqual(fs.parse_quantity("1 / 3"), 1.0)
        self.assertEqual(fs.parse_quantity("2"), 2.0)
        for text in ("2/x", "x/2", "1/2/3", "/", "2 of 2"):
            with self.subTest(text=text):
                self.assertIsNone(fs.parse_quantity(text))
        self.assertIsNone(fs.parse_number("2/2"), "a price is never a fraction")

    def test_date_shapes(self):
        today = datetime(2026, 12, 3).date()
        for text, month_first, want in (
                ("2026-12-02 09:31:05", False, datetime(2026, 12, 2, 9, 31, 5)),
                ("02/12/2026 09:31:05", False, datetime(2026, 12, 2, 9, 31, 5)),
                ("12/02/2026 09:31:05", True, datetime(2026, 12, 2, 9, 31, 5)),
                ("Dec 2, 2026 9:31:05 PM", False, datetime(2026, 12, 2, 21, 31, 5)),
                ("2 Dec 2026 09:31:05", False, datetime(2026, 12, 2, 9, 31, 5))):
            with self.subTest(text=text):
                self.assertEqual(fs.parse_time_text(text, today, month_first), (want, True, ""))
        self.assertEqual(fs.parse_time_text("2026-12-02 09:31", today, False), (datetime(2026, 12, 2, 9, 31), False, ""))
        for text in ("", "soon", "2026-12-02", "25:00:00", "13:00:00 pm"):
            with self.subTest(text=text):
                self.assertIsNone(fs.parse_time_text(text, today, False))

    def test_the_same_order_on_two_tabs_is_one_fill_but_twice_in_one_table_is_two(self):
        twice = read([row("MGCZ2026", "Buy", 1, 4100, "09:00:00", 7, table="table 1"),
                      row("MGCZ2026", "Buy", 1, 4100, "09:00:00", 7, table="table 2")])
        self.assertEqual(len(twice.fills), 1)
        pieces = read([row("MGCZ2026", "Buy", 1, 4100, "09:00:00", 7), row("MGCZ2026", "Buy", 1, 4100, "09:00:00", 7)])
        self.assertEqual([f.key for f in pieces.fills], ["MGC|buy|1|4100|order:7#1", "MGC|buy|1|4100|order:7#2"])
        # ...and a History row without an order number next to the Orders row that has one
        mixed = read([row("MGCZ2026", "Buy", 1, 4100, "09:00:00", 7, table="table 1"),
                      row("MGCZ2026", "Buy", 1, 4100, "09:00:00", table="table 2")])
        self.assertEqual([f.order_id for f in mixed.fills], ["7"])


class FillKeys(unittest.TestCase):
    """The key a fill is stored under in trade_fills. Every key already in the journal has one of these forms, so
    none of them may change (a changed key makes every read fill look new again)."""

    def test_with_an_order_number(self):
        (f,) = read([row("MGCZ2026", "Buy", 2, "4,100.0", "10:00:00", 123)]).fills
        self.assertEqual(f.key, "MGC|buy|2|4100|order:123#1")

    def test_without_an_order_number(self):
        (f,) = read([row("MNQZ2026", "Sell", 1, "29,875.25", "10:00:00")]).fills
        self.assertEqual(f.key, "MNQ|sell|1|29875.25|2026-12-03T10:00:00|#1")

    def test_the_key_does_not_depend_on_the_contract_month_or_the_chart_zone(self):
        sydney = read([row("MGCG2027", "Buy", 2, 4100, "10:00:00", 123)]).fills[0]
        utc = read([row("COMEX_MINI:MGCG7", "Buy", 2, 4100, "2026-12-02 23:00:00", 123)],
                   zone={"kind": "offset", "minutes": 0}).fills[0]
        self.assertEqual(sydney.key, "MGC|buy|2|4100|order:123#1")
        self.assertEqual(utc.key, sydney.key)

    def test_a_reversal_is_two_parts_of_one_key(self):
        trips = positions([row("MGCZ2026", "Buy", 1, 4100, "09:00:00", 1), row("MGCZ2026", "Sell", 3, 4105, "09:30:00", 2),
                           row("MGCZ2026", "Buy", 2, 4101, "10:00:00", 3)])
        self.assertEqual([[f.key for f in t.fills] for t in trips],
                         [["MGC|buy|1|4100|order:1#1", "MGC|sell|3|4105|order:2#1/close"],
                          ["MGC|sell|3|4105|order:2#1/open", "MGC|buy|2|4101|order:3#1"]])


# ---- 2. positions ---------------------------------------------------------------------------------------------

class RoundTrips(unittest.TestCase):
    def test_one_simple_trade(self):
        (trip,) = positions([row("MGCZ2026", "Buy", 2, 4100, "10:00:00", 1), row("MGCZ2026", "Sell", 2, 4110, "10:30:00", 2)])
        self.assertEqual(shape(trip), ("MGCZ2026", "long", 2.0, 4100.0, 4110.0, True))
        self.assertEqual((trip.root, trip.entry_at, trip.exit_at),
                         ("MGC", datetime(2026, 12, 3, 10, 0), datetime(2026, 12, 3, 10, 30)))
        self.assertEqual(trip.doubts, [])
        self.assertTrue(trip.whole)
        self.assertEqual(fs.gross_pnl(trip), 200.0)   # 10 points x 2 contracts x $10 a point, before commissions

    def test_a_scale_in_and_partial_exits_are_one_trade(self):
        (trip,) = positions([row("MGCZ2026", "Sell", 1, 4110, "10:00:00", 1), row("MGCZ2026", "Sell", 2, 4113, "10:02:00", 2),
                             row("MGCZ2026", "Buy", 1, 4105, "10:10:00", 3), row("MGCZ2026", "Buy", 2, 4102, "10:20:00", 4)])
        self.assertEqual(shape(trip), ("MGCZ2026", "short", 3.0, 4112.0, 4103.0, True))   # (4110 + 2x4113)/3, (4105 + 2x4102)/3
        self.assertEqual((len(trip.entries), len(trip.exits)), (2, 2))
        self.assertEqual(trip.doubts, [])

    def test_a_reversal_is_split_in_two(self):
        trips = positions([row("MGCZ2026", "Buy", 1, 4100, "09:00:00", 1), row("MGCZ2026", "Sell", 3, 4105, "09:30:00", 2),
                           row("MGCZ2026", "Buy", 2, 4101, "10:00:00", 3)])
        self.assertEqual([shape(t) for t in trips], [("MGCZ2026", "long", 1.0, 4100.0, 4105.0, True),
                                                     ("MGCZ2026", "short", 2.0, 4105.0, 4101.0, True)])
        self.assertEqual([t.doubts for t in trips], [[], []])

    def test_positions_come_back_oldest_first_whatever_order_the_table_lists_them(self):
        newest_first = positions(list(reversed(THREE_CLOSED)))
        self.assertEqual([(t.direction, t.contracts, t.entry_at.strftime("%H:%M")) for t in newest_first],
                         [("long", 1.0, "09:00"), ("short", 1.0, "10:00"), ("long", 2.0, "11:00")])
        self.assertTrue(all(t.whole for t in newest_first))

    def test_two_contract_months_are_never_netted_together(self):
        # A long in the December contract with a short in February open at the same time. By root alone this was
        # read as "long 4100 -> 4140" and "short 4110 -> 4135": two trades that never happened.
        trips = positions([row("MGCZ2026", "Buy", 2, 4100, "10:00:00", 1), row("MGCG2027", "Sell", 2, 4140, "10:05:00", 2),
                           row("MGCZ2026", "Sell", 2, 4110, "10:10:00", 3), row("MGCG2027", "Buy", 2, 4135, "10:15:00", 4)])
        self.assertEqual([shape(t) for t in trips], [("MGCZ2026", "long", 2.0, 4100.0, 4110.0, True),
                                                     ("MGCG2027", "short", 2.0, 4140.0, 4135.0, True)])
        self.assertEqual([t.root for t in trips], ["MGC", "MGC"])   # still matched to the journal by the root
        self.assertEqual([fs.gross_pnl(t) for t in trips], [200.0, 100.0])
        self.assertTrue(all(t.whole for t in trips))

    def test_one_contract_written_two_ways_is_one_contract(self):
        (trip,) = positions([row("COMEX_MINI:MGCZ6", "Buy", 1, 4100, "10:00:00", 1),
                             row("MGCZ2026", "Sell", 1, 4110, "10:30:00", 2)])
        self.assertEqual(shape(trip), ("MGCZ2026", "long", 1.0, 4100.0, 4110.0, True))

    def test_a_symbol_with_no_month_is_its_own_group(self):
        trips = positions([row("MGC1!", "Buy", 1, 4100, "10:00:00", 1), row("MGC", "Sell", 1, 4110, "10:30:00", 2),
                           row("MGCZ2026", "Sell", 1, 4120, "10:40:00", 3), row("MGCZ2026", "Buy", 1, 4115, "10:50:00", 4)])
        self.assertEqual([shape(t) for t in trips], [("MGC", "long", 1.0, 4100.0, 4110.0, True),
                                                     ("MGCZ2026", "short", 1.0, 4120.0, 4115.0, True)])


class SameTime(unittest.TestCase):
    """Two fills that show the same time: which came first decides long or short, one trade or two."""

    def test_order_numbers_decide_nothing_they_are_the_order_the_orders_were_placed_in(self):
        # A resting exit has a lower number than the entry that was placed again after it.
        for buy, sell in ((11, 12), (12, 11), (998, 1002)):
            with self.subTest(buy=buy, sell=sell):
                (trip,) = positions([row("MGCZ2026", "Sell", 1, 4100, "10:00:05", sell),
                                     row("MGCZ2026", "Buy", 1, 4095, "10:00:05", buy)])
                self.assertEqual(trip.doubts, [fs.SAME_TIME])

    def test_without_order_numbers_the_table_position_decides(self):
        # Newest first (the times say so): the lower row is the older one.
        newest_first = [row("MGCZ2026", "Sell", 1, 4100, "10:00:05"), row("MGCZ2026", "Buy", 1, 4095, "10:00:05"),
                        row("MGCZ2026", "Sell", 1, 4090, "09:30:00"), row("MGCZ2026", "Buy", 1, 4085, "09:00:00")]
        for name, rows in (("newest first", newest_first), ("oldest first", list(reversed(newest_first)))):
            with self.subTest(table=name):
                trips = positions(rows)
                self.assertEqual([shape(t) for t in trips], [("MGCZ2026", "long", 1.0, 4085.0, 4090.0, True),
                                                             ("MGCZ2026", "long", 1.0, 4095.0, 4100.0, True)])
                self.assertEqual([t.doubts for t in trips], [[], []])

    def test_no_seconds_shown_exit_and_next_entry_in_the_same_minute(self):
        # Trade 1 exits and trade 2 enters at 10:05. Sorted by time alone they merged into one long of 2.
        rows = [row("MGCZ2026", "Sell", 1, 4112, "10:20"), row("MGCZ2026", "Buy", 1, 4106, "10:05"),
                row("MGCZ2026", "Sell", 1, 4105, "10:05"), row("MGCZ2026", "Buy", 1, 4100, "09:50")]
        parsed = read(rows)
        trips = fs.round_trips(parsed.fills)
        self.assertEqual([shape(t) for t in trips], [("MGCZ2026", "long", 1.0, 4100.0, 4105.0, True),
                                                     ("MGCZ2026", "long", 1.0, 4106.0, 4112.0, True)])
        self.assertEqual(len(parsed.problems), 4)                       # said, but it doesn't stop anything
        self.assertTrue(all("no seconds" in p for p in parsed.problems))
        self.assertEqual(parsed.blocks, {})

    def test_when_nothing_says_which_came_first_it_is_not_guessed(self):
        trips = positions([row("MGCZ2026", "Sell", 1, 4100, "10:00:05"), row("MGCZ2026", "Buy", 1, 4095, "10:00:05")])
        self.assertEqual(len(trips), 1)
        self.assertEqual(trips[0].doubts, [fs.SAME_TIME])
        self.assertFalse(trips[0].whole)
        proposals, _parsed = proposed([row("MGCZ2026", "Sell", 1, 4100, "10:00:05"),
                                       row("MGCZ2026", "Buy", 1, 4095, "10:00:05")])
        self.assertEqual(proposals[0].blocked, [fs.SAME_TIME])
        self.assertEqual(fs.latest_position(proposals)[0], None)

    def test_a_table_not_sorted_by_time_gives_no_order(self):
        rows = [row("MGCZ2026", "Sell", 1, 4100, "10:00:05"), row("MGCZ2026", "Buy", 1, 4085, "09:00:00"),
                row("MGCZ2026", "Buy", 1, 4095, "10:00:05"), row("MGCZ2026", "Sell", 1, 4090, "09:30:00")]
        trips = positions(rows)
        self.assertEqual([t.doubts for t in trips], [[], [fs.SAME_TIME]])

    def test_same_time_on_two_tables_gives_no_order(self):
        rows = [row("MGCZ2026", "Buy", 1, 4085, "09:00:00"), row("MGCZ2026", "Sell", 1, 4090, "09:30:00"),
                row("MGCZ2026", "Buy", 1, 4095, "10:00:05"),
                row("MGCZ2026", "Sell", 1, 4100, "10:00:05", table="table 2")]
        self.assertEqual([t.doubts for t in positions(rows)], [[], [fs.SAME_TIME]])

    # Made-up tables below are newest first, each row with its place, as they are handed over.
    @staticmethod
    def listed(*rows) -> tuple[list[dict], list[dict]]:
        """(the filled rows, every row as an order) of one table, from (number, side, type, qty, price, time, status)."""
        fills, orders = [], []
        for place, (number, side, kind, qty, price, time, status) in enumerate(rows):
            if status == "Filled":
                fills.append(row("MGCZ2026", side, qty, price, time, number) | {"row": place})
            orders.append(order("MGCZ2026", side, kind, time, status, number,
                                **{"stop" if "Stop" in kind else "limit": price}) | {"row": place, "qty": str(qty)})
        return fills, orders

    def trips(self, *rows) -> list[fs.RoundTrip]:
        fills, orders = self.listed(*rows)
        parsed = read(fills, orders=orders)
        return fs.round_trips(parsed.fills, parsed.orders)

    def test_a_stop_loss_closes_so_the_entry_came_first(self):
        # The entry was placed again (a newer number) and stopped out in the same second.
        for exit_kind in ("Stop Loss", "Take Profit"):
            (trip,) = self.trips((104, "Buy", "Limit", 1, 4100, "10:00:05", "Filled"),
                                 (103, "Sell", exit_kind, 1, 4099, "10:00:05", "Filled"))
            self.assertEqual(shape(trip), ("MGCZ2026", "long", 1.0, 4100.0, 4099.0, True))
            self.assertEqual(trip.doubts, [])

    def test_a_plain_stop_could_be_either_so_it_is_not_guessed(self):
        (trip,) = self.trips((104, "Buy", "Limit", 1, 4100, "10:00:05", "Filled"),
                             (103, "Sell", "Stop", 1, 4099, "10:00:05", "Filled"))
        self.assertEqual(trip.doubts, [fs.SAME_TIME])

    def test_a_scale_in_the_second_an_older_target_fills_is_not_two_trades(self):
        # Long 1; in one second its resting target sells 1 and a new order buys 1. One trade or two: not known. The
        # table lists that second by order number, which says nothing.
        rows = ((111, "Sell", "Limit", 1, 4110, "10:20:00", "Filled"),
                (110, "Buy", "Market", 1, 4104, "10:10:00", "Filled"),
                (103, "Sell", "Limit", 1, 4104, "10:10:00", "Filled"),
                (101, "Buy", "Market", 1, 4100, "10:00:00", "Filled"))
        self.assertTrue(all(fs.SAME_TIME in t.doubts for t in self.trips(*rows)))
        # A Take Profit can be neither proved to come first: it closes 1 either way.
        profit = (rows[0], rows[1], (103, "Sell", "Take Profit", 1, 4104, "10:10:00", "Filled"), rows[3])
        self.assertTrue(all(fs.SAME_TIME in t.doubts for t in self.trips(*profit)))

    def test_the_tables_order_decides_where_it_is_not_just_the_order_numbers(self):
        # The bracket's two halves ended in one second, and the filled one is listed below the cancelled one although
        # its number is higher: this table doesn't lay a second out by number, so its order is when things happened.
        rows = ((111, "Sell", "Limit", 1, 4110, "10:20:00", "Filled"),
                (112, "Sell", "Stop", 1, 4090, "10:20:00", "Cancelled"),
                (110, "Buy", "Market", 1, 4104, "10:10:00", "Filled"),
                (103, "Sell", "Limit", 1, 4104, "10:10:00", "Filled"),
                (101, "Buy", "Market", 1, 4100, "10:00:00", "Filled"))
        for name, table in (("newest first", rows), ("oldest first", rows[::-1])):
            with self.subTest(table=name):
                trips = self.trips(*table)
                self.assertEqual([shape(t) for t in trips], [("MGCZ2026", "long", 1.0, 4100.0, 4104.0, True),
                                                             ("MGCZ2026", "long", 1.0, 4104.0, 4110.0, True)])
                self.assertEqual([t.doubts for t in trips], [[], []])

    def test_market_orders_fill_in_the_order_they_are_placed(self):
        (trip,) = self.trips((104, "Sell", "Market", 1, 4099, "10:00:00", "Filled"),
                             (101, "Buy", "Market", 1, 4100, "10:00:00", "Filled"))
        self.assertEqual((shape(trip), trip.doubts), (("MGCZ2026", "long", 1.0, 4100.0, 4099.0, True), []))
        # out and in again in one second
        trips = self.trips((106, "Sell", "Limit", 1, 4110, "10:20:00", "Filled"),
                           (105, "Buy", "Market", 1, 4105, "10:10:00", "Filled"),
                           (104, "Sell", "Market", 1, 4105, "10:10:00", "Filled"),
                           (101, "Buy", "Market", 1, 4100, "10:00:00", "Filled"))
        self.assertEqual([(t.direction, t.contracts, t.doubts) for t in trips], [("long", 1.0, [])] * 2)
        # a Limit order among them can have filled at any moment of that second, the two Market orders only one way round
        trips = self.trips((106, "Sell", "Market", 1, 4105, "10:10:00", "Filled"),
                           (105, "Buy", "Market", 1, 4105, "10:10:00", "Filled"),
                           (104, "Sell", "Take Profit", 1, 4105, "10:10:00", "Filled"),
                           (101, "Buy", "Market", 1, 4100, "10:00:00", "Filled"))
        self.assertTrue(all(fs.SAME_TIME in t.doubts for t in trips))

    def test_other_rows_can_show_the_table_is_not_sorted_by_time(self):
        # The two fills before it happen to be in time order; the cancelled order between them isn't.
        rows = [row("MGCZ2026", "Sell", 1, 4100, "10:00:05") | {"row": 0},
                row("MGCZ2026", "Buy", 1, 4095, "10:00:05") | {"row": 1},
                row("MGCZ2026", "Sell", 1, 4090, "09:30:00") | {"row": 3},
                row("MGCZ2026", "Buy", 1, 4085, "09:00:00") | {"row": 4}]
        self.assertEqual([t.doubts for t in positions(rows)], [[], []])
        stray = order("MGCZ2026", "Sell", "Stop", "11:00:00", "Cancelled", "", stop=4080) | {"row": 2}
        self.assertEqual([t.doubts for t in positions(rows, orders=[stray])], [[], [fs.SAME_TIME]])

    def test_two_buys_at_the_same_time_need_no_order(self):
        (trip,) = positions([row("MGCZ2026", "Buy", 1, 4095, "10:00:05"), row("MGCZ2026", "Buy", 1, 4096, "10:00:05"),
                             row("MGCZ2026", "Sell", 2, 4100, "10:30:00")])
        self.assertEqual(shape(trip), ("MGCZ2026", "long", 2.0, 4095.5, 4100.0, True))
        self.assertEqual(trip.doubts, [])


class CutOffTable(unittest.TestCase):
    """The Orders table may not list the old rows, so the oldest fill shown needn't be an opening one."""

    # The buy that opened trade 1 isn't listed. Trade 2 (long 4105 -> 4110) is whole in real life.
    START_MISSING = [row("MGCZ2026", "Sell", 2, 4100, "09:00:00", 2), row("MGCZ2026", "Buy", 2, 4105, "10:00:00", 3),
                     row("MGCZ2026", "Sell", 2, 4110, "10:30:00", 4)]

    def test_a_table_that_starts_part_way_makes_no_creatable_position(self):
        trips = positions(self.START_MISSING)
        # what the walk from the oldest row gives: a "short" that never happened, then an "open short"
        self.assertEqual([(t.direction, t.complete) for t in trips], [("short", True), ("short", False)])
        self.assertEqual(trips[0].doubts, [fs.STARTS_PART_WAY])
        self.assertEqual(trips[1].doubts, [fs.not_flat("MGCZ2026")])
        self.assertFalse(any(t.whole for t in trips))

    def test_the_reason_says_both_possibilities_and_what_to_do(self):
        why = fs.not_flat("MGCZ2026")
        for words in ("MGCZ2026", "still open", "cut off", "open Orders", "choose All", "scroll",
                      "take the screenshot again"):
            self.assertIn(words, why)
        self.assertIn("starts part-way", fs.STARTS_PART_WAY)
        self.assertIn("choose All", fs.STARTS_PART_WAY)

    def test_nothing_can_be_created_from_it(self):
        proposals, _parsed = proposed(self.START_MISSING)
        self.assertEqual([p.status for p in proposals], [fs.UNMATCHED, fs.UNMATCHED])
        self.assertEqual([p.blocked for p in proposals], [[fs.STARTS_PART_WAY], []])
        self.assertEqual(fs.latest_position(proposals), (None, ""))
        # the newest one can be saved as an open trade, but only if you say so: that is said plainly
        # (still_open), and its card says the rest
        self.assertIn("still open in the fills shown", fs.still_open(proposals))

    def test_a_trade_still_open_leaves_the_closed_ones_before_it_alone_when_the_table_goes_further_back(self):
        # An MNQ trade is listed before the first gold fill, so the table doesn't start at the gold fills.
        rows = [row("MNQZ2026", "Buy", 1, "29,800.00", "08:00:00", 1), row("MNQZ2026", "Sell", 1, "29,810.00", "08:10:00", 2),
                row("MGCZ2026", "Buy", 1, 4100, "09:00:00", 3), row("MGCZ2026", "Sell", 1, 4104, "09:10:00", 4),
                row("MGCZ2026", "Buy", 1, 4106, "10:00:00", 5)]
        trips = positions(rows)
        self.assertEqual([(t.contract, t.complete, t.doubts) for t in trips],
                         [("MNQZ2026", True, []), ("MGCZ2026", True, []), ("MGCZ2026", False, [fs.not_flat("MGCZ2026")])])

    def test_a_trade_still_open_at_the_very_start_of_the_table_puts_the_ones_before_it_in_doubt(self):
        rows = [row("MGCZ2026", "Buy", 1, 4100, "09:00:00", 3), row("MGCZ2026", "Sell", 1, 4104, "09:10:00", 4),
                row("MGCZ2026", "Buy", 1, 4106, "10:00:00", 5)]
        trips = positions(rows)
        self.assertEqual([t.doubts for t in trips], [[fs.STARTS_PART_WAY], [fs.not_flat("MGCZ2026")]])

    def test_one_contract_cut_off_does_not_put_another_in_doubt(self):
        rows = self.START_MISSING + [row("MNQZ2026", "Buy", 1, "29,800.00", "11:00:00", 8),
                                     row("MNQZ2026", "Sell", 1, "29,810.00", "11:10:00", 9)]
        proposals, _parsed = proposed(rows)
        by = {p.trip.contract: p for p in proposals if p.trip.complete or p.trip.contract == "MNQZ2026"}
        self.assertEqual(by["MNQZ2026"].blocked, [])
        self.assertIs(fs.latest_position(proposals)[0], by["MNQZ2026"])

    def test_a_whole_position_still_matches_its_journal_trade(self):
        proposals, _parsed = proposed(THREE_CLOSED, [trade(5, "11:01")])
        self.assertEqual([(p.status, p.trade_id) for p in proposals],   # 121 min, 61 min and 1 min from the trade
                         [(fs.UNMATCHED, None), (fs.CONFIRM, None), (fs.CLEAR, 5)])
        changes = {c.field: (c.new, c.state) for c in fs.field_changes(proposals[2].trip, trade(5, "11:01"))}
        self.assertEqual(changes, {"trade_time": ("11:00", fs.DIFFERS), "exit_time": ("11:30", fs.FILL),
                                   "entry_price": (4105.0, fs.FILL), "exit_price": (4111.0, fs.FILL),
                                   "contracts": (2.0, fs.FILL)})

    def test_a_position_in_doubt_is_never_a_clear_match(self):
        # The phantom "short" of START_MISSING starts at 09:00: a trade typed in at 09:00 must not get its prices.
        proposals, _parsed = proposed(self.START_MISSING, [trade(5, "09:00")])
        first = proposals[0]
        self.assertEqual((first.status, first.trade_id, first.candidates), (fs.CONFIRM, None, [5]))
        self.assertIn(fs.STARTS_PART_WAY, first.reasons)

    def test_an_open_position_can_still_be_matched_by_hand(self):
        rows = [row("MGCZ2026", "Buy", 1, 4106, "10:00:00", 5)]
        proposals, _parsed = proposed(rows, [trade(5, "10:00")])
        (p,) = proposals
        self.assertEqual((p.status, p.trade_id, p.candidates), (fs.CONFIRM, None, [5]))
        changes = {c.field for c in fs.field_changes(p.trip, trade(5, "10:00"))}
        self.assertEqual(changes, {"trade_time", "entry_price", "contracts"})   # no exit until it is closed


# ---- 3. which trade ------------------------------------------------------------------------------------------

ONE_TRADE = [row("MGCZ2026", "Buy", 2, 4100, "10:00:00", 1), row("MGCZ2026", "Sell", 2, 4110, "10:30:00", 2)]


class Propose(unittest.TestCase):
    def test_clear_when_one_trade_is_within_five_minutes(self):
        (p,), _ = proposed(ONE_TRADE, [trade(3, "10:04"), trade(4, "13:00")])
        self.assertEqual((p.status, p.trade_id, p.reasons, p.linked), (fs.CLEAR, 3, [], None))

    def test_confirm_when_two_trades_are_close(self):
        (p,), _ = proposed(ONE_TRADE, [trade(3, "10:02"), trade(4, "10:09")])
        self.assertEqual((p.status, p.trade_id, p.candidates), (fs.CONFIRM, None, [3, 4]))
        self.assertEqual(len(p.reasons), 1)

    def test_confirm_when_the_nearest_trade_is_further_than_five_minutes(self):
        (p,), _ = proposed(ONE_TRADE, [trade(3, "10:40")])
        self.assertEqual((p.status, p.trade_id, p.candidates), (fs.CONFIRM, None, [3]))

    def test_confirm_when_the_journal_trade_goes_the_other_way(self):
        (p,), _ = proposed(ONE_TRADE, [trade(3, "10:00", entry_price=4100.0, stop_price=4105.0)])   # a short
        self.assertEqual((p.status, p.trade_id), (fs.CONFIRM, None))
        self.assertIn("The journal trade is a short, these fills are a long", p.reasons)

    def test_unmatched_when_no_trade_is_near(self):
        (p,), _ = proposed(ONE_TRADE, [trade(3, "10:00", symbol="Micro E-mini NASDAQ (MNQ)")])
        self.assertEqual((p.status, p.trade_id, p.same_day), (fs.UNMATCHED, None, []))
        self.assertEqual(p.reasons, ["No MGC trade in the journal near 3 Dec 10:00 am"])

    def test_read_when_every_fill_is_linked_to_one_trade(self):
        keys = {"MGC|buy|2|4100|order:1#1": 8, "MGC|sell|2|4110|order:2#1": 8}
        (p,), _ = proposed(ONE_TRADE, [trade(8, "10:00")], keys)
        self.assertEqual((p.status, p.trade_id, p.linked), (fs.IN_JOURNAL, 8, 8))

    def test_a_partly_linked_position_goes_only_to_its_own_trade(self):
        # the entry was read while the trade was open; trade 9 is nearer in time but isn't its trade
        (p,), _ = proposed(ONE_TRADE, [trade(8, "09:00"), trade(9, "10:00")], {"MGC|buy|2|4100|order:1#1": 8})
        self.assertEqual((p.status, p.trade_id, p.candidates, p.linked), (fs.CLEAR, 8, [8], 8))

    def test_fills_split_between_two_trades_are_never_decided_for_you(self):
        (p,), _ = proposed(ONE_TRADE, [trade(8, "10:00"), trade(9, "10:30")],
                           {"MGC|buy|2|4100|order:1#1": 8, "MGC|sell|2|4110|order:2#1": 9})
        self.assertEqual((p.status, p.trade_id, p.candidates, p.linked), (fs.CONFIRM, None, [8, 9], None))

    def test_two_positions_cannot_both_be_clearly_the_same_trade(self):
        rows = [row("MGCZ2026", "Buy", 1, 4100, "10:00:00", 1), row("MGCZ2026", "Sell", 1, 4110, "10:01:00", 2),
                row("MGCZ2026", "Buy", 1, 4100, "10:02:00", 3), row("MGCZ2026", "Sell", 1, 4110, "10:03:00", 4)]
        proposals, _ = proposed(rows, [trade(3, "10:01")])
        self.assertEqual([(p.status, p.trade_id) for p in proposals], [(fs.CONFIRM, None), (fs.CONFIRM, None)])

    def test_the_other_contract_size_is_offered_never_assumed(self):
        (p,), _ = proposed(ONE_TRADE, [trade(3, "10:00", symbol="GOLD")])   # GC, the full-size contract
        self.assertEqual((p.status, p.trade_id, p.same_day), (fs.UNMATCHED, None, [3]))
        self.assertEqual(p.candidates, [3])


class LatestOnly(unittest.TestCase):
    """The screenshot import sets ONE position to "Create a new trade": the last closed, whole one."""

    def test_three_closed_positions_only_the_newest_is_set_to_create(self):
        proposals, _ = proposed(THREE_CLOSED)
        self.assertEqual([p.status for p in proposals], [fs.UNMATCHED] * 3)
        latest, why = fs.latest_position(proposals)
        self.assertIs(latest, proposals[2])
        self.assertEqual(why, "")
        self.assertEqual(fs.older_unmatched(proposals), proposals[:2])
        self.assertEqual([p.blocked for p in proposals], [[], [], []])   # older ones can still be chosen by hand

    def test_the_newest_is_across_all_contracts(self):
        rows = THREE_CLOSED + [row("MNQZ2026", "Sell", 1, "29,800.00", "11:10:00", 201),
                               row("MNQZ2026", "Buy", 1, "29,790.00", "11:40:00", 202)]
        proposals, _ = proposed(rows)
        latest, _why = fs.latest_position(proposals)
        self.assertEqual((latest.trip.contract, latest.trip.direction), ("MNQZ2026", "short"))
        self.assertEqual(len(fs.older_unmatched(proposals)), 3)

    def test_newest_still_open_nothing_is_set_to_create(self):
        rows = THREE_CLOSED + [row("MGCZ2026", "Buy", 1, 4120, "12:00:00", 107)]
        proposals, _ = proposed(rows)
        # a trade that is simply still open is no fault: nothing is said as a warning, it is said plainly
        self.assertEqual(fs.latest_position(proposals), (None, ""))
        said = fs.still_open(proposals)
        self.assertIn("Your latest trade (MGCZ2026 long 1, entered 3 Dec 12:00:00 pm) is still open", said)
        self.assertIn("Import a new screenshot once it has closed", said)
        self.assertNotIn("can't", said)
        self.assertTrue(fs.plainly_open(proposals[3]))
        # the closed ones before it are "older": listed, never set to create
        self.assertEqual(fs.older_unmatched(proposals), proposals[:3])

    def test_newest_already_in_the_journal_nothing_is_set_to_create_and_nothing_needs_saying(self):
        keys = {"MGC|buy|2|4105|order:105#1": 8, "MGC|sell|2|4111|order:106#1": 8}
        proposals, _ = proposed(THREE_CLOSED, [trade(8, "11:00")], keys)
        # (the 10:00 position is an hour from trade 8, but trade 8 is the 11:00 position's: it isn't offered it)
        self.assertEqual([p.status for p in proposals], [fs.UNMATCHED, fs.UNMATCHED, fs.IN_JOURNAL])
        self.assertEqual(fs.latest_position(proposals), (None, ""))
        self.assertEqual(fs.still_open(proposals), "")
        self.assertEqual(fs.older_unmatched(proposals), proposals[:2])

    def test_newest_clearly_matching_a_trade_is_not_created(self):
        proposals, _ = proposed(THREE_CLOSED, [trade(8, "11:00")])
        self.assertEqual((proposals[2].status, proposals[2].trade_id), (fs.CLEAR, 8))
        self.assertEqual(fs.latest_position(proposals), (None, ""))

    def test_a_trade_that_day_that_could_be_it_holds_the_newest_back(self):
        # typed in by hand with a time two hours out: no match by time, but it may well be this trade
        proposals, _ = proposed(THREE_CLOSED, [trade(8, "13:30")])
        newest = proposals[2]
        self.assertEqual((newest.status, newest.same_day), (fs.UNMATCHED, [8]))
        self.assertEqual(fs.latest_position(proposals), (None, ""))
        self.assertTrue(any("(the trade of 3 Dec 2026, 1:30 pm)" in r and "pick it if it's this one" in r
                            for r in newest.reasons), newest.reasons)
        self.assertFalse(any("#8" in r for r in newest.reasons), "trade numbers are shown nowhere in the window")

    def test_a_trade_that_has_fills_from_somewhere_else_still_holds_it_back(self):
        # Trade 8 was imported from a CSV file (its fills have csv keys) with its time two hours out. It used to
        # count as "has its own fills", which set this position to create a second copy of it.
        proposals, _ = proposed(THREE_CLOSED, [trade(8, "13:30")], {"csv:tradovate:whatever": 8})
        newest = proposals[2]
        self.assertEqual((newest.status, newest.same_day), (fs.UNMATCHED, [8]))
        self.assertEqual(fs.latest_position(proposals), (None, ""))
        self.assertFalse(any("set to create" in r for r in newest.reasons), newest.reasons)

    def test_a_trade_another_position_of_this_screenshot_belongs_to_does_not_hold_it_back(self):
        keys = {"MGC|buy|1|4100|order:101#1": 8, "MGC|sell|1|4102|order:102#1": 8}   # the first trade, read earlier
        proposals, _ = proposed(THREE_CLOSED, [trade(8, "09:00")], keys)
        self.assertEqual([p.status for p in proposals], [fs.IN_JOURNAL, fs.UNMATCHED, fs.UNMATCHED])
        latest, why = fs.latest_position(proposals)
        self.assertIs(latest, proposals[2])
        self.assertEqual((latest.same_day, why), ([], ""))
        self.assertEqual(fs.older_unmatched(proposals), [proposals[1]])

    def test_two_positions_ending_at_the_same_second_no_single_latest(self):
        rows = [row("MGCZ2026", "Buy", 1, 4100, "11:00:00", 1), row("MGCZ2026", "Sell", 1, 4110, "11:30:00", 2),
                row("MNQZ2026", "Buy", 1, "29,800.00", "11:05:00", 3), row("MNQZ2026", "Sell", 1, "29,810.00", "11:30:00", 4)]
        proposals, _ = proposed(rows)
        latest, why = fs.latest_position(proposals)
        self.assertIsNone(latest)
        self.assertIn("2 positions end at the same time", why)
        self.assertEqual(fs.older_unmatched(proposals), [])

    def test_no_positions(self):
        self.assertEqual(fs.latest_position([]), (None, ""))
        self.assertEqual(fs.older_unmatched([]), [])

    def test_the_chart_picture_still_goes_to_the_position_with_the_latest_fill_in_the_charts_contract(self):
        rows = THREE_CLOSED + [row("MNQZ2026", "Sell", 1, "29,800.00", "11:10:00", 201),
                               row("MNQZ2026", "Buy", 1, "29,790.00", "11:40:00", 202)]
        proposals, _ = proposed(rows)
        self.assertEqual(fs.picture_position(proposals, "")[0].trip.contract, "MNQZ2026")
        gold, note = fs.picture_position(proposals, "MGC1! 4,111.0 ▲ +0.4% Unnamed")
        self.assertEqual((gold.trip.contract, gold.trip.entry_at.strftime("%H:%M"), note), ("MGCZ2026", "11:00", ""))
        none, note = fs.picture_position(proposals, "ES1! 6,000.00")
        self.assertIsNone(none)
        self.assertIn("ES", note)


# ---- validation: what must not become a new trade ---------------------------------------------------------------

class Validation(unittest.TestCase):
    def blocked(self, rows, **kw) -> list[list[str]]:
        proposals, _parsed = proposed(rows, **kw)
        return [p.blocked for p in proposals]

    def test_clean_rows_block_nothing(self):
        proposals, parsed = proposed(THREE_CLOSED)
        self.assertEqual((parsed.problems, parsed.blocks), ([], {}))
        self.assertEqual([p.blocked for p in proposals], [[], [], []])

    def test_an_unknown_chart_time_zone_blocks_every_new_trade(self):
        for zone in ({"kind": "unknown", "shown": ""}, None, {}, {"kind": "offset", "minutes": "660"},
                     {"kind": "iana", "name": "Mars/Olympus"}, "Sydney", {"kind": "offset", "minutes": True}):
            with self.subTest(zone=zone):
                proposals, parsed = proposed(THREE_CLOSED, zone=zone)
                self.assertEqual(parsed.blocks, {"": [fs.ZONE_UNKNOWN]})
                self.assertEqual([p.blocked for p in proposals], [[fs.ZONE_UNKNOWN]] * 3)
                self.assertEqual([p.shot_blocks for p in proposals], [[fs.ZONE_UNKNOWN]] * 3)
                # nothing is set to create; the reason holds for the whole screenshot, so it is said once (not per card)
                self.assertEqual(fs.latest_position(proposals), (None, ""))
                self.assertEqual([fs.own_blocks(p) for p in proposals], [[], [], []])
                self.assertIn("Couldn't read the chart's time zone", parsed.zone_note)
                # the times are still there (taken as Sydney time), so a trade you already have can be matched
                self.assertEqual(parsed.fills[0].at, datetime(2026, 12, 3, 9, 0))

    def test_a_known_zone_that_is_not_sydney_blocks_nothing(self):
        rows = [row("MGCZ2026", "Buy", 1, 4100, "2026-12-02 22:00:00", 1), row("MGCZ2026", "Sell", 1, 4104, "2026-12-02 22:10:00", 2)]
        self.assertEqual(self.blocked(rows, zone={"kind": "offset", "minutes": 0, "browser": "Etc/UTC"}), [[]])

    def test_a_message_that_does_not_say_the_pcs_zone_blocks_when_the_chart_is_not_on_sydney_time(self):
        # Only the chart's offset is known: the PC's zone can't be checked.
        rows = [row("MGCZ2026", "Buy", 1, 4100, "2026-12-02 21:00:01", 1),
                row("MGCZ2026", "Sell", 1, 4104, "2026-12-02 21:30:00", 2)]
        proposals, parsed = proposed(rows, zone={"kind": "offset", "minutes": 0, "shown": "UTC"})
        (why,) = parsed.blocks[""]
        self.assertIn("chart time zone (UTC+0) isn't Sydney time", why)
        self.assertIn("this PC's time zone isn't known", why)
        self.assertEqual(fs.latest_position(proposals), (None, ""))
        # on Sydney time, it is Sydney time whichever zone the panel used
        self.assertEqual(self.blocked(rows, zone=SYDNEY), [[]])
        # the new one, when the browser couldn't say: as before (not checked)
        self.assertEqual(self.blocked(rows, zone={"kind": "offset", "minutes": 0, "browser": ""}), [[]])

    def test_a_chart_zone_that_is_not_the_pcs_blocks_every_new_trade(self):
        # Seen once: the chart clock read UTC, but the panel listed the fills in the PC's own (Sydney) time, so they
        # were moved 11 hours. A trade closed last night (21:00-21:30) and read at 4 pm read as 8 am - 8:30 am today.
        rows = [row("MGCZ2026", "Buy", 1, 4100, "2026-12-02 21:00:01", 1),
                row("MGCZ2026", "Sell", 1, 4104, "2026-12-02 21:30:00", 2)]
        for minutes, shown in ((0, "UTC+0"), (-360, "UTC-6")):
            with self.subTest(chart=shown):
                zone = {"kind": "offset", "minutes": minutes, "shown": shown, "browser": "Australia/Sydney"}
                proposals, parsed = proposed(rows, zone=zone)
                (why,) = parsed.blocks[""]
                self.assertIn(f"chart time zone ({shown}) isn't this PC's (Australia/Sydney)", why)
                self.assertEqual([p.blocked for p in proposals], [[why]])
                self.assertEqual(fs.latest_position(proposals), (None, ""))
        # the chart and the PC on the same zone (whichever it is): the times are what they say
        for minutes, browser in ((660, "Australia/Sydney"), (0, "Etc/UTC"), (-360, "America/Chicago")):
            with self.subTest(browser=browser):
                zone = {"kind": "offset", "minutes": minutes, "shown": "", "browser": browser}
                self.assertEqual(self.blocked(rows, zone=zone), [[]])

    def test_matching_a_trade_still_works_with_an_unknown_zone(self):
        proposals, _ = proposed(ONE_TRADE, [trade(3, "10:01")], zone={"kind": "unknown"})
        self.assertEqual((proposals[0].status, proposals[0].trade_id), (fs.CLEAR, 3))
        self.assertEqual(proposals[0].blocked, [fs.ZONE_UNKNOWN])

    def test_a_time_with_no_date_blocks_that_contract(self):
        # 23:50 entry and 00:20 exit with no date both became "today": a same-day short with entry and exit swapped.
        rows = [row("MGCZ2026", "Buy", 1, 4100, "23:50:00 ", 1), row("MGCZ2026", "Sell", 1, 4104, "00:20:00 ", 2),
                row("MNQZ2026", "Buy", 1, "29,800.00", "09:00:00", 3), row("MNQZ2026", "Sell", 1, "29,810.00", "09:10:00", 4)]
        for r in rows[:2]:
            r["time"] = r["time"].strip()
        proposals, parsed = proposed(rows)
        self.assertEqual(list(parsed.blocks), ["MGCZ2026"])
        no_date, future = parsed.blocks["MGCZ2026"]   # (23:50 "today" is also after the screenshot at 4 pm)
        self.assertEqual(no_date, "A MGCZ2026 fill shows a time with no date, so its day isn't known")
        self.assertIn("dated in the future", future)
        self.assertEqual(sum("time with no date" in p for p in parsed.problems), 2)
        by = {p.trip.contract: p.blocked for p in proposals}
        self.assertEqual(by["MNQZ2026"], [])
        self.assertEqual(by["MGCZ2026"], parsed.blocks["MGCZ2026"])

    def test_a_date_with_no_year_blocks_that_contract(self):
        rows = [row("MGCZ2026", "Buy", 1, 4100, "2 Dec 10:00:00", 1), row("MGCZ2026", "Sell", 1, 4104, "Dec 2 10:10:00", 2)]
        proposals, parsed = proposed(rows)
        self.assertEqual([f.at for f in parsed.fills], [datetime(2026, 12, 2, 10, 0), datetime(2026, 12, 2, 10, 10)])
        self.assertEqual(parsed.blocks, {"MGCZ2026": ["A MGCZ2026 fill shows a date with no year, so its day isn't known"]})
        self.assertEqual(proposals[0].blocked, parsed.blocks["MGCZ2026"])
        self.assertEqual(sum("date with no year" in p for p in parsed.problems), 2)

    def test_a_yearless_date_is_never_put_in_the_future(self):
        today = datetime(2026, 1, 2).date()
        self.assertEqual(fs.parse_time_text("31 Dec 10:00:00", today, False),
                         (datetime(2025, 12, 31, 10, 0), True, fs.NO_YEAR))
        self.assertEqual(fs.parse_time_text("10:00:00", today, False), (datetime(2026, 1, 2, 10, 0), True, fs.NO_DATE))
        self.assertEqual(fs.parse_time_text("2 Jan 10:00:00", today, False),
                         (datetime(2026, 1, 2, 10, 0), True, fs.NO_YEAR))

    def test_text_that_is_not_a_date_is_an_unreadable_time_not_today(self):
        today = datetime(2026, 12, 3).date()
        for text in ("Yesterday 10:00:00", "2 Dec '26 10:00:00", "02/12 10:00:00", "Tue 10:00:00", "31 Feb 10:00:00"):
            with self.subTest(text=text):
                self.assertIsNone(fs.parse_time_text(text, today, False))
        parsed = read([row("MGCZ2026", "Buy", 1, 4100, "Yesterday 10:00:00", 1)])
        self.assertEqual(parsed.fills, [])
        self.assertIn("couldn't read the time", parsed.problems[0])

    def test_a_fill_in_the_future_blocks_that_contract(self):
        rows = [row("MGCZ2026", "Buy", 1, 4100, "2026-12-03 15:00:00", 1),
                row("MGCZ2026", "Sell", 1, 4104, "2026-12-03 16:30:00", 2)]   # the screenshot was at 16:00:00
        proposals, parsed = proposed(rows)   # half an hour: the smallest step a wrong time zone can be out by
        self.assertEqual(len(parsed.blocks["MGCZ2026"]), 1)
        self.assertIn("dated in the future (3 Dec 2026, 4:30 pm)", parsed.blocks["MGCZ2026"][0])
        self.assertEqual(proposals[0].blocked, parsed.blocks["MGCZ2026"])
        self.assertEqual(sum("dated in the future" in p for p in parsed.problems), 1)

    def test_a_few_minutes_of_clock_difference_is_not_the_future(self):
        rows = [row("MGCZ2026", "Buy", 1, 4100, "2026-12-03 15:00:00", 1),
                row("MGCZ2026", "Sell", 1, 4104, "2026-12-03 16:04:59", 2)]
        self.assertEqual(self.blocked(rows), [[]])

    def test_a_pc_clock_six_minutes_slow_does_not_block_the_trade_you_just_closed(self):
        # The fill times are the broker's, the moment of the screenshot is this PC's clock: exit 16:06:10, read "16:00".
        rows = [row("MGCZ2026", "Buy", 1, 4100, "2026-12-03 15:00:00", 1),
                row("MGCZ2026", "Sell", 1, 4104, "2026-12-03 16:06:10", 2)]
        proposals, parsed = proposed(rows)
        self.assertEqual((parsed.blocks, parsed.problems), ({}, []))
        self.assertIs(fs.latest_position(proposals)[0], proposals[0])
        rows[1] = row("MGCZ2026", "Sell", 1, 4104, "2026-12-03 16:19:59", 2)
        self.assertEqual(self.blocked(rows), [[]])
        rows[1] = row("MGCZ2026", "Sell", 1, 4104, "2026-12-03 16:20:01", 2)
        self.assertEqual(len(self.blocked(rows)[0]), 1)

    def test_a_row_that_could_not_be_read_blocks_its_contract_only(self):
        rows = THREE_CLOSED + [row("MGCZ2026", "Sell", "two", 4120, "12:00:00", 107),
                               row("MNQZ2026", "Buy", 1, "29,800.00", "13:00:00", 3),
                               row("MNQZ2026", "Sell", 1, "29,810.00", "13:10:00", 4)]
        proposals, parsed = proposed(rows)
        gold = "A MGCZ2026 row couldn't be read, so a fill may be missing from these trades"
        self.assertEqual(parsed.blocks, {"MGCZ2026": [gold]})
        self.assertEqual([p.blocked for p in proposals], [[gold], [gold], [gold], []])
        self.assertEqual(len(parsed.problems), 1)
        self.assertIn("Row 7", parsed.problems[0])
        self.assertIn("couldn't read the quantity", parsed.problems[0])
        self.assertIs(fs.latest_position(proposals)[0], proposals[3])

    def test_a_row_with_no_symbol_blocks_every_contract(self):
        rows = ONE_TRADE + [row("", "Sell", 1, 4120, "12:00:00", 107)]
        proposals, parsed = proposed(rows)
        self.assertEqual(list(parsed.blocks), [""])
        self.assertEqual(proposals[0].blocked, parsed.blocks[""])
        self.assertIn("couldn't read the symbol", parsed.problems[0])

    def test_zero_quantity_says_it_must_be_above_zero(self):
        # `not 0.0` is true: this used to say "couldn't read the quantity"
        parsed = read(ONE_TRADE + [row("MGCZ2026", "Buy", 0, 4100, "12:00:00", 9)])
        self.assertEqual(len(parsed.fills), 2)
        (problem,) = parsed.problems
        self.assertIn("the quantity must be above zero", problem)
        self.assertNotIn("couldn't read", problem)
        self.assertIn("MGCZ2026", parsed.blocks)

    def test_zero_or_negative_price_and_quantity(self):
        for qty, price, words in ((1, 0, "the price must be above zero"), (-1, 4100, "the quantity must be above zero"),
                                  (0, 0, "the quantity and price must be above zero")):
            with self.subTest(qty=qty, price=price):
                parsed = read([row("MGCZ2026", "Buy", qty, price, "12:00:00", 9)])
                self.assertEqual(parsed.fills, [])
                self.assertIn(words, parsed.problems[0])

    def test_rows_that_are_not_rows_are_counted_and_block(self):
        proposals, parsed = proposed(ONE_TRADE + ["junk", None, 5])
        self.assertEqual(len(parsed.fills), 2)
        (problem,) = parsed.problems
        self.assertIn("3 rows didn't arrive as table rows", problem)
        self.assertEqual(parsed.blocks, {"": [problem]})
        self.assertEqual(proposals[0].blocked, [problem])

    def test_rows_past_the_limit_are_said_and_block(self):
        filler = [row("MGCZ2026", "Buy", 1, 4100, "08:00:00", 1000 + i) for i in range(fs.MAX_FILLS - 2)]
        rows = ONE_TRADE + filler + [row("MGCZ2026", "Sell", 5, 4100, "12:00:00", 5000)] * 3
        parsed = read(rows)
        self.assertEqual(len(parsed.fills), fs.MAX_FILLS)
        self.assertIn(f"There were {fs.MAX_FILLS + 3:,} rows; only the first {fs.MAX_FILLS:,} were read",
                      parsed.problems[0])
        self.assertEqual(parsed.blocks[""], [parsed.problems[0]])

    def test_order_rows_that_cannot_be_used_are_counted_not_blocking(self):
        orders = [order("MGCZ2026", "Sell", "Stop", "10:00:00", "Cancelled", 3, stop="4,095.0"),
                  order("MGCZ2026", "", "Stop", "10:00:00", "Cancelled", 4, stop="4,095.0"),
                  order("", "Sell", "Stop", "10:00:00", "Cancelled", 5, stop="4,095.0"),
                  "junk",
                  order("MGCZ2026", "Sell", "Limit", "10:00:00", "Working", 6, limit="4,120.0") | {"time": ""},
                  order("MGCZ2026", "Sell", "Limit", "10:00:00", "Working", 7, limit="4,120.0") | {"time": "later"},
                  order("MGCZ2026", "", "Stop", "10:00:00", "Rejected", 8, stop="4,095.0")]
        parsed = read(ONE_TRADE, orders=orders)
        self.assertEqual([o.order_id for o in parsed.orders], ["3", "6", "7"])
        self.assertEqual([o.at for o in parsed.orders], [datetime(2026, 12, 3, 10, 0), None, None])
        self.assertEqual(len(parsed.problems), 2)
        self.assertIn("3 order rows had no readable buy/sell or symbol", parsed.problems[0])
        self.assertIn("2 order rows had no readable time", parsed.problems[1])
        self.assertEqual(parsed.blocks, {})

    def test_no_orders_table_is_none_not_empty(self):
        self.assertIsNone(read(ONE_TRADE).orders)
        self.assertEqual(read(ONE_TRADE, orders=[]).orders, [])


# ---- stop loss / take profit / risk ---------------------------------------------------------------------------

class OrdersAndRisk(unittest.TestCase):
    BRACKET = [order("MGCZ2026", "Buy", "Market", "10:00:00", "Filled", 1),
               order("MGCZ2026", "Sell", "Stop", "10:30:01", "Cancelled", 3, stop="4,095.0"),
               order("MGCZ2026", "Sell", "Limit", "10:30:00", "Filled", 2, limit="4,110.0")]

    def planned(self, orders, rows=ONE_TRADE):
        parsed = read(rows, orders=orders)
        trips = fs.round_trips(parsed.fills)
        return [(got.found, got.blank) for got in (fs.order_prices(t, trips, parsed.orders) for t in trips)]

    def test_a_plain_bracket(self):
        ((found, blank),) = self.planned(self.BRACKET)
        self.assertEqual({name: price for name, (price, _how) in found.items()},
                         {"stop_price": 4095.0, "target_price": 4110.0})
        self.assertEqual(blank, {})

    def test_the_take_profit_and_stop_loss_columns_of_the_entry_order(self):
        orders = [order("MGCZ2026", "Buy", "Market", "10:00:00", "Filled", 1, tp="4,112.0", sl="4,094.0")]
        ((found, _blank),) = self.planned(orders)
        self.assertEqual({name: price for name, (price, _how) in found.items()},
                         {"stop_price": 4094.0, "target_price": 4112.0})

    def test_two_stop_prices_are_left_blank(self):
        orders = self.BRACKET + [order("MGCZ2026", "Sell", "Stop", "10:20:00", "Cancelled", 4, stop="4,097.0")]
        ((found, blank),) = self.planned(orders)
        self.assertNotIn("stop_price", found)
        self.assertIn("2 stop prices", blank["stop_price"])

    def test_orders_of_another_contract_month_are_not_this_positions(self):
        rows = [row("MGCZ2026", "Buy", 2, 4100, "10:00:00", 1), row("MGCZ2026", "Sell", 2, 4110, "10:30:00", 2),
                row("MGCG2027", "Buy", 2, 4130, "10:05:00", 11), row("MGCG2027", "Sell", 2, 4140, "10:25:00", 12)]
        orders = self.BRACKET + [order("MGCG2027", "Sell", "Stop", "10:25:01", "Cancelled", 13, stop="4,090.0")]
        by = dict(zip(("MGCZ2026", "MGCG2027"), self.planned(orders, rows)))
        self.assertEqual(by["MGCZ2026"][0]["stop_price"][0], 4095.0)     # by root alone: two stops, left blank
        self.assertEqual(by["MGCG2027"][0]["stop_price"][0], 4090.0)
        self.assertNotIn("target_price", by["MGCG2027"][0])

    def test_risk_in_dollars(self):
        risk, how = fs.risk_dollars("MGC", 4100.0, 4095.0, 2.0)      # 5.0 / 0.1 = 50 ticks x $1 x 2
        self.assertEqual(risk, 100.0)
        self.assertIn("50 ticks", how)
        self.assertEqual(fs.risk_dollars("MNQ", 29875.25, 29865.25, 1.0)[0], 20.0)   # 40 ticks x $0.50
        for args, why in ((("XYZ", 1.0, 2.0, 1.0), "no tick size"), (("MGC", None, 4095.0, 1.0), "no entry price"),
                          (("MGC", 4100.0, None, 1.0), "no stop loss"), (("MGC", 4100.0, 4095.0, 0), "no contracts"),
                          (("MGC", 4100.0, 4100.0, 1.0), "the stop loss equals the entry")):
            with self.subTest(args=args):
                risk, said = fs.risk_dollars(*args)
                self.assertIsNone(risk)
                self.assertIn(why, said)

    def test_profit_is_before_commissions(self):
        (trip,) = positions([row("MNQZ2026", "Sell", 2, "29,875.25", "10:00:00", 1),
                             row("MNQZ2026", "Buy", 2, "29,865.25", "10:30:00", 2)])
        self.assertEqual(fs.gross_pnl(trip), 40.0)   # 10 points x 2 x $2 a point


# ---- stop loss / take profit: one test per case that used to come out wrong or blank for the wrong reason ---------
# The position in all of them: long 2 MGC at 4,100 (10:00:00), out at 4,110 (10:30:00). MGC: $1 a 0.1 tick.

def stop_order(price, time="10:30:01", status="Cancelled", order_id=3, kind="Stop") -> dict:
    return order("MGCZ2026", "Sell", kind, time, status, order_id, stop=price)


def target_order(price, time="10:30:00", status="Filled", order_id=2) -> dict:
    return order("MGCZ2026", "Sell", "Limit", time, status, order_id, limit=price)


ENTRY_ORDER = order("MGCZ2026", "Buy", "Market", "10:00:00", "Filled", 1)


def plans(orders, rows=ONE_TRADE) -> list[fs.Planned]:
    parsed = read(rows, orders=orders)
    trips = fs.round_trips(parsed.fills)
    return [fs.planned_prices(t, trips, parsed.orders) for t in trips]


def plan(orders, rows=ONE_TRADE) -> tuple[fs.Planned, fs.RoundTrip]:
    parsed = read(rows, orders=orders)
    (trip,) = fs.round_trips(parsed.fills)
    return fs.planned_prices(trip, [trip], parsed.orders), trip


def risk_of(planned: fs.Planned, trip: fs.RoundTrip):
    change, why = fs.risk_change(trip, Trade(), planned)
    return (change.new if change else None), why


class StopLossReading(unittest.TestCase):
    def test_e1_a_single_stop_is_used_and_said_to_be_the_orders_last_price(self):
        # The stop was dragged from 4,095 to 4,099: the table has one row, at 4,099. Nothing here can tell.
        planned, trip = plan([ENTRY_ORDER, stop_order("4,099.0"), target_order("4,110.0")])
        price, how = planned.prices["stop_price"]
        self.assertEqual(price, 4099.0)
        self.assertIn("from your Sell Stop order (cancelled 10:30:01 am)", how)
        self.assertIn("last price", how)
        self.assertIn("if you moved the stop after the entry, this is where it ended", how)
        self.assertEqual(risk_of(planned, trip), (20.0, ""))          # 1.0 / 0.1 = 10 ticks x $1 x 2
        self.assertEqual(planned.prices["target_price"][0], 4110.0)
        self.assertNotIn("last price", planned.prices["target_price"][1])

    def test_e2_a_stop_at_break_even_or_in_profit_is_left_blank_and_flagged(self):
        for price in ("4,100.0", "4,104.0"):
            with self.subTest(stop=price):
                planned, trip = plan([ENTRY_ORDER, stop_order(price), target_order("4,110.0")])
                self.assertNotIn("stop_price", planned.prices)
                why = planned.blank["stop_price"]
                shown = price[:-2].replace(",", "")
                self.assertIn(f"the stop order at {shown} is on the wrong side of the entry 4100", why)
                self.assertIn("moved to break-even", why)
                self.assertEqual(planned.moved, {"stop_price"})
                self.assertEqual(risk_of(planned, trip), (None, "no stop loss"))

    def test_e2_a_moved_stop_is_not_taken_from_the_chart_picture_either(self):
        # the red label on the picture is where the stop is now
        shot = recovery.screenshot_reading({"stop": [4100.0], "target": [4110.0]}, {})
        for orders in ([ENTRY_ORDER, stop_order("4,100.0"), target_order("4,110.0")],
                       [ENTRY_ORDER, target_order("4,110.0")]):     # (no stop order at all: at the entry is no stop either)
            planned, trip = plan(orders)
            fs.recover(planned, trip, None, [lambda: shot])
            self.assertNotIn("stop_price", planned.prices)
            self.assertEqual(planned.readings, [])
            self.assertIn("; and 4100 is ", planned.blank["stop_price"])
            self.assertEqual(risk_of(planned, trip), (None, "no stop loss"))

    def test_e3_two_take_profits_the_furthest_from_the_entry_is_the_take_profit(self):
        orders = [ENTRY_ORDER, stop_order("4,095.0"), target_order("4,110.0"),
                  target_order("4,105.0", "10:30:01", "Cancelled", 4)]
        planned, _trip = plan(orders)
        price, how = planned.prices["target_price"]
        self.assertEqual(price, 4110.0)
        self.assertIn("the furthest from the entry of your 2 take profit orders", how)
        self.assertEqual(planned.notes, ["This position had 2 take profit orders. The furthest from the entry, 4110, "
                                         "is used as the Take profit; the other was at 4105 (in Partials)."])
        self.assertNotIn("target_price", planned.blank)

    def test_e3_three_take_profits_of_a_short(self):
        rows = [row("MGCZ2026", "Sell", 3, 4100, "10:00:00", 1), row("MGCZ2026", "Buy", 3, 4090, "10:30:00", 2)]
        buy_limit = lambda price, oid: order("MGCZ2026", "Buy", "Limit", "10:30:00", "Filled", oid, limit=price)
        planned, _trip = plan([buy_limit("4,080.0", 5), buy_limit("4,094.0", 6), buy_limit("4,090.0", 7)], rows)
        self.assertEqual(planned.prices["target_price"][0], 4080.0)
        self.assertIn("the others were at 4094 and 4090 (in Partials)", planned.notes[0])

    def test_e4_a_stop_placed_again_at_another_price_is_left_blank_with_the_prices_in_time_order(self):
        orders = [ENTRY_ORDER, stop_order("4,097.0", "10:30:01", order_id=4), stop_order("4,095.0", "10:20:00"),
                  target_order("4,110.0")]
        planned, trip = plan(orders)
        self.assertNotIn("stop_price", planned.prices)
        why = planned.blank["stop_price"]
        self.assertIn("this position had 2 stop prices — 4095 (10:20:00 am), then 4097 (10:30:01 am)", why)
        self.assertIn("moved or placed again", why)
        self.assertIn("type it in", why)
        self.assertEqual(planned.moved, {"stop_price"})
        self.assertEqual(risk_of(planned, trip), (None, "no stop loss"))
        self.assertEqual(planned.prices["target_price"][0], 4110.0)   # the take profit is not held back by it

    def test_e4_one_real_stop_and_one_at_break_even_are_two_stop_prices_too(self):
        orders = [ENTRY_ORDER, stop_order("4,095.0", "10:10:00"), stop_order("4,100.0", "10:30:01", order_id=4)]
        planned, _trip = plan(orders)
        self.assertNotIn("stop_price", planned.prices)
        self.assertIn("4095 (10:10:00 am), then 4100 (10:30:01 am)", planned.blank["stop_price"])

    def test_e4_the_same_stop_price_on_two_orders_is_one_stop(self):
        orders = [ENTRY_ORDER, stop_order("4,095.0", "10:10:00"), stop_order("4,095.0", "10:30:01", order_id=4)]
        planned, _trip = plan(orders)
        self.assertEqual(planned.prices["stop_price"][0], 4095.0)

    def test_e5_the_other_half_of_the_bracket_cancelled_late_is_still_this_positions(self):
        for late, time in ((45, "10:30:45"), (120, "10:32:00")):
            with self.subTest(seconds_after_exit=late):
                planned, _trip = plan([ENTRY_ORDER, stop_order("4,095.0", time), target_order("4,110.0")])
                self.assertEqual(planned.prices["stop_price"][0], 4095.0)

    def test_e5_past_two_minutes_it_says_when_the_order_was_not_that_there_is_none(self):
        planned, _trip = plan([ENTRY_ORDER, stop_order("4,095.0", "10:32:15"), target_order("4,110.0")])
        self.assertNotIn("stop_price", planned.prices)
        why = planned.blank["stop_price"]
        self.assertIn("the Sell Stop order at 4095 shows 10:32:15 am, 2 min 15 s after this position's exit", why)
        self.assertIn("so it wasn't used", why)
        self.assertNotIn("open Orders → All", why)
        self.assertNotIn("stop_price", planned.moved)

    def test_e5_the_window_stops_at_the_next_position_in_that_contract(self):
        # the next trade is entered 40 s after the exit: an order from then on is the next trade's, not this one's
        rows = ONE_TRADE + [row("MGCZ2026", "Buy", 1, 4111, "10:30:40", 5), row("MGCZ2026", "Sell", 1, 4115, "10:50:00", 6)]
        orders = [ENTRY_ORDER, stop_order("4,095.0", "10:30:20"), stop_order("4,106.0", "10:30:41", order_id=7)]
        first, second = plans(orders, rows)
        self.assertEqual(first.prices["stop_price"][0], 4095.0)
        self.assertEqual(second.prices["stop_price"][0], 4106.0)

    def test_e5_no_order_time_is_ever_in_two_positions_windows(self):
        base = datetime(2026, 12, 3, 10, 30)
        for gap in (0, 1, 3, 7, 10, 11, 40, 119, 121, 126, 300):
            rows = ONE_TRADE + [row("MGCZ2026", "Buy", 1, 4111, f"{base + timedelta(seconds=gap):%H:%M:%S}", 5),
                                row("MGCZ2026", "Sell", 1, 4115, "10:50:00", 6)]
            trips = positions(rows)
            self.assertEqual(len(trips), 2)
            first, second = (fs._order_window(t, trips) for t in trips)
            with self.subTest(gap=gap):
                both = [s for s in range(-10, 320) if fs._in_window(base + timedelta(seconds=s), first)
                        and fs._in_window(base + timedelta(seconds=s), second)]
                self.assertEqual(both, [])
                self.assertLess(first[1], second[0])
                self.assertLessEqual(first[1], base + timedelta(seconds=120))

    def test_e6_a_stop_whose_time_is_from_before_the_entry_says_so(self):
        # a stop placed with a resting entry order shows the time it was placed
        planned, _trip = plan([ENTRY_ORDER, stop_order("4,095.0", "09:50:00", "Working"), target_order("4,110.0")])
        self.assertNotIn("stop_price", planned.prices)
        self.assertIn("the Sell Stop order at 4095 shows 9:50:00 am, 10 min before this position's entry",
                      planned.blank["stop_price"])

    def test_e6_a_few_seconds_before_the_entry_is_still_this_positions(self):
        planned, _trip = plan([ENTRY_ORDER, stop_order("4,095.0", "09:59:56", "Working")])
        self.assertEqual(planned.prices["stop_price"][0], 4095.0)

    def test_e7_a_stop_whose_time_could_not_be_read_says_so(self):
        untimed = stop_order("4,095.0") | {"time": "a moment ago"}
        parsed = read(ONE_TRADE, orders=[ENTRY_ORDER, untimed, target_order("4,110.0")])
        (trip,) = fs.round_trips(parsed.fills)
        planned = fs.planned_prices(trip, [trip], parsed.orders)
        self.assertNotIn("stop_price", planned.prices)
        why = planned.blank["stop_price"]
        self.assertIn("the time of the Sell Stop order at 4095 couldn't be read, so it can't be tied to this "
                      "position", why)
        self.assertNotIn("open Orders → All", why)
        self.assertTrue(any("1 order row had no readable time" in p for p in parsed.problems), parsed.problems)

    def test_no_stop_order_at_all_keeps_the_hint_to_open_orders_all(self):
        planned, trip = plan([ENTRY_ORDER, target_order("4,110.0")])
        self.assertEqual(planned.blank["stop_price"], "no stop loss order for this position in the Orders table "
                                                      "(open Orders → All so cancelled ones are listed too)")
        self.assertEqual(risk_of(planned, trip), (None, "no stop loss"))

    def test_another_positions_stop_is_not_reported_as_this_ones(self):
        # the second trade had no stop; the first one's stop is inside the first one's own time
        rows = ONE_TRADE + [row("MGCZ2026", "Buy", 1, 4111, "11:00:00", 5), row("MGCZ2026", "Sell", 1, 4115, "11:20:00", 6)]
        _first, second = plans([ENTRY_ORDER, stop_order("4,095.0")], rows)
        self.assertIn("open Orders → All", second.blank["stop_price"])
        self.assertNotIn("4095", second.blank["stop_price"])

    def test_a_stop_between_the_entries_was_not_there_from_the_start(self):
        # in at 4,100, added at 4,080 (average 4,085): a stop at 4,090 would have filled on the way down to 4,080
        rows = [row("MGCZ2026", "Buy", 1, 4100, "10:00:00", 1), row("MGCZ2026", "Buy", 3, 4080, "10:05:00", 2),
                row("MGCZ2026", "Sell", 4, 4095, "10:30:00", 3)]
        planned, trip = plan([stop_order("4,090.0", order_id=9)], rows)
        self.assertEqual(trip.entry_price, 4085.0)
        self.assertIn("4090 is between your entry prices", planned.blank["stop_price"])
        # one below both is judged by the entries, not by the average; one above the first entry is not the stop the trade was entered with
        planned, _trip = plan([stop_order("4,101.0", order_id=9)], rows)
        self.assertIn("wrong side of the entry 4100", planned.blank["stop_price"])

    def test_an_order_with_no_contract_month_is_matched_by_its_market(self):
        orders = [order("MGC1!", "Sell", "Stop", "10:30:01", "Cancelled", 3, stop="4,095.0"),
                  order("MNQZ2026", "Sell", "Stop", "10:30:01", "Cancelled", 4, stop="4,000.0")]
        planned, _trip = plan(orders)
        self.assertEqual(planned.prices["stop_price"][0], 4095.0)

    def test_no_orders_table_sent(self):
        (trip,) = positions(ONE_TRADE)
        planned = fs.planned_prices(trip, [trip], None)
        self.assertEqual(planned.prices, {})
        self.assertEqual(set(planned.blank.values()), {fs.NO_ORDERS_SENT})

    def test_a_stop_you_typed_is_still_kept_over_a_tighter_one(self):
        planned, _trip = plan([ENTRY_ORDER, stop_order("4,099.0")])
        mine = Trade(entry_price=4100.0, stop_price=4095.0)
        self.assertEqual([c.field for c in fs.price_changes(planned, mine)], [])
        self.assertIn("Your stop loss 4095 is kept", fs.kept_stop_note(planned, mine))
        self.assertEqual(fs.planned_stop(planned, mine), 4095.0)


SCALED = [row("MGCZ2026", "Buy", 1, 4100, "10:00:00", 1), row("MGCZ2026", "Buy", 1, 4100, "10:01:00", 2),
          row("MGCZ2026", "Sell", 1, 4105, "10:02:00", 3), row("MGCZ2026", "Buy", 1, 4100, "10:03:00", 4),
          row("MGCZ2026", "Sell", 2, 4110, "10:30:00", 5)]


class SameRulesAsTheImport(unittest.TestCase):
    """The same trade must get the same stop loss, contracts and risk whichever way it is read."""

    def test_a_trailing_stop_is_never_the_planned_stop(self):
        shot = recovery.screenshot_reading({"stop": [4097.0]}, {})
        for kind in ("Trailing Stop", "Trailing Stop Loss"):
            planned, trip = plan([ENTRY_ORDER, stop_order("4,097.0", kind=kind)])
            fs.recover(planned, trip, None, [lambda: shot])
            self.assertNotIn("stop_price", planned.prices)          # nor from the picture, which shows where it is now
            self.assertEqual(planned.readings, [])
            self.assertIn("a trailing stop protected this trade: the Orders table only shows where it ended (4097), not "
                          "where it started", planned.blank["stop_price"])
            self.assertEqual(risk_of(planned, trip), (None, "no stop loss"))

    def test_a_trailing_stop_beside_a_plain_one(self):
        planned, _trip = plan([ENTRY_ORDER, stop_order("4,095.0"), stop_order("", order_id=4, kind="Trailing Stop")])
        self.assertIn("a trailing stop", planned.blank["stop_price"])

    def test_closed_past_the_stop_it_was_not_in_place_all_along(self):
        rows = [row("MGCZ2026", "Buy", 2, 4100, "10:00:00", 1), row("MGCZ2026", "Sell", 2, 4090, "10:30:00", 2)]
        planned, _trip = plan([ENTRY_ORDER, stop_order("4,095.0")], rows=rows)
        self.assertNotIn("stop_price", planned.prices)
        self.assertEqual(planned.blank["stop_price"], "the position was closed at 4090, past the stop at 4095, so that "
                                                      "stop wasn't in place for the whole trade")
        for orders in ([stop_order("4,095.0", "10:30:00", "Filled", 2)],             # the stop itself, with slippage
                       [stop_order("4,095.0", "10:30:00", "Filled", "")],            # no number to tell it by
                       [stop_order("4,095.0", kind="Stop Limit")]):                  # can be jumped over
            planned, _trip = plan([ENTRY_ORDER] + orders, rows=rows)
            self.assertEqual(planned.prices["stop_price"][0], 4095.0)

    def test_contracts_is_the_biggest_position_held_and_risk_is_left_blank_when_scaled_in_and_out(self):
        planned, trip = plan([ENTRY_ORDER, stop_order("4,095.0")], rows=SCALED)
        self.assertEqual((trip.contracts, trip.traded, trip.complete), (2.0, 3.0, True))
        self.assertEqual(fs.gross_pnl(trip), 250.0)                 # 5 + 10 + 10 points x $10: every contract counts
        self.assertEqual(planned.prices["stop_price"][0], 4095.0)
        risk, why = risk_of(planned, trip)
        self.assertIsNone(risk)
        self.assertIn("scaled in and out", why)
        # both halves of a reversal, each by its own size
        back = [row("MGCZ2026", "Buy", 1, 4100, "10:00:00", 1), row("MGCZ2026", "Sell", 4, 4110, "10:10:00", 2),
                row("MGCZ2026", "Buy", 3, 4105, "10:20:00", 3)]
        self.assertEqual([t.contracts for t in positions(back)], [1.0, 3.0])

    def test_a_stop_for_only_part_of_the_position_gives_no_risk(self):
        # A stop order whose quantity can't be read leaves it blank too.
        for qty, want, said in (("1", None, "the stop order covered 1 of 2 contracts"),
                                ("0/1", None, "the stop order covered 1 of 2 contracts"), ("2", 100.0, ""),
                                ("0/2", 100.0, ""), ("", None, "the stop order’s quantity couldn’t be read")):
            with self.subTest(qty=qty):
                planned, trip = plan([ENTRY_ORDER, stop_order("4,095.0") | {"qty": qty}])
                risk, why = risk_of(planned, trip)
                self.assertEqual(risk, want)
                self.assertIn(said, why)
        planned, trip = plan([ENTRY_ORDER, stop_order("4,095.0") | {"qty": "1"}])
        mine = Trade(entry_price=4100.0, stop_price=4090.0)         # a stop of your own covers the whole position
        planned.prices.pop("stop_price")
        self.assertEqual(fs.risk_change(trip, mine, planned)[0].new, 200.0)

    def test_an_index_is_not_a_futures_contract(self):
        for symbol in ("HK50", "UK100", "DAX40"):
            (trip,) = positions([row(symbol, "Buy", 1, 100, "10:00:00", 1), row(symbol, "Sell", 1, 101, "10:30:00", 2)])
            self.assertEqual((trip.root, trip.contract, fs.journal_root(symbol)), (symbol, symbol, symbol))
        for symbol, root in (("MNQZ6", "MNQ"), ("CME_MINI:MNQZ2026", "MNQ"), ("MNQ1!", "MNQ"), ("6EZ6", "6E"),
                             ("FDAXZ2026", "FDAX")):
            self.assertEqual(fs.symbol_root(symbol, 2026), root)
        self.assertEqual(fs.symbol_root("FDAXZ18", 2018), "FDAX")   # an old trade's, by the year it was traded in


# ---- order numbers: a fill is the same fill whatever key it was stored under -----------------------------------------

def stored(trade_id, key, root="MGC", side="buy", at="2026-12-03 10:00:00"):
    """A fill already on a journal trade, the way fill_review.journal_links hands it over."""
    return SimpleNamespace(trade_id=trade_id, key=key, root=root, side=side,
                           at=datetime.fromisoformat(at) if at else None)


LONG_IDS = [row("MGCZ2026", "Buy", 2, 4100, "10:00:00", 7000000001), row("MGCZ2026", "Sell", 2, 4110, "10:30:00", 7000000002)]
CSV_LINKS = {"7000000001": [stored(8, "csv:tradovate:fill:9001"), stored(8, "csv:tradovate:fill:9002")],
             "7000000002": [stored(8, "csv:tradovate:fill:9003", side="sell", at="2026-12-03 10:30:00")]}


class OrderNumbers(unittest.TestCase):
    def owner(self, links, rows=LONG_IDS, which=0):
        return fs.order_owner(read(rows).fills[which], links)

    def test_f_a_trade_imported_from_a_csv_file_is_already_in_the_journal(self):
        (p,), _ = proposed(LONG_IDS, [trade(8, "10:00")], {}, CSV_LINKS)
        self.assertEqual((p.status, p.trade_id, p.linked, p.candidates), (fs.IN_JOURNAL, 8, 8, [8]))
        self.assertEqual(fs.latest_position([p]), (None, ""))
        # by keys alone (no order numbers handed over) it is only ever asked about, as before
        (p,), _ = proposed(LONG_IDS, [trade(8, "10:00")], {"csv:tradovate:fill:9001": 8})
        self.assertNotEqual(p.status, fs.IN_JOURNAL)

    def test_f2_whatever_time_the_imported_trade_was_saved_with(self):
        # a time-zone slip in the file: the trade and its stored fills are 16 hours out. It used to be set to create.
        links = {"7000000001": [stored(8, "csv:tradovate:fill:9001", at="2026-12-04 02:00:00")],
                 "7000000002": [stored(8, "csv:tradovate:fill:9003", side="sell", at="2026-12-04 02:30:00")]}
        (p,), _ = proposed(LONG_IDS, [trade(8, "02:00", day="2026-12-04")], {}, links)
        self.assertEqual((p.status, p.trade_id), (fs.IN_JOURNAL, 8))

    def test_f3_and_when_it_was_saved_under_the_full_size_symbol(self):
        links = {k: [stored(8, s.key, "GC", s.side, f"{s.at:%Y-%m-%d %H:%M:%S}") for s in v]
                 for k, v in CSV_LINKS.items()}
        (p,), _ = proposed(LONG_IDS, [trade(8, "10:00", symbol="GOLD")], {}, links)
        self.assertEqual((p.status, p.trade_id), (fs.IN_JOURNAL, 8))

    def test_a_position_partly_on_a_trade_can_only_go_to_that_trade(self):
        links = {"7000000001": CSV_LINKS["7000000001"]}     # the exit isn't on it (imported while still open)
        (p,), _ = proposed(LONG_IDS, [trade(8, "13:00"), trade(9, "10:00")], {}, links)
        self.assertEqual((p.status, p.trade_id, p.linked, p.candidates), (fs.CLEAR, 8, 8, [8]))
        fs.validate([p])
        self.assertEqual(fs.latest_position([p]), (None, ""))

    def test_the_number_alone_proves_nothing(self):
        self.assertEqual(self.owner(CSV_LINKS), 8)
        for name, link in (("another market", stored(8, "csv:x", root="MNQ")),
                           ("the other side", stored(8, "csv:x", side="sell")),
                           ("no market stored", stored(8, "csv:x", root="")),
                           ("the other half of a reversal", stored(8, "MGC|buy|2|4100|order:7000000001#1/open"))):
            with self.subTest(case=name):
                self.assertIsNone(self.owner({"7000000001": [link]}))
        self.assertEqual(self.owner({"7000000001": [stored(8, "csv:x", root="GC")]}), 8)   # micro / full size
        self.assertIsNone(fs.order_owner(read([row("MGCZ2026", "Buy", 2, 4100, "10:00:00")]).fills[0], CSV_LINKS))

    def test_a_long_broker_number_counts_across_a_time_zone_slip_but_not_across_days(self):
        at = lambda text: {"7000000001": [stored(8, "csv:x", at=text)]}
        self.assertEqual(self.owner(at("2026-12-04 02:00:00")), 8)       # 16 hours
        self.assertEqual(self.owner(at("2026-12-02 08:00:00")), 8)       # 26 hours
        self.assertIsNone(self.owner(at("2026-12-04 12:00:01")))         # a second past 26 hours
        self.assertEqual(self.owner(at("")), 8)                          # no stored time: the long number is enough

    def test_a_short_number_only_counts_close_in_time(self):
        short = [row("MGCZ2026", "Buy", 2, 4100, "10:00:00", 1)]
        at = lambda text: {"1": [stored(8, "MGC|buy|2|4100|order:1#1", at=text)]}
        self.assertEqual(self.owner(at("2026-12-03 10:09:59"), short), 8)
        self.assertIsNone(self.owner(at("2026-12-03 10:10:01"), short))
        self.assertIsNone(self.owner(at("2026-12-02 10:00:00"), short))   # the numbers started at 1 again
        self.assertIsNone(self.owner(at(""), short))

    def test_h_an_order_first_seen_partly_filled_is_the_same_fill_when_complete(self):
        # stored when 1 of 2 had filled at 4,100; the table now shows 2 filled at an average of 4,100.5
        rows = [row("MGCZ2026", "Buy", 2, "4,100.5", "10:00:20", 7000000001), LONG_IDS[1]]
        in_journal = {"MGC|buy|1|4100|order:7000000001#1": 8}
        links = {"7000000001": [stored(8, "MGC|buy|1|4100|order:7000000001#1")]}
        self.assertEqual(read(rows).fills[0].key, "MGC|buy|2|4100.5|order:7000000001#1")   # a different key...
        (p,), _ = proposed(rows, [trade(8, "10:00")], in_journal, links)
        self.assertEqual((p.status, p.trade_id, p.linked), (fs.CLEAR, 8, 8))                # ...the same trade
        links["7000000002"] = [stored(8, "MGC|sell|2|4110|order:7000000002#1", side="sell", at="2026-12-03 10:30:00")]
        (p,), _ = proposed(rows, [trade(8, "10:00")], in_journal, links)
        self.assertEqual((p.status, p.trade_id), (fs.IN_JOURNAL, 8))


# ---- the last safety net before "Create a new trade": a journal trade that looks like this very position ----------

class ProbableDuplicate(unittest.TestCase):
    """ONE_TRADE is long 2 MGC at 4,100 on 3 Dec. None of these journal trades has any fills linked."""

    def twin(self, *trades, rows=ONE_TRADE):
        (p,), _ = proposed(rows, list(trades))
        return p

    def test_a_trade_typed_by_hand_hours_away_is_asked_about_not_created_again(self):
        p = self.twin(trade(8, "14:30", entry_price=4100.0, stop_price=4095.0, contracts=2.0))
        self.assertEqual((p.status, p.twin, p.trade_id, p.candidates[0]), (fs.CONFIRM, 8, None, 8))
        self.assertEqual(len(p.reasons), 1)
        self.assertIn("Looks like the trade of 3 Dec 2026, 2:30 pm already in your journal", p.reasons[0])
        self.assertIn("choose “Create a new trade” only if this really is another one", p.reasons[0])
        fs.validate([p])
        self.assertEqual(fs.latest_position([p]), (None, ""))
        self.assertEqual((p.blocked, p.linked), ([], None))     # creating is still possible, by choice

    def test_a_trade_dated_the_day_before_or_after(self):
        for day in ("2026-12-02", "2026-12-04"):
            with self.subTest(day=day):
                p = self.twin(trade(8, "23:10", day=day, entry_price=4100.0, contracts=2.0))
                self.assertEqual((p.status, p.twin), (fs.CONFIRM, 8))
        for day in ("2026-12-01", "2026-12-05"):
            with self.subTest(day=day):
                p = self.twin(trade(8, "23:10", day=day, entry_price=4100.0, contracts=2.0))
                self.assertEqual((p.status, p.twin), (fs.UNMATCHED, None))

    def test_a_typed_trade_with_no_time_and_no_contracts(self):
        p = self.twin(trade(8, "", day="2026-12-02", entry_price=4100.0))
        self.assertEqual((p.status, p.twin), (fs.CONFIRM, 8))
        self.assertIn("the trade of 2 Dec 2026 already", p.reasons[0])

    def test_the_other_contract_size_counts_as_the_same_market(self):
        p = self.twin(trade(8, "14:30", symbol="GOLD", entry_price=4100.0, contracts=2.0))
        self.assertEqual((p.status, p.twin), (fs.CONFIRM, 8))

    def test_within_one_tick_of_the_entry_price(self):
        for price, expect in ((4100.1, 8), (4099.9, 8), (4100.2, None), (4099.8, None)):
            with self.subTest(price=price):
                self.assertEqual(self.twin(trade(8, "14:30", entry_price=price, contracts=2.0)).twin, expect)

    def test_a_contract_with_no_tick_size_needs_the_exact_price(self):
        rows = [row("XYZZ2026", "Buy", 1, 50, "10:00:00", 1), row("XYZZ2026", "Sell", 1, 51, "10:30:00", 2)]
        self.assertEqual(self.twin(trade(8, "14:30", symbol="XYZ", entry_price=50.0), rows=rows).twin, 8)
        self.assertIsNone(self.twin(trade(8, "14:30", symbol="XYZ", entry_price=50.01), rows=rows).twin)

    def test_what_is_not_a_twin(self):
        for name, t in (("another market", trade(8, "14:30", symbol="Micro E-mini NASDAQ (MNQ)", entry_price=4100.0)),
                        ("a short", trade(8, "14:30", entry_price=4100.0, stop_price=4105.0, contracts=2.0)),
                        ("another size", trade(8, "14:30", entry_price=4100.0, contracts=1.0)),
                        ("no entry price", trade(8, "14:30", contracts=2.0))):
            with self.subTest(case=name):
                p = self.twin(t)
                self.assertIsNone(p.twin)
                self.assertEqual(p.status, fs.UNMATCHED)

    def test_the_nearest_day_then_the_nearest_price_wins(self):
        p = self.twin(trade(7, "14:30", day="2026-12-02", entry_price=4100.0), trade(8, "15:00", entry_price=4100.1),
                      trade(9, "16:00", entry_price=4100.0))
        self.assertEqual((p.twin, p.candidates[0]), (9, 9))

    def test_a_trade_another_position_of_this_screenshot_belongs_to_is_not_a_twin(self):
        # two identical trades hours apart; the first is in the journal with its fills
        rows = [row("MGCZ2026", "Buy", 2, 4100, "10:00:00", 1), row("MGCZ2026", "Sell", 2, 4110, "10:30:00", 2),
                row("MGCZ2026", "Buy", 2, 4100, "13:00:00", 3), row("MGCZ2026", "Sell", 2, 4104, "13:30:00", 4)]
        keys = {"MGC|buy|2|4100|order:1#1": 8, "MGC|sell|2|4110|order:2#1": 8}
        proposals, _ = proposed(rows, [trade(8, "10:00", entry_price=4100.0, contracts=2.0)], keys)
        self.assertEqual([(p.status, p.twin) for p in proposals], [(fs.IN_JOURNAL, None), (fs.UNMATCHED, None)])
        fs.validate(proposals)
        self.assertIs(fs.latest_position(proposals)[0], proposals[1])

    def test_h_fills_with_no_order_numbers_after_the_chart_time_zone_changed(self):
        # Screenshot with the chart on Sydney time, then again with it showing another zone that was read wrongly:
        # every fill is 16 hours out and has another key. The trade made the first time stops a second being made.
        no_ids = [row("MGCZ2026", "Buy", 2, 4100, "10:00:00"), row("MGCZ2026", "Sell", 2, 4110, "10:30:00")]
        (first,), _ = proposed(no_ids)
        made = fs.new_trade(first.trip, [GOLD])
        made.id = 8
        keys = {f.key: 8 for f in first.trip.fills}
        shifted = [row("MGCZ2026", "Buy", 2, 4100, "2026-12-02 18:00:00"), row("MGCZ2026", "Sell", 2, 4110, "2026-12-02 18:30:00")]
        (p,), _ = proposed(shifted, [made], keys)
        self.assertEqual((p.status, p.twin, p.trade_id), (fs.CONFIRM, 8, None))
        fs.validate([p])
        self.assertEqual(fs.latest_position([p]), (None, ""))


# ---- writing ---------------------------------------------------------------------------------------------------

_numbers = itertools.count(1)


class Writing(unittest.TestCase):
    def setUp(self):
        folder = Path(config.DATA_DIR) / "fill-screenshot-tests"
        folder.mkdir(parents=True, exist_ok=True)
        self.db = Database(folder / f"journal-{os.getpid()}-{next(_numbers)}.db")
        self.addCleanup(self.db.conn.close)

    def stored_keys(self) -> dict[str, int]:
        return dict(self.db.conn.execute("SELECT fill_key, trade_id FROM trade_fills"))

    def test_create_saves_the_trade_and_its_fills_and_the_next_screenshot_knows_them(self):
        proposals, _ = proposed(ONE_TRADE)
        latest, _why = fs.latest_position(proposals)
        tid, _notes = fs.create(self.db, latest.trip)
        t = self.db.trade(tid)
        self.assertEqual((t.trade_date, t.trade_time, t.exit_time, t.entry_price, t.exit_price, t.contracts,
                          t.outcome, t.amount, t.needs_review, t.stop_price, t.risk_amount),
                         (DAY, "10:00", "10:30", 4100.0, 4110.0, 2.0, "win", 200.0, True, None, None))
        self.assertEqual(self.stored_keys(), {"MGC|buy|2|4100|order:1#1": tid, "MGC|sell|2|4110|order:2#1": tid})
        again, _ = proposed(ONE_TRADE, self.db.trades(), self.db.stored_fill_keys())
        self.assertEqual([(p.status, p.trade_id) for p in again], [(fs.IN_JOURNAL, tid)])
        self.assertEqual(fs.latest_position(again), (None, ""))

    def test_create_refuses_a_position_that_is_not_whole_and_writes_nothing(self):
        for name, rows in (("table cut off", CutOffTable.START_MISSING),
                           ("same time, order unknown", [row("MGCZ2026", "Sell", 1, 4100, "10:00:05"),
                                                         row("MGCZ2026", "Buy", 1, 4095, "10:00:05")])):
            for trip in (t for t in positions(rows) if not t.only_open):   # (that can be saved as an open trade)
                with self.subTest(case=name, closed=trip.complete), self.assertRaises(ValueError):
                    fs.create(self.db, trip)
        self.assertEqual(self.db.trades(), [])
        self.assertEqual(self.stored_keys(), {})

    def test_apply_fills_in_a_trade_from_a_whole_position(self):
        tid = self.db.save_trade(Trade(trade_date=DAY, trade_time="10:01", symbol=GOLD))
        (p,), _ = proposed(ONE_TRADE, self.db.trades(), self.db.stored_fill_keys())
        self.assertEqual((p.status, p.trade_id), (fs.CLEAR, tid))
        fs.apply(self.db, tid, p.trip, {"trade_time", "exit_time", "entry_price", "exit_price", "contracts"})
        t = self.db.trade(tid)
        self.assertEqual((t.trade_time, t.exit_time, t.entry_price, t.exit_price, t.contracts),
                         ("10:00", "10:30", 4100.0, 4110.0, 2.0))
        self.assertEqual(set(self.stored_keys()), {"MGC|buy|2|4100|order:1#1", "MGC|sell|2|4110|order:2#1"})


# ---- a table cut off at the top, and a trade that is still open ----------------------------------------------------
# The fills alone can't tell these apart, so the orders are asked: a Take Profit / Stop Loss order closes a trade, and
# a working order on the closing side of an open position is its stop or target.

def an_order(order_id, side, kind, time, status="Filled", **prices) -> dict:
    return order("MGCZ2026", side, kind, time, status, order_id, **prices)


class CutOffWhileATradeIsOpen(unittest.TestCase):
    """Long trades all day, the first buy isn't listed, and the latest trade is still open: the four rows sum to
    zero and read as two closed SHORTS that never happened."""
    ROWS = [row("MGCZ2026", "Sell", 1, "4,101.0", "09:10:00", 11), row("MGCZ2026", "Buy", 1, "4,103.0", "09:30:00", 12),
            row("MGCZ2026", "Sell", 1, "4,106.0", "09:40:00", 13), row("MGCZ2026", "Buy", 1, "4,108.0", "10:00:00", 14)]
    WORKING_STOP = an_order(15, "Sell", "Stop", "10:00:01", "Working", stop="4,098.0")

    def by_market(self, *more):
        return [an_order(11, "Sell", "Market", "09:10:00"), an_order(12, "Buy", "Market", "09:30:00"),
                an_order(13, "Sell", "Market", "09:40:00"), an_order(14, "Buy", "Market", "10:00:00"), *more]

    def test_the_stop_of_the_open_trade_is_working_so_nothing_is_set_to_create(self):
        parsed = read(self.ROWS, orders=self.by_market(self.WORKING_STOP))
        trips = fs.round_trips(parsed.fills, parsed.orders)
        self.assertEqual([(t.direction, t.complete) for t in trips], [("short", True), ("short", True)])
        said = fs.working_order("MGCZ2026", parsed.orders[-1])
        self.assertEqual([t.cautions for t in trips], [[], [said]])
        for words in ("MGCZ2026 still has a working order (Sell Stop at 4098)", "cut off", "really is closed"):
            self.assertIn(words, said)
        proposals = fs.propose(trips, [], {})
        fs.validate(proposals, parsed)
        self.assertEqual(fs.latest_position(proposals), (None, ""))        # its card says why
        self.assertIn(said, proposals[1].reasons)
        self.assertEqual(proposals[1].blocked, [])                         # you can still choose to create it

    def test_the_simplest_form_two_rows(self):
        rows = [row("MGCZ2026", "Sell", 1, "4,101.0", "09:00:00", 11), row("MGCZ2026", "Buy", 1, "4,108.0", "10:00:00", 14)]
        parsed = read(rows, orders=[an_order(11, "Sell", "Market", "09:00:00"), an_order(14, "Buy", "Market", "10:00:00"),
                                    self.WORKING_STOP])
        (trip,) = fs.round_trips(parsed.fills, parsed.orders)
        self.assertEqual(len(trip.cautions), 1)
        proposals = fs.propose([trip], [], {})
        fs.validate(proposals, parsed)
        self.assertIsNone(fs.latest_position(proposals)[0])

    def test_a_first_fill_that_is_a_take_profit_order_closed_a_trade_it_did_not_open_one(self):
        orders = [an_order(11, "Sell", "Take Profit", "09:10:00", limit="4,101.0"), an_order(12, "Buy", "Market", "09:30:00"),
                  an_order(13, "Sell", "Stop Loss", "09:40:00", stop="4,106.0"), an_order(14, "Buy", "Market", "10:00:00")]
        parsed = read(self.ROWS, orders=orders)
        trips = fs.round_trips(parsed.fills, parsed.orders)
        self.assertEqual([t.doubts for t in trips],
                         [[fs.entry_closes(parsed.orders[0])], [fs.entry_closes(parsed.orders[2])]])
        self.assertIn("The first fill of this position is a Take Profit order, which closes a trade", trips[0].doubts[0])
        self.assertFalse(any(t.whole for t in trips))
        proposals = fs.propose(trips, [], {})
        fs.validate(proposals, parsed)
        latest, why = fs.latest_position(proposals)
        self.assertIsNone(latest)
        self.assertIn("Stop Loss order, which closes a trade", why)
        self.assertTrue(all(p.blocked for p in proposals))                 # not creatable, not even by hand

    def test_a_trade_that_really_is_closed_is_still_set_to_create(self):
        closed = [row("MGCZ2026", "Sell", 1, "4,108.0", "09:00:00", 11), row("MGCZ2026", "Buy", 1, "4,101.0", "10:00:00", 14)]
        cancelled = an_order(15, "Buy", "Stop", "10:00:01", "Cancelled", stop="4,112.0")
        # an order left working from BEFORE this trade (an entry waiting somewhere) says nothing about it
        resting = an_order(9, "Sell", "Limit", "08:00:00", "Working", limit="4,150.0")
        for orders in (None, [], [an_order(11, "Sell", "Market", "09:00:00"),
                                  an_order(14, "Buy", "Take Profit", "10:00:00", limit="4,101.0"), cancelled, resting]):
            with self.subTest(orders=orders and len(orders)):
                parsed = read(closed, orders=orders)
                (trip,) = fs.round_trips(parsed.fills, parsed.orders)
                self.assertEqual((trip.doubts, trip.cautions), ([], []))
                proposals = fs.propose([trip], [], {})
                fs.validate(proposals, parsed)
                self.assertIs(fs.latest_position(proposals)[0], proposals[0])

    def test_an_order_of_another_contract_says_nothing_about_this_one(self):
        other = order("MNQZ2026", "Sell", "Stop", "10:00:01", "Working", 15, stop="29,000.00")
        parsed = read(self.ROWS, orders=self.by_market(other))
        self.assertEqual([t.cautions for t in fs.round_trips(parsed.fills, parsed.orders)], [[], []])


class PartFilledThenCancelled(unittest.TestCase):
    """Made-up orders. A target of 2 filled 1, was cancelled, and another target closed the rest."""
    ENTRY = row("MGCZ2026", "Buy", 2, 4100, "10:00:00", 101)
    PART = row("MGCZ2026", "Sell", 1, 4110, "10:06:00", 102, status="Cancelled")
    REST = row("MGCZ2026", "Sell", 1, 4112, "10:20:00", 104)
    # The entry filled as it was placed, so whatever has a higher number filled after it.
    ORDERS = [an_order(101, "Buy", "Market", "10:00:00")]

    def test_the_part_that_filled_belongs_to_the_trade(self):
        proposals, parsed = proposed([self.ENTRY, self.PART, self.REST], orders=self.ORDERS)
        (p,) = proposals
        self.assertEqual(shape(p.trip), ("MGCZ2026", "long", 2.0, 4100.0, 4111.0, True))
        self.assertEqual((p.trip.doubts, p.blocked), ([], []))
        self.assertIs(fs.latest_position(proposals)[0], p)
        self.assertEqual(p.trip.exits[0].key, "MGC|sell|1|4110|order:102#1")
        self.assertEqual(len(parsed.problems), 1)                       # its time is when it was cancelled: said
        self.assertIn("only part of this order filled", parsed.problems[0])

    def test_a_short_after_it_is_its_own_trade(self):
        later = [row("MGCZ2026", "Sell", 1, 4120, "11:00:00", 201), row("MGCZ2026", "Buy", 1, 4114, "11:10:00", 202)]
        trips = positions([self.ENTRY, self.PART, self.REST] + later)
        self.assertEqual([shape(t) for t in trips], [("MGCZ2026", "long", 2.0, 4100.0, 4111.0, True),
                                                     ("MGCZ2026", "short", 1.0, 4120.0, 4114.0, True)])

    def test_an_entry_cancelled_after_its_exit_does_not_read_as_a_trade_the_other_way(self):
        # Buy 2: 1 filled, and was stopped out at 10:05. The rest was cancelled at 10:08, the only time its row shows.
        entry = row("MGCZ2026", "Buy", 1, 4100, "10:08:00", 101, status="Cancelled")
        out = row("MGCZ2026", "Sell", 1, 4095, "10:05:00", 102)
        proposals, _ = proposed([entry, out])
        self.assertEqual([p.blocked for p in proposals], [[fs.PART_FILLED_TIME]])
        self.assertIsNone(fs.latest_position(proposals)[0])

    def test_which_of_two_sells_reversed_the_trade_is_no_doubt(self):
        # Long 5, sold 3 and 3: the part-filled one may have filled before the other, but the trades are the same two.
        proposals, _ = proposed([row("MGCZ2026", "Buy", 5, 4100, "10:00:00", 101),
                                 row("MGCZ2026", "Sell", 3, 4110, "10:05:00", 105),
                                 row("MGCZ2026", "Sell", 3, 4111, "10:06:00", 104, status="Cancelled"),
                                 row("MGCZ2026", "Buy", 1, 4108, "10:20:00", 106)], orders=self.ORDERS)
        self.assertEqual([(p.trip.direction, p.trip.contracts, p.blocked) for p in proposals],
                         [("long", 5.0, []), ("short", 1.0, [])])

    def look(self, *rows) -> list[fs.Proposal]:
        """A made-up table from (number, side, type, quantity filled, price, time, status), any order."""
        fills = [row("MGCZ2026", side, qty, price, time, number, status=status)
                 for number, side, _kind, qty, price, time, status in rows if qty]
        orders = [an_order(number, side, kind, time, status, **{"stop" if "Stop" in kind else "limit": price})
                  for number, side, kind, _qty, price, time, status in rows]
        return proposed(fills, orders=orders)[0]

    def test_an_order_placed_before_it_can_still_have_filled_after_it(self):
        # Buy 2; the target sold 1 at 10:05 (the rest cancelled 10:25) and the stop 1 at 10:10: flat. A buy that had been
        # waiting all along filled at 10:20. Its number says nothing about when.
        for waiting in (1, 6):
            with self.subTest(number=waiting):
                proposals = self.look((2, "Buy", "Market", 2, 4100, "10:00:00", "Filled"),
                                      (3, "Sell", "Limit", 1, 4105, "10:25:00", "Cancelled"),
                                      (4, "Sell", "Stop", 1, 4099, "10:10:00", "Filled"),
                                      (waiting, "Buy", "Limit", 1, 4095, "10:20:00", "Filled"),
                                      (7, "Sell", "Limit", 1, 4110, "10:40:00", "Filled"))
                self.assertIsNone(fs.latest_position(proposals)[0])
                self.assertTrue(all(fs.PART_FILLED_TIME in p.blocked for p in proposals))

    def test_two_entries_whose_rests_were_cancelled_later_are_not_a_trade(self):
        # A long and a short, each 1 of 2 filled and closed by its own Take Profit; both rests cancelled at the end.
        last = [(10, "Sell", "Market", 1, 4110, "11:00:00", "Filled"),
                (11, "Buy", "Take Profit", 1, 4100, "11:20:00", "Filled")]
        rows = [(1, "Buy", "Market", 1, 4095, "09:30:00", "Filled"), (3, "Sell", "Take Profit", 1, 4100, "09:40:00", "Filled"),
                (4, "Buy", "Limit", 1, 4100, "10:30:00", "Cancelled"), (5, "Sell", "Stop Loss", 0, 4090, "10:05:01", "Cancelled"),
                (6, "Sell", "Take Profit", 1, 4110, "10:05:00", "Filled"),
                (7, "Sell", "Limit", 1, 4112, "10:30:05", "Cancelled"), (8, "Buy", "Stop Loss", 0, 4120, "10:20:01", "Cancelled"),
                (9, "Buy", "Take Profit", 1, 4102, "10:20:00", "Filled")]
        proposals = self.look(*rows)
        self.assertIsNone(fs.latest_position(proposals)[0])
        self.assertIn(fs.PART_FILLED_TIME, proposals[-1].blocked)
        # the trade after them is the same trade whenever those filled
        proposals = self.look(*rows, *last)
        self.assertIs(fs.latest_position(proposals)[0], proposals[-1])

    def test_a_brackets_target_cannot_fill_before_its_own_entry(self):
        # The entry is a Limit order too, so its number says nothing, but the target came with it.
        (p,) = self.look((1, "Buy", "Limit", 2, 4100, "10:00:00", "Filled"),
                         (2, "Sell", "Take Profit", 1, 4110, "10:06:00", "Cancelled"),
                         (3, "Sell", "Limit", 1, 4112, "10:20:00", "Filled"))
        self.assertEqual((p.trip.contracts, p.blocked), (2.0, []))
        self.assertIs(fs.latest_position([p])[0], p)

    def test_an_order_that_filled_in_pieces_around_an_exit_is_not_a_reversal(self):
        # Buy Limit 3: 1 filled at 10:00, a Sell 1 (by hand, or the target of that 1) at 10:03, the other 2 at 10:05.
        # The Orders row is "Filled 3" with the time of the last piece; the real trade is long 3 from 10:00, not a
        # short 1 then a long 2.
        for kind in ("Market", "Take Profit"):
            with self.subTest(exit=kind):
                proposals = self.look((1, "Buy", "Limit", 3, 3700, "10:05:00", "Filled"),
                                      (2, "Sell", kind, 1, 3710, "10:03:00", "Filled"),
                                      (3, "Sell", "Stop", 2, 3695, "10:20:00", "Filled"))
                self.assertIsNone(fs.latest_position(proposals)[0])
                self.assertTrue(all(fs.PART_FILLED_TIME in p.blocked for p in proposals))

    def test_a_limit_order_of_several_that_filled_after_the_orders_before_it_is_no_doubt(self):
        # Nothing placed after it filled before it, so its pieces can't have gone round anything.
        (p,) = self.look((1, "Buy", "Limit", 3, 3700, "10:05:00", "Filled"),
                         (2, "Sell", "Limit", 1, 3710, "10:10:00", "Filled"),
                         (3, "Sell", "Stop", 2, 3695, "10:20:00", "Filled"))
        self.assertEqual((p.trip.direction, p.trip.contracts, p.blocked), ("long", 3.0, []))
        self.assertIs(fs.latest_position([p])[0], p)

    def test_a_scale_in_whose_first_take_profit_shows_a_later_time_than_the_add_is_made(self):
        # Buy 2 with a target for 2, then add 1 by Market (a higher number, an earlier time than the target). Even if the
        # target sold 1 before the add, its last contract sold at 10:20 and the trade is the same: long 3, one trade.
        # Neither can its pieces go before the entry: nothing placed after it shows a time before the add.
        for target, short in (("Take Profit", False), ("Limit", False), ("Limit", True)):
            with self.subTest(target=target, short=short):
                buy, sell = ("Sell", "Buy") if short else ("Buy", "Sell")
                rows = [(1, buy, "Limit", 2, 3700, "10:00:00", "Filled"), (2, sell, target, 2, 3720, "10:20:00", "Filled"),
                        (4, buy, "Market", 1, 3705, "10:05:00", "Filled"), (5, sell, target, 1, 3720, "10:20:01", "Filled")]
                if target == "Take Profit":
                    rows += [(3, sell, "Stop Loss", 0, 3690, "10:20:00", "Cancelled"),
                             (6, sell, "Stop Loss", 0, 3690, "10:20:01", "Cancelled")]
                (p,) = self.look(*rows)
                self.assertEqual((p.trip.direction, p.trip.contracts, p.blocked), ("short" if short else "long", 3.0, []))
                self.assertIs(fs.latest_position([p])[0], p)

    def test_a_take_profit_raised_to_cover_an_add_is_made(self):
        # TradingView cancels a target once its position is flat, so it didn't sell 2 before the add and 1 after.
        (p,) = self.look((1, "Buy", "Limit", 2, 3700, "10:00:00", "Filled"),
                         (2, "Sell", "Take Profit", 3, 3720, "10:20:00", "Filled"),
                         (4, "Buy", "Market", 1, 3705, "10:05:00", "Filled"))
        self.assertEqual((p.trip.direction, p.trip.contracts, p.blocked), ("long", 3.0, []))
        self.assertIs(fs.latest_position([p])[0], p)

    def test_a_resting_limit_that_shows_a_later_time_than_a_trade_placed_after_it_is_a_doubt(self):
        # Buy Limit 2 placed first, then a Market scalp (10:00-10:10); the limit shows 10:30. If 1 of it filled before
        # 10:10, the scalp and the limit are one trade, not two.
        proposals = self.look((1, "Buy", "Limit", 2, 3690, "10:30:00", "Filled"),
                              (2, "Buy", "Market", 1, 3700, "10:00:00", "Filled"),
                              (3, "Sell", "Market", 1, 3702, "10:10:00", "Filled"),
                              (4, "Sell", "Limit", 2, 3700, "10:45:00", "Filled"))
        self.assertIsNone(fs.latest_position(proposals)[0])
        self.assertTrue(all(fs.PART_FILLED_TIME in p.blocked for p in proposals))

    def test_too_many_possibilities_is_a_doubt_not_a_wait(self):
        # Limit orders only: the last one may have filled before any of them.
        rows = [(n, "Sell" if n % 2 else "Buy", "Limit", 1, 4100, f"{8 + n // 3600}:{n // 60 % 60:02d}:{n % 60:02d}", "Filled")
                for n in range(1500)]
        rows[-1] = rows[-1][:6] + ("Cancelled",)
        self.assertTrue(all(p.blocked for p in self.look(*rows)))


class EntryNotListed(unittest.TestCase):
    """Made-up orders. The entry's row has left the table, so the exit is the first fill listed."""
    TP1 = row("MGCZ2026", "Sell", 1, 4105, "10:10:00", 104)
    TP2 = row("MGCZ2026", "Sell", 1, 4115, "10:20:00", 105)
    NEXT = row("MGCZ2026", "Buy", 2, 4120, "11:00:00", 201)            # a new long, open now
    FILLED = [an_order(104, "Sell", "Limit", "10:10:00", limit=4105),
              an_order(105, "Sell", "Limit", "10:20:00", limit=4115),
              an_order(201, "Buy", "Market", "11:00:00")]
    OLD_STOP = an_order(103, "Sell", "Stop Loss", "10:20:01", "Cancelled", stop=4090)

    def cautions(self, rows, orders) -> list[list[str]]:
        proposals, _ = proposed(rows, orders=orders)
        self.assertIsNone(fs.latest_position(proposals)[0])
        return [p.trip.cautions for p in proposals]

    def test_a_stop_loss_on_its_own_side_from_before_it(self):
        (said,), = self.cautions([self.TP1, self.TP2, self.NEXT], self.FILLED + [self.OLD_STOP])
        self.assertIn("looks like the exit of a trade that was already open (a Sell Stop Loss at 4090", said)

    def test_what_follows_it_is_read_the_wrong_way_round_too(self):
        rows = [self.TP1, self.TP2, self.NEXT, row("MGCZ2026", "Sell", 2, 4126, "11:10:00", 202),
                row("MGCZ2026", "Buy", 2, 4128, "11:20:00", 203)]
        self.assertEqual([len(c) for c in self.cautions(rows, self.FILLED + [self.OLD_STOP])], [1, 1])

    def test_a_take_profit_first_holds_back_what_follows_it(self):
        rows = [row("MGCZ2026", "Sell", 1, 4101, "09:10:00", 11), row("MGCZ2026", "Buy", 1, 4103, "09:30:00", 12),
                row("MGCZ2026", "Sell", 1, 4106, "09:40:00", 13), row("MGCZ2026", "Buy", 1, 4108, "10:00:00", 14)]
        said = self.cautions(rows, [an_order(11, "Sell", "Take Profit", "09:10:00", limit=4101)])
        self.assertEqual([len(c) for c in said], [0, 1])               # the first is blocked outright by its own doubt

    def test_a_take_profit_first_further_on_holds_back_what_follows_it(self):
        # The sell at 09:10 closed a trade whose entry isn't listed, so each later one is read the wrong way round too.
        rows = [row("MGCZ2026", "Sell", 1, 4101, "09:10:00", 11), row("MGCZ2026", "Buy", 1, 4103, "09:30:00", 12),
                row("MGCZ2026", "Sell", 1, 4106, "09:40:00", 13), row("MGCZ2026", "Buy", 1, 4108, "10:00:00", 14),
                row("MGCZ2026", "Sell", 1, 4109, "10:10:00", 15), row("MGCZ2026", "Buy", 1, 4107, "10:20:00", 16)]
        said = self.cautions(rows, [an_order(13, "Sell", "Take Profit", "09:40:00", limit=4106)])
        self.assertEqual([len(c) for c in said], [0, 0, 1])
        self.assertIn("The MGCZ2026 fill Sell 1 @ 4106  9:40:00 am looks like the exit", said[2][0])

    def test_a_trade_its_own_orders_prove_ends_the_doubt(self):
        # All that is left of a long is its cancelled stop. A short and a long follow, each with its own bracket.
        left = an_order(2, "Sell", "Stop Loss", "10:10:01", "Cancelled", stop=4080)
        rows = [row("MGCZ2026", "Sell", 1, 4110, "11:00:00", 20), row("MGCZ2026", "Buy", 1, 4100, "11:20:00", 22),
                row("MGCZ2026", "Buy", 1, 4110, "12:00:00", 30), row("MGCZ2026", "Sell", 1, 4120, "12:20:00", 32)]
        entries = [an_order(20, "Sell", "Market", "11:00:00"), an_order(30, "Buy", "Market", "12:00:00")]
        by_target = [an_order(22, "Buy", "Take Profit", "11:20:00", limit=4100),
                     an_order(32, "Sell", "Take Profit", "12:20:00", limit=4120)]
        by_hand = [an_order(21, "Buy", "Stop Loss", "11:20:01", "Cancelled", stop=4115), an_order(22, "Buy", "Market", "11:20:00"),
                   an_order(31, "Sell", "Stop Loss", "12:20:01", "Cancelled", stop=4100), an_order(32, "Sell", "Market", "12:20:00")]
        for name, own in (("closed by its target", by_target), ("closed by hand, its stop cancelled", by_hand)):
            with self.subTest(name):
                proposals, _ = proposed(rows, orders=[left] + entries + own)
                self.assertEqual([p.trip.cautions for p in proposals], [[], []])
                self.assertIs(fs.latest_position(proposals)[0], proposals[1])
        # only the second proves itself: the first stays in doubt
        proposals, _ = proposed(rows, orders=[left] + entries + [by_target[1]])
        self.assertEqual([len(p.trip.cautions) for p in proposals], [1, 0])

    def test_a_stop_loss_still_working_from_long_ago(self):
        # Long 2 since 09:00 (not listed), one sold and bought back: flat as far as the fills go.
        rows = [row("MGCZ2026", "Sell", 1, 4105, "10:10:00", 104), row("MGCZ2026", "Buy", 1, 4101, "10:30:00", 106)]
        (said,), = self.cautions(rows, [an_order(102, "Sell", "Stop Loss", "09:00:00", "Working", stop=4090)])
        self.assertIn("still has a working order (Sell Stop Loss at 4090)", said)

    def test_the_ordinary_first_trade_of_a_table_is_still_set_to_create(self):
        short = [row("MGCZ2026", "Sell", 1, 4110, "10:00:00", 111), row("MGCZ2026", "Buy", 1, 4100, "10:30:00", 112)]
        own = [an_order(111, "Sell", "Limit", "10:00:00", limit=4110),
               an_order(112, "Buy", "Take Profit", "10:30:00", limit=4100),
               an_order(113, "Buy", "Stop Loss", "10:30:01", "Cancelled", stop=4115)]
        # placed again at another price before it filled
        again = an_order(110, "Sell", "Limit", "09:59:00", "Cancelled", limit=4112)
        # a buy that never filled, cancelled with its own bracket before this short was taken
        unfilled = [an_order(107, "Buy", "Limit", "09:50:00", "Cancelled", limit=4090),
                    an_order(108, "Sell", "Stop Loss", "09:50:00", "Cancelled", stop=4085),
                    an_order(109, "Sell", "Take Profit", "09:50:01", "Cancelled", limit=4099)]
        # a buy still waiting, with its bracket
        waiting = [an_order(98, "Buy", "Limit", "09:00:00", "Working", limit=4000),
                   an_order(99, "Sell", "Stop Loss", "09:00:00", "Working", stop=3990)]
        # the same buy with its target deleted long before: cancelled later, still waiting, or rejected
        deleted = an_order(109, "Sell", "Take Profit", "09:20:00", "Cancelled", limit=4099)
        alone = [[an_order(107, "Buy", "Limit", "09:50:00", status, limit=4090), deleted]
                 for status in ("Cancelled", "Working", "Rejected")]
        # (a short closed by hand, so that nothing but the buy explains that target)
        plain = [an_order(111, "Sell", "Limit", "10:00:00", limit=4110), an_order(112, "Buy", "Market", "10:30:00")]
        for name, orders in (("no orders", None), ("its own", own), ("placed again", own + [again]),
                             ("an unfilled entry", own + unfilled), ("a waiting entry", own + waiting),
                             ("a deleted target", plain + alone[0]), ("a rejected entry", plain + alone[2])):
            with self.subTest(orders=name):
                proposals, _ = proposed(short, orders=orders)
                self.assertEqual(proposals[0].trip.cautions, [])
                self.assertIs(fs.latest_position(proposals)[0], proposals[0])
        # a deleted target is no evidence while its entry waits either (the waiting order itself is another matter)
        (trip,) = fs.round_trips(read(short).fills, read(short, orders=plain + alone[1]).orders)
        self.assertFalse(trip.backwards)
        # with no such buy listed, it is
        self.assertEqual(len(self.cautions(short, plain + [deleted])[0]), 1)

    def test_a_split_bracket_is_one_ordinary_trade(self):
        # Sell 2; the bracket and two replacement targets cancelled; two stops of 1 filled in the same second.
        rows = [row("MGCZ2026", "Sell", 2, 4100, "10:00:00", 700000000001),
                row("MGCZ2026", "Buy", 1, 4110, "10:30:00", 700000000006),
                row("MGCZ2026", "Buy", 1, 4110, "10:30:00", 700000000007)]
        ended = [(2, "Stop Loss", "10:04:00", {"stop": 4112}), (3, "Take Profit", "10:02:00", {"limit": 4080}),
                 (4, "Limit", "10:30:01", {"limit": 4090}), (5, "Limit", "10:30:01", {"limit": 4080})]
        orders = [an_order(700000000000 + n, "Buy", kind, at, "Cancelled", **price) for n, kind, at, price in ended]
        proposals, _ = proposed(rows, orders=orders)
        self.assertEqual([shape(p.trip) for p in proposals], [("MGCZ2026", "short", 2.0, 4100.0, 4110.0, True)])
        self.assertIs(fs.latest_position(proposals)[0], proposals[0])
        # the same with the entry's row gone, and a new short open: never a long that was bought at 4110
        proposals, _ = proposed(rows[1:] + [row("MGCZ2026", "Sell", 2, 4120, "11:00:00", 700000000009)], orders=orders)
        self.assertIsNone(fs.latest_position(proposals)[0])


class ExitOfAnOpenJournalTrade(unittest.TestCase):
    """Made-up trades. The journal holds the entry of a trade read while it was open; its row has left the table."""
    EXIT = row("MGCZ2026", "Sell", 1, 4110, "10:20:00", 700000000009)
    NEXT = row("MGCZ2026", "Buy", 1, 4120, "11:20:00", 700000000012)

    def setUp(self):
        folder = Path(config.DATA_DIR) / "fill-screenshot-tests"
        folder.mkdir(parents=True, exist_ok=True)
        self.db = Database(folder / f"journal-{os.getpid()}-{next(_numbers)}.db")
        self.addCleanup(self.db.conn.close)
        self.tid = self.db.save_trade(Trade(trade_date=DAY, trade_time="10:00", symbol=GOLD, outcome="breakeven",
                                            entry_price=4100.0, contracts=1.0, is_open=True))
        (trip,) = positions([row("MGCZ2026", "Buy", 1, 4100, "10:00:00", 700000000001)])
        fs.link_fills(self.db, self.tid, trip.fills)

    def look(self, *rows) -> tuple[list[fs.Proposal], fs.Payload]:
        parsed = read(list(rows))
        proposals = fs.propose(fs.round_trips(parsed.fills, parsed.orders, fs.known_positions(self.db)),
                               self.db.trades(open_too=True), *fs.journal_links(self.db))
        fs.validate(proposals, parsed)
        return proposals, parsed

    def test_its_exit_and_a_new_entry_are_not_a_closed_trade(self):
        proposals, _ = self.look(self.EXIT, self.NEXT)
        self.assertIsNone(fs.latest_position(proposals)[0])
        # It goes on from the trade that is open. That one may have closed unseen, so it asks.
        self.assertEqual([shape(p.trip) for p in proposals], [("MGCZ2026", "long", 1.0, 4100.0, 4110.0, True),
                                                              ("MGCZ2026", "long", 1.0, 4120.0, None, False)])
        self.assertEqual([(p.status, p.trade_id, p.linked) for p in proposals],
                         [(fs.CONFIRM, None, self.tid), (fs.UNMATCHED, None, None)])
        self.assertIn(fs.MAY_HAVE_CLOSED, proposals[0].reasons)

    def test_they_never_fill_in_another_trade_by_themselves(self):
        # A trade typed in at the exit's time would have been filled in as the short that never happened.
        typed = self.db.save_trade(Trade(trade_date=DAY, trade_time="10:20", symbol=GOLD))
        proposals, _ = self.look(self.EXIT, self.NEXT)
        self.assertEqual([(p.status, p.trade_id, p.candidates) for p in proposals],
                         [(fs.CONFIRM, None, [self.tid]), (fs.CONFIRM, None, [typed])])

    def test_its_exit_alone_is_not_called_a_trade_that_is_still_open(self):
        proposals, parsed = self.look(self.EXIT)
        self.assertEqual(fs.still_open(proposals), "")

    def test_fills_that_may_be_missing_never_close_it(self):
        # Its entry and an exit are listed, but the table was still loading, or a row of it was left out: an add
        # can be missing, so the trade is neither picked for you nor closed from these fills when you pick it.
        entry = row("MGCZ2026", "Buy", 1, 4100, "10:00:00", 700000000001)
        left_out = {"row": 1, "why": "it has 5 cell(s) where the table has 17 columns", "symbol": "MGCZ2026"}
        for name, facts in (("still loading", {"tables": [{}], "settled": False}),
                            ("row left out", {"tables": [{"skipped": [left_out]}], "settled": True})):
            with self.subTest(name):
                parsed = read([entry, self.EXIT], **facts)
                (p,) = fs.propose(fs.round_trips(parsed.fills, parsed.orders, fs.known_positions(self.db)),
                                  self.db.trades(open_too=True), *fs.journal_links(self.db))
                fs.validate([p], parsed)
                why = parsed.blocks.get("", []) + parsed.blocks.get("MGCZ2026", [])
                self.assertEqual(len(why), 1)
                self.assertEqual((p.status, p.trade_id, p.linked, p.missing), (fs.CONFIRM, None, self.tid, why))
                self.assertIn(why[0], p.reasons)
                with self.assertRaises(ValueError) as refused:
                    fs.apply(self.db, self.tid, p.trip, set(), missing=p.missing)
                self.assertIn(why[0], str(refused.exception))
                t = self.db.trade(self.tid)
                self.assertEqual((t.is_open, t.exit_price, len(self.db.trade_fills(self.tid))), (True, None, 1))

    def test_an_open_trade_typed_in_by_hand_is_not_picked_either(self):
        # The same, for an open trade typed in by hand: no fills are on it yet, but these would close it all the same.
        typed = self.db.save_trade(Trade(trade_date=DAY, trade_time="10:00", symbol=GOLD, outcome="breakeven",
                                         entry_price=4100.0, contracts=1.0, is_open=True))
        self.db.delete_trade(self.tid)
        rows = [row("MGCZ2026", "Buy", 1, 4100, "10:00:00", 700000000001), self.EXIT]
        for name, facts in (("zone unknown", {"zone": {"kind": "unknown"}}),
                            ("still loading", {"tables": [{}], "settled": False})):
            with self.subTest(name):
                parsed = read(rows, **facts)
                trades = self.db.trades(open_too=True)
                (p,) = fs.propose(fs.round_trips(parsed.fills, parsed.orders, fs.known_positions(self.db)),
                                  trades, *fs.journal_links(self.db))
                self.assertEqual((p.status, p.trade_id, p.linked), (fs.CLEAR, typed, None))
                fs.validate([p], parsed, trades)
                self.assertEqual((p.status, p.trade_id), (fs.CONFIRM, None))
                self.assertTrue(p.missing)
                self.assertIn(p.missing[0], p.reasons)
                self.assertEqual(p.candidates[0], typed)

    def test_picking_it_answers_only_the_doubts_that_ask_for_it(self):
        # Its entry has left the table (it may have closed unseen: "pick it only if…"), and a sell and a buy show
        # the same second, so which came first is unknown. Picking it answers the first doubt, never the second.
        proposals, _ = self.look(row("MGCZ2026", "Sell", 1, 4090, "10:20:00", 700000000010),
                                 row("MGCZ2026", "Buy", 1, 4090, "10:20:00", 700000000011),
                                 row("MGCZ2026", "Sell", 1, 4105, "10:40:00", 700000000012))
        p = proposals[0]
        self.assertEqual((p.linked, p.trip.complete), (self.tid, True))
        self.assertEqual(p.trip.doubts, [fs.SAME_TIME, fs.MAY_HAVE_CLOSED])
        with self.assertRaises(ValueError) as refused:
            fs.apply(self.db, self.tid, p.trip, set())
        self.assertIn(fs.SAME_TIME, str(refused.exception))
        t = self.db.trade(self.tid)
        self.assertEqual((t.is_open, t.exit_price, len(self.db.trade_fills(self.tid))), (True, None, 1))

    def test_it_says_nothing_about_other_trades(self):
        short = [row("MGCZ2026", "Sell", 1, 4110, "11:00:00", 700000000021),
                 row("MGCZ2026", "Buy", 1, 4105, "11:30:00", 700000000022)]
        other = [r | {"symbol": "MNQZ2026"} for r in short]
        for name, rows in (("another market", other),
                           ("before it", [r | {"time": f"{DAY} 08:{n}0:00"} for n, r in enumerate(short)])):
            with self.subTest(name):
                self.assertEqual([(p.trip.doubts, p.trip.cautions) for p in self.look(*rows)[0]], [([], [])])
        # its own entry is listed: the fills are read from there
        proposals, _ = self.look(row("MGCZ2026", "Buy", 1, 4100, "10:00:00", 700000000001), self.EXIT)
        self.assertEqual([(p.linked, p.trip.cautions) for p in proposals], [(self.tid, [])])
        # closed by hand since, even with nothing filled in about its exit
        self.db.close_trade(self.db.trade(self.tid))
        self.assertEqual([(p.trip.doubts, p.trip.cautions) for p in self.look(*short)[0]], [([], [])])


class EarlierTradesWhileOneIsOpen(unittest.TestCase):
    """Importing while in a trade (so its stop is remembered) must not put the closed trades before it in doubt."""
    ROWS = [row("MGCZ2026", "Buy", 1, "4,100.0", "09:31:05", 1), row("MGCZ2026", "Sell", 1, "4,104.0", "09:40:10", 2),
            row("MGCZ2026", "Buy", 1, "4,106.0", "10:15:00", 3)]
    FILLED = [an_order(1, "Buy", "Market", "09:31:05"), an_order(2, "Sell", "Market", "09:40:10"),
              an_order(3, "Buy", "Market", "10:15:00")]
    STOP = an_order(4, "Sell", "Stop", "10:15:01", "Working", stop="4,090.0")

    def proposals(self, orders, trades=()):
        parsed = read(self.ROWS, orders=orders)
        proposals = fs.propose(fs.round_trips(parsed.fills, parsed.orders), list(trades), {})
        fs.validate(proposals, parsed)
        return proposals

    def test_a_typed_trade_is_still_a_clear_match_when_the_open_trade_has_its_stop_working(self):
        first, last = self.proposals(self.FILLED + [self.STOP], [trade(5, "09:33")])
        self.assertEqual((first.status, first.trade_id, first.reasons, first.trip.doubts), (fs.CLEAR, 5, [], []))
        self.assertTrue(fs.plainly_open(last))

    def test_and_one_that_is_not_in_the_journal_can_be_created_by_hand(self):
        first, last = self.proposals(self.FILLED + [self.STOP])
        self.assertEqual((first.status, first.blocked), (fs.UNMATCHED, []))
        self.assertEqual(fs.older_unmatched([first, last]), [first])      # never set to create by itself
        self.assertEqual(fs.latest_position([first, last]), (last, ""))   # its stop shows it is open

    def test_a_take_profit_order_that_closed_it_shows_it_is_whole_too(self):
        filled = [self.FILLED[0], an_order(2, "Sell", "Take Profit", "09:40:10", limit="4,104.0"), self.FILLED[2]]
        first, _last = self.proposals(filled, [trade(5, "09:33")])
        self.assertEqual((first.status, first.trade_id, first.blocked), (fs.CLEAR, 5, []))

    def test_with_nothing_to_show_the_last_trade_is_open_the_doubt_stays_and_says_both_ways_out(self):
        buy_waiting = an_order(4, "Buy", "Limit", "10:15:01", "Working", limit="4,080.0")   # not on the closing side
        for orders in (None, self.FILLED, self.FILLED + [buy_waiting]):
            with self.subTest(orders=orders and len(orders)):
                first, _last = self.proposals(orders, [trade(5, "09:33")])
                self.assertEqual((first.status, first.trade_id), (fs.CONFIRM, None))
                self.assertEqual(first.blocked, [fs.STARTS_PART_WAY])
        for words in ("choose All", "If the whole table is already showing", "once the trade that is open now has closed"):
            self.assertIn(words, fs.STARTS_PART_WAY)


class TypedADayOut(unittest.TestCase):
    """A trade taken just after midnight and typed in with the day before (the session's date) is not seen by time."""
    ROWS = [row("MGCZ2026", "Buy", 1, "4,100.3", "2026-12-03 00:10:07", 1),
            row("MGCZ2026", "Sell", 1, "4,105.1", "2026-12-03 00:20:00", 2)]

    def newest(self, *trades, in_journal=None):
        (p,), _parsed = proposed(self.ROWS, trades, in_journal)
        return p, fs.latest_position([p])

    def test_it_holds_the_latest_position_back_and_is_offered_first(self):
        for name, typed in (("same time, rounded price", dict(trade_time="00:10", entry_price=4100.0, contracts=1.0)),
                            ("no prices", dict(trade_time="00:10")),
                            ("no time", dict(trade_time="", entry_price=4100.0)),
                            ("nothing but the date", dict(trade_time=""))):
            with self.subTest(case=name):
                t = trade(7, typed.pop("trade_time"), day="2026-12-02", **typed)
                p, (latest, why) = self.newest(t)
                self.assertEqual((p.status, p.other_day, p.blocked), (fs.UNMATCHED, [7], []))
                self.assertEqual((latest, why), (None, ""))
                self.assertEqual(p.candidates[0], 7)
                self.assertTrue(any("The trade of 2 Dec 2026" in r and "typed with another date" in r
                                    for r in p.reasons), p.reasons)

    def test_the_day_after_counts_as_well(self):
        p, (latest, _why) = self.newest(trade(7, "00:12", day="2026-12-04"))
        self.assertEqual((p.other_day, latest), ([7], None))

    def test_what_is_plainly_another_trade_does_not_hold_it_back(self):
        for name, t, in_journal in (
                ("it has fills of its own", trade(7, "00:10", day="2026-12-02"), {"MGC|buy|1|4090|order:77#1": 7}),
                ("another time of day", trade(7, "14:00", day="2026-12-02"), None),
                ("the other direction", trade(7, "00:10", day="2026-12-02", entry_price=4100.0, stop_price=4110.0), None),
                ("another size", trade(7, "00:10", day="2026-12-02", contracts=3.0), None),
                ("a price 1% away", trade(7, "00:10", day="2026-12-02", entry_price=4141.0), None),
                ("another market", trade(7, "00:10", "Micro Nasdaq (CME)", day="2026-12-02"), None),
                ("two days away", trade(7, "00:10", day="2026-12-01"), None)):
            with self.subTest(case=name):
                p, (latest, why) = self.newest(t, in_journal=in_journal)
                self.assertEqual((p.status, p.other_day, why), (fs.UNMATCHED, [], ""))
                self.assertIs(latest, p)



class SlashDates(unittest.TestCase):
    """03/12/2026: the 3rd of December or the 12th of March? TradingView's own date setting decides, not the
    browser's language, so the dates of the table are asked first and an unsettled one never becomes a new trade."""

    def in_journal(self, first, second, locale="en-AU", orders=None):
        rows = [row("MGCZ2026", "Buy", 1, 4100, first, 1), row("MGCZ2026", "Sell", 1, 4104, second, 2)]
        proposals, parsed = proposed(rows, locale=locale, orders=orders)
        return proposals, parsed

    def test_the_browser_says_day_first_but_that_puts_todays_trade_in_march(self):
        proposals, parsed = self.in_journal("12/03/2026 10:00:07", "12/03/2026 10:20:00")
        (why,) = parsed.blocks["MGCZ2026"]
        self.assertIn("The date 12/03/2026 can be read two ways (12 Mar 2026 or 03 Dec 2026)", why)
        self.assertEqual(proposals[0].blocked, [why])
        latest, said = fs.latest_position(proposals)
        self.assertIsNone(latest)
        self.assertIn("can be read two ways", said)
        self.assertEqual(len(parsed.problems), 2)                               # each row says so
        # to match a trade you already have, the reading nearer to today is used
        self.assertEqual(parsed.fills[0].at, datetime(2026, 12, 3, 10, 0, 7))

    def test_the_browser_says_month_first_but_that_puts_todays_trade_in_march(self):
        proposals, parsed = self.in_journal("03/12/2026 10:00:07", "03/12/2026 10:20:00", locale="en-US")
        self.assertIn("can be read two ways", parsed.blocks["MGCZ2026"][0])
        self.assertIsNone(fs.latest_position(proposals)[0])

    def test_the_browser_and_the_dates_agree_nothing_is_asked(self):
        for locale, text in (("en-AU", "03/12/2026"), ("en-US", "12/03/2026"), ("en-AU", "02/12/26")):
            with self.subTest(locale=locale, text=text):
                proposals, parsed = self.in_journal(f"{text} 10:00:07", f"{text} 10:20:00", locale=locale)
                self.assertEqual((parsed.blocks, parsed.problems), ({}, []))
                self.assertEqual(parsed.fills[0].at.month, 12)
                self.assertIs(fs.latest_position(proposals)[0], proposals[0])

    def test_another_row_of_the_table_settles_it(self):
        # 11/30 can only be the 30th of November, so this table writes the month first whatever the browser says
        proposals, parsed = self.in_journal("11/30/2026 10:00:07", "12/03/2026 10:20:00")
        self.assertEqual((parsed.blocks, parsed.problems), ({}, []))
        self.assertEqual([f.at for f in parsed.fills], [datetime(2026, 11, 30, 10, 0, 7), datetime(2026, 12, 3, 10, 20)])
        proposals, parsed = self.in_journal("30/11/2026 10:00:07", "03/12/2026 10:20:00", locale="en-US")
        self.assertEqual((parsed.blocks, parsed.fills[1].at), ({}, datetime(2026, 12, 3, 10, 20)))

    def test_an_order_row_settles_it_too_and_is_read_the_same_way(self):
        stop = order("MGCZ2026", "Sell", "Stop", "", "Cancelled", 3, stop="4,095.0") | {"time": "11/30/2026 09:00:00"}
        _proposals, parsed = self.in_journal("12/03/2026 10:00:07", "12/03/2026 10:20:00", orders=[stop])
        self.assertEqual((parsed.blocks, parsed.fills[0].at), ({}, datetime(2026, 12, 3, 10, 0, 7)))
        self.assertEqual(parsed.orders[0].at, datetime(2026, 11, 30, 9, 0))

    def test_a_reading_that_puts_a_fill_in_the_future_is_out(self):
        # read on 3 Dec: 05/12 can't be the 5th of December, so it is the 12th of May even in an Australian browser
        proposals, parsed = self.in_journal("05/12/2026 10:00:07", "05/12/2026 10:20:00")
        self.assertEqual((parsed.blocks, parsed.fills[0].at), ({}, datetime(2026, 5, 12, 10, 0, 7)))

    def test_rows_that_disagree_with_each_other_are_not_trusted(self):
        proposals, parsed = self.in_journal("30/11/2026 10:00:07", "12/03/2026 10:20:00",
                                        orders=[order("MGCZ2026", "Sell", "Stop", "", "Cancelled", 3, stop="4,095.0")
                                                | {"time": "11/30/2026 09:00:00"}])
        self.assertIn("written in two different orders", parsed.blocks["MGCZ2026"][0])
        self.assertIsNone(fs.latest_position(proposals)[0])

    def test_slash_order_itself(self):
        today = datetime(2026, 12, 3).date()
        self.assertEqual(fs.slash_order([], today, False), (False, ""))
        self.assertEqual(fs.slash_order(["2026-12-03 10:00:00", "soon", None], today, True), (True, ""))
        self.assertEqual(fs.slash_order(["03/03/2026 10:00:00"], today, False), (False, ""))   # reads the same both ways
        self.assertEqual(fs.slash_order(["13/01/2026 10:00:00"], today, True), (False, ""))
        self.assertEqual(fs.slash_order(["01/13/2026 10:00:00"], today, False), (True, ""))
        self.assertEqual(fs.slash_date("12/03/2026 10:00:07"), (12, 3, 2026))
        self.assertIsNone(fs.slash_date("2026-12-03 10:00:07"))
        self.assertIsNone(fs.slash_date("Dec 3, 2026 10:00:07"))


class TradesOfThisScreenshot(unittest.TestCase):
    """A trade one position of this screenshot is already on can't be another position's trade as well."""
    ROWS = [row("MGCZ2026", "Buy", 1, "4,100.0", "10:00:07", 1), row("MGCZ2026", "Sell", 1, "4,102.0", "10:10:00", 2),
            row("MGCZ2026", "Buy", 1, "4,103.0", "10:30:00", 3), row("MGCZ2026", "Sell", 1, "4,105.0", "10:30:40", 4)]
    FIRST = {"MGC|buy|1|4100|order:1#1": 1, "MGC|sell|1|4102|order:2#1": 1}

    def test_the_second_trade_of_a_session_is_set_to_create_half_an_hour_after_the_first(self):
        proposals, _ = proposed(self.ROWS, [trade(1, "10:00")], self.FIRST)
        first, second = proposals
        self.assertEqual((first.status, first.trade_id), (fs.IN_JOURNAL, 1))
        self.assertEqual((second.status, second.candidates, second.same_day, second.reasons),
                         (fs.UNMATCHED, [], [], ["No MGC trade in the journal near 3 Dec 10:30 am"]))
        self.assertIs(fs.latest_position(proposals)[0], second)

    def test_a_trade_the_first_position_is_only_partly_on_is_not_offered_either(self):
        proposals, _ = proposed(self.ROWS, [trade(1, "10:00")], {"MGC|buy|1|4100|order:1#1": 1})
        first, second = proposals
        self.assertEqual((first.status, first.linked), (fs.CLEAR, 1))
        self.assertEqual((second.status, second.candidates), (fs.UNMATCHED, []))
        self.assertIs(fs.latest_position(proposals)[0], second)

    def test_a_trade_that_is_nobodys_yet_is_still_offered(self):
        proposals, _ = proposed(self.ROWS, [trade(1, "10:00"), trade(2, "10:50")], self.FIRST)
        second = proposals[1]
        self.assertEqual((second.status, second.candidates), (fs.CONFIRM, [2]))
        self.assertTrue(any("20 min from the first fill" in r for r in second.reasons), second.reasons)

    def test_messages_name_a_trade_by_its_date_and_time_never_by_a_number(self):
        split = {"MGC|buy|1|4100|order:1#1": 1, "MGC|sell|1|4102|order:2#1": 2}
        (p, _second), _ = proposed(self.ROWS, [trade(1, "10:00"), trade(2, "13:00")], split)
        self.assertEqual(p.reasons, ["These fills are already split between the trade of 3 Dec 2026, 10:00 am and the "
                                     "trade of 3 Dec 2026, 1:00 pm — pick the one they belong to"])
        # a trade that has fills from an earlier screenshot on it, matched by time
        (p,), _ = proposed(ONE_TRADE, [trade(9, "10:01")], {"MGC|buy|1|4000|order:900#1": 9})
        self.assertEqual(p.reasons, ["That trade (3 Dec 2026, 10:01 am) already has fills of its own: pick it only "
                                     "if it is this trade"])


class UnreadableOrderPrice(unittest.TestCase):
    """A stop order whose price cell can't be read is there, not missing: it is said as that."""

    def test_it_is_a_named_problem_and_the_card_says_the_price_could_not_be_read(self):
        for shown in ("4,090.0 USD", "4.090,0"):
            with self.subTest(shown=shown):
                orders = [ENTRY_ORDER, stop_order(shown, time="10:00:01"), target_order("4,110.0")]
                parsed = read(ONE_TRADE, orders=orders)
                self.assertEqual(parsed.problems, [f"1 order row had a price that couldn't be read (“{shown}”), so a "
                                                   "stop loss or take profit may be missing"])
                self.assertEqual(parsed.blocks, {})                 # it stops nothing: the stop is just left blank
                (trip,) = fs.round_trips(parsed.fills, parsed.orders)
                planned = fs.planned_prices(trip, [trip], parsed.orders)
                self.assertEqual(planned.blank["stop_price"], "your Sell Stop order (cancelled 10:00:01 am) shows a price "
                                 f"that couldn't be read (“{shown}”), so the stop loss can't be taken from it")
                self.assertEqual(planned.prices["target_price"][0], 4110.0)

    def test_a_second_stop_at_an_unknown_price_is_said_beside_the_one_that_was_read(self):
        orders = [ENTRY_ORDER, stop_order("4,095.0"), stop_order("4,09x", order_id=4), target_order("4,110.0")]
        parsed = read(ONE_TRADE, orders=orders)
        (trip,) = fs.round_trips(parsed.fills, parsed.orders)
        planned = fs.planned_prices(trip, [trip], parsed.orders)
        self.assertEqual(planned.prices["stop_price"][0], 4095.0)
        self.assertTrue(any("Another stop loss order of this position shows a price that couldn't be read (“4,09x”)" in n
                            for n in planned.notes), planned.notes)

    def test_an_empty_price_cell_or_a_dash_is_just_no_price(self):
        orders = [ENTRY_ORDER | {"limitPrice": "—", "stopPrice": "-"}, target_order("4,110.0") | {"stopPrice": " "}]
        parsed = read(ONE_TRADE, orders=orders)
        self.assertEqual(parsed.problems, [])
        self.assertEqual([o.unread for o in parsed.orders], [{}, {}])

    def test_an_order_row_with_a_time_but_no_date_is_said(self):
        orders = [ENTRY_ORDER, stop_order("4,095.0") | {"time": "10:30:01"}, target_order("4,110.0")]
        parsed = read(ONE_TRADE, orders=orders)
        self.assertEqual(len(parsed.problems), 1)
        self.assertIn("1 order row showed a time without a full date", parsed.problems[0])


class PaperTradingTests(unittest.TestCase):
    """TradingView's paper account: exchange-prefixed symbols, and times taken from its Activity
    log, to the second, in the same shape as Tradovate's Update Time."""

    def test_a_paper_screenshot_reads_as_one_position(self):
        rows = [row("COMEX_MINI:MGC1!", "Sell", 2, "3812.6", "10:02:15", order_id=7100004365),
                row("COMEX_MINI:MGC1!", "Buy", 2, "3807.2", "10:18:37", order_id=7100004400)]
        orders = [order("COMEX_MINI:MGC1!", "Buy", "Limit", "10:18:37", "Filled", 7100004400, limit="3807.2"),
                  order("COMEX_MINI:MGC1!", "Buy", "Stop", "10:18:38", "Cancelled", 7100004401, stop="3816.8")]
        payload = read(rows, orders=orders)
        self.assertEqual((payload.problems, payload.blocks), ([], {}))
        self.assertEqual([shape(t) for t in fs.round_trips(payload.fills)],
                         [("MGC", "short", 2.0, 3812.6, 3807.2, True)])


    def test_a_time_zone_clash_is_said_once_not_once_per_fill(self):
        """With the chart on UTC and this PC on Sydney, every fill was also blocked as
        "dated in the future", listed before the reason that says what to do."""
        rows = [row("MGCZ2026", "Buy", 2, "4100", "10:00:00", order_id=1),
                row("MGCZ2026", "Sell", 2, "4110", "10:30:00", order_id=2)]
        payload = read(rows, zone={"kind": "offset", "minutes": 0, "shown": "UTC", "browser": "Australia/Sydney"})
        said = [why for whys in payload.blocks.values() for why in whys]
        self.assertEqual([w for w in said if "dated in the future" in w], [])
        self.assertTrue(any("time zone" in w for w in payload.blocks.get("", [])), said)
        self.assertEqual(sum("dated in the future" in p for p in payload.problems), 2)

    def test_a_rejected_orders_bracket_is_not_the_trades_stop_or_target(self):
        """A paper BTC trade: after it closed, a Sell Limit was rejected, and TradingView cancelled
        the stop and take profit it came with. They never worked, so they are not this trade's take profit, and its
        stop wasn't moved."""
        sym = "PEPPERSTONE:BTCUSD"
        rows = [row(sym, "Sell", 1, "52410.20", "11:24:22", order_id=4062576299),
                row(sym, "Buy", 1, "52385.40", "11:24:28", order_id=4062576434)]
        orders = [order(sym, "Sell", "Limit", "11:24:22", "Filled", 4062576299, limit="52398.10", tp="52163.50",
                        sl="52555.30"),
                  order(sym, "Buy", "Stop Loss", "11:24:28", "Cancelled", 4062576300, stop="52555.30"),
                  order(sym, "Buy", "Take Profit", "11:24:28", "Cancelled", 4062576301, limit="52163.50"),
                  order(sym, "Buy", "Market", "11:24:28", "Filled", 4062576434),
                  order(sym, "Sell", "Limit", "11:24:39", "Rejected", 4062576636, limit="52385.90", tp="52132.60",
                        sl="52585.70"),
                  order(sym, "Buy", "Stop Loss", "11:24:51", "Cancelled", 4062576637, stop="52585.70"),
                  order(sym, "Buy", "Take Profit", "11:24:51", "Cancelled", 4062576638, limit="52132.60")]
        parsed = read(rows, orders=orders)
        [trip] = fs.round_trips(parsed.fills, parsed.orders)
        planned = fs.planned_prices(trip, [trip], parsed.orders)
        self.assertEqual(planned.prices.get("target_price", (None,))[0], 52163.50, planned)
        self.assertEqual(planned.prices.get("stop_price", (None,))[0], 52555.30, planned)
        self.assertNotIn("stop_price", planned.moved)
        self.assertFalse(any("52585.70" in n or "52132.60" in n for n in planned.notes), planned.notes)


if __name__ == "__main__":
    unittest.main()
