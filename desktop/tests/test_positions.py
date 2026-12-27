"""The one flat-to-flat walk (positions.py): the same fills are the same trades through the screenshot import and through every CSV
format, and the ways a trade is really managed (targets replaced, stops split or merged, scaling in and out, reversing)
each stay one trade.

Run (from anywhere):
    python -I -B -X utf8 -m unittest discover -s tests -p "test_positions.py" -v

Nothing here opens the live journal: AFTERBELL_JOURNAL_DIR points at a temporary folder before any app module is imported.
Every order below is made up. The expected trades are hand arithmetic, not what the code returns today. The CSV files
use the header rows of tests/samples, with only the columns filled in that the import reads.
"""
from __future__ import annotations

import atexit
import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

CODE = Path(__file__).resolve().parents[1]
TESTS = Path(__file__).resolve().parent
TMP = Path(tempfile.mkdtemp(prefix="tj-positions-"))
atexit.register(shutil.rmtree, TMP, ignore_errors=True)

# The data folder has to be chosen before config.py is imported (it reads the environment once).
if "config" not in sys.modules:                   # else another test module of the same run got there first
    os.environ["AFTERBELL_JOURNAL_DIR"] = str(TMP)
for _p in (str(TESTS), str(CODE)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import config  # noqa: E402
import home_zone  # noqa: E402
import trader  # noqa: E402, F401

assert Path(config.DATA_DIR).resolve().is_relative_to(Path(tempfile.gettempdir()).resolve()), \
    f"config.DATA_DIR is not a temp folder: {config.DATA_DIR}"

import fill_review as fs  # noqa: E402
import positions  # noqa: E402
import trade_import as ti  # noqa: E402
from make_samples import PC_OFFSET, fifo_pairs  # noqa: E402

BUY, SELL = "buy", "sell"
FILLED, CANCELLED = "Filled", "Cancelled"
ACCOUNT, DAY = "MADE-UP-01", "2026-12-03"


def o(number: int, side: str, kind: str, qty: int, price: float, time: str, status: str = FILLED) -> tuple:
    """One order of the panel's Orders table (Sydney time); a filled one filled at its price."""
    return number, side, kind, qty, price, datetime.fromisoformat(f"{DAY} {time}"), status


def trade(direction: str, contracts: int, traded: int, entry: float, exit_: float, opened: str, closed: str) -> tuple:
    return (direction, contracts, traded, entry, exit_,
            datetime.fromisoformat(f"{DAY} {opened}"), datetime.fromisoformat(f"{DAY} {closed}"))


# What was done -> (the orders, oldest first; the trades they are)
CASES = {
    "take profit replaced by two, both hit": ([
        o(101, BUY, "Market", 2, 4100, "09:00:00"),
        o(102, SELL, "Take Profit", 2, 4110, "09:02:00", CANCELLED),
        o(104, SELL, "Limit", 1, 4105, "09:05:00"),
        o(105, SELL, "Limit", 1, 4115, "09:10:00"),
        o(103, SELL, "Stop Loss", 2, 4090, "09:10:01", CANCELLED),
    ], [trade("long", 2, 2, 4100, 4110, "09:00:00", "09:10:00")]),
    "one take profit hit, the rest stopped out": ([
        o(111, BUY, "Market", 2, 4100, "09:30:00"),
        o(112, SELL, "Take Profit", 2, 4110, "09:32:00", CANCELLED),
        o(114, SELL, "Limit", 1, 4106, "09:35:00"),
        o(113, SELL, "Stop Loss", 1, 4090, "09:40:00"),
        o(115, SELL, "Limit", 1, 4115, "09:40:01", CANCELLED),
    ], [trade("long", 2, 2, 4100, 4098, "09:30:00", "09:40:00")]),
    "stop split in two, both hit in the same second": ([
        o(121, SELL, "Limit", 2, 4100, "10:00:00"),
        o(123, BUY, "Stop Loss", 2, 4110, "10:03:00", CANCELLED),
        o(122, BUY, "Take Profit", 2, 4090, "10:04:00", CANCELLED),
        o(124, BUY, "Limit", 1, 4095, "10:10:00", CANCELLED),
        o(125, BUY, "Limit", 1, 4090, "10:10:00", CANCELLED),
        o(126, BUY, "Stop", 1, 4108, "10:10:00"),
        o(127, BUY, "Stop", 1, 4108, "10:10:00"),
    ], [trade("short", 2, 2, 4100, 4108, "10:00:00", "10:10:00")]),
    "stop split in two, hit one after the other": ([
        o(131, BUY, "Market", 2, 4100, "10:30:00"),
        o(133, SELL, "Stop Loss", 2, 4090, "10:31:00", CANCELLED),
        o(134, SELL, "Stop", 1, 4092, "10:35:00"),
        o(135, SELL, "Stop", 1, 4088, "10:37:00"),
        o(132, SELL, "Take Profit", 2, 4110, "10:37:01", CANCELLED),
    ], [trade("long", 2, 2, 4100, 4090, "10:30:00", "10:37:00")]),
    "two stops merged into one, stopped out": ([
        o(141, BUY, "Market", 2, 4100, "11:00:00"),
        o(142, SELL, "Stop Loss", 1, 4090, "11:05:00", CANCELLED),
        o(143, SELL, "Stop Loss", 1, 4085, "11:05:00", CANCELLED),
        o(144, SELL, "Stop", 2, 4092, "11:10:00"),
    ], [trade("long", 2, 2, 4100, 4092, "11:00:00", "11:10:00")]),
    "scaled in, part out, in again, all out": ([
        o(151, BUY, "Market", 1, 4100, "12:00:00"),
        o(152, BUY, "Limit", 1, 4098, "12:03:00"),
        o(153, SELL, "Limit", 1, 4106, "12:10:00"),
        o(154, BUY, "Limit", 1, 4102, "12:15:00"),
        o(155, SELL, "Limit", 2, 4109, "12:20:00"),
        o(156, SELL, "Stop", 2, 4090, "12:20:01", CANCELLED),
    ], [trade("long", 2, 3, 4100, 4108, "12:00:00", "12:20:00")]),
    "long reversed into a short by one order": ([
        o(161, BUY, "Market", 2, 4100, "13:00:00"),
        o(162, SELL, "Market", 3, 4105, "13:10:00"),
        o(163, BUY, "Limit", 1, 4101, "13:20:00"),
    ], [trade("long", 2, 2, 4100, 4105, "13:00:00", "13:10:00"),
        trade("short", 1, 1, 4105, 4101, "13:10:00", "13:20:00")]),
}


# ---- the same orders, as each source writes them ---------------------------------------------------------------

def header(sample: str) -> list[str]:
    return (TESTS / "samples" / sample).read_text(encoding="utf-8-sig").splitlines()[0].split(",")


def grouped(fmt: str, columns: list[str], rows: list[dict], delimiter: str = ",", **how) -> list[ti.Candidate]:
    lines = [delimiter.join(columns)]
    for row in rows:
        assert set(row) <= set(columns), set(row) - set(columns)
        lines.append(delimiter.join(str(row.get(name, "")) for name in columns))
    table = ti.read_table("\n".join(lines) + "\n")
    if fmt != "generic":
        assert ti.detect_format(table) == fmt
    parsed = ti.parse(table, fmt, pc_offset=PC_OFFSET, **how)
    assert not parsed.problems, parsed.problems
    return ti.build(parsed)


def filled(orders: list[tuple]) -> list[tuple]:
    return [x for x in orders if x[-1] == FILLED]


def in_pairs(orders: list[tuple]) -> list[tuple]:
    """(quantity, entry order, exit order) the way a paired report lists them."""
    done = filled(orders)
    fills = [("", ACCOUNT, "MGCZ6", side, qty, price, at) for _n, side, _kind, qty, price, at, _status in done]
    return [(qty, done[a], done[b]) for _account, _contract, qty, a, b in fifo_pairs(fills)]


def clock(at: datetime) -> str:
    return f"{at:%m/%d/%Y %H:%M:%S}"


def read_fills(orders: list[tuple]) -> list[fs.RoundTrip]:
    rows, listed = [], []
    for n, (number, side, kind, qty, price, at, status) in enumerate(reversed(orders)):   # newest first, as on screen
        cells = {"table": "table 1", "row": n, "symbol": "MGCZ2026", "side": side.title(), "qty": str(qty),
                 "status": status, "time": str(at), "orderId": str(number)}
        stop = "Stop" in kind
        listed.append(dict(cells, type=kind, limitPrice="" if stop or kind == "Market" else str(price),
                           stopPrice=str(price) if stop else ""))
        if status == FILLED:
            rows.append(dict(cells, price=str(price)))
    parsed = fs.parse_payload({
        "source": "tradingview", "readAt": f"{DAY}T05:00:00Z",
        "locale": "en-AU", "timeZone": {"kind": "offset", "minutes": 660, "shown": "UTC+11"},
        "fills": rows, "orders": listed})
    assert len(parsed.fills) == len(rows), parsed.problems
    return fs.round_trips(parsed.fills, parsed.orders)


def tradovate_fills(orders: list[tuple]) -> list[ti.Candidate]:
    return grouped("tradovate_fills", header("tradovate_fills.csv"), [
        {"Fill ID": number + 5000, "Order ID": number, "Account": ACCOUNT, "B/S": side.title(), "Quantity": qty,
         "_price": price, "Contract": "MGCZ6", "_active": "true",
         "_timestamp": f"{at - timedelta(hours=11):%Y-%m-%d %H:%M:%S}.000Z"}
        for number, side, _kind, qty, price, at, _status in filled(orders)])


def tradovate_orders(orders: list[tuple]) -> list[ti.Candidate]:
    types = {"Stop Loss": "Stop", "Take Profit": "Limit"}
    return grouped("tradovate_orders", header("tradovate_orders.csv"), [
        {"Order ID": number, "Account": ACCOUNT, "B/S": side.title(), "Quantity": qty, "Contract": "MGCZ6",
         "Type": types.get(kind, kind), "Status": "Canceled" if status == CANCELLED else status, "Timestamp": clock(at),
         **({"avgPrice": price, "filledQty": qty, "Fill Time": clock(at)} if status == FILLED else {})}
        for number, side, kind, qty, price, at, status in orders])


def _bought_and_sold(entry: tuple, exit_: tuple) -> tuple[tuple, tuple]:
    return (entry, exit_) if entry[1] == BUY else (exit_, entry)


def tradovate_performance(orders: list[tuple]) -> list[ti.Candidate]:
    return grouped("tradovate_performance", header("tradovate_performance.csv"), [
        {"symbol": "MGCZ6", "qty": qty, "buyFillId": b[0], "sellFillId": s[0], "buyPrice": b[4], "sellPrice": s[4],
         "boughtTimestamp": clock(b[5]), "soldTimestamp": clock(s[5])}
        for qty, *both in in_pairs(orders) for b, s in (_bought_and_sold(*both),)])


def tradovate_positions(orders: list[tuple]) -> list[ti.Candidate]:
    return grouped("tradovate_positions", header("tradovate_position_history.csv"), [
        {"Contract": "MGCZ6", "Account": ACCOUNT, "Paired Qty": qty, "Buy Fill ID": b[0], "Sell Fill ID": s[0],
         "Buy Price": b[4], "Sell Price": s[4], "Bought Timestamp": clock(b[5]), "Sold Timestamp": clock(s[5])}
        for qty, *both in in_pairs(orders) for b, s in (_bought_and_sold(*both),)])


def deepcharts(orders: list[tuple]) -> list[ti.Candidate]:
    return grouped("deepcharts", header("deepcharts.csv")[0].split(";"), [
        {"Symbol": "MGC", "Quantity": qty if a[1] == BUY else -qty, "Entry DT": a[5], "Entry Price": a[4],
         "Exit DT": b[5], "Exit Price": b[4]}
        for qty, a, b in in_pairs(orders)], ";", zone=ti.Zone(home_zone.name()))


def generic_fills(orders: list[tuple]) -> list[ti.Candidate]:
    names = dict(symbol="Contract", date="When", side="Side", qty="Size", price="Price", order_id="Number")
    return grouped("generic", list(names.values()), [
        {"Contract": "MGCZ6", "When": at, "Side": side, "Size": qty, "Price": price, "Number": number}
        for number, side, _kind, qty, price, at, _status in filled(orders)],
        mapping={"kind": ti.KIND_FILLS, "cols": names, "zone": home_zone.name()})


def generic_trades(orders: list[tuple]) -> list[ti.Candidate]:
    names = dict(symbol="Contract", date="In", side="Side", qty="Size", entry_price="Paid", exit_date="Out",
                 exit_price="Got")
    return grouped("generic", list(names.values()), [
        {"Contract": "MGCZ6", "In": a[5], "Side": a[1], "Size": qty, "Paid": a[4], "Out": b[5], "Got": b[4]}
        for qty, a, b in in_pairs(orders)],
        mapping={"kind": ti.KIND_TRADES, "cols": names, "zone": home_zone.name()})


ROUTES = (read_fills, tradovate_fills, tradovate_orders, tradovate_performance, tradovate_positions, deepcharts,
          generic_fills, generic_trades)


def shape(p: positions.Position) -> tuple:
    return p.direction, p.contracts, p.traded, p.entry_price, p.exit_price, p.entry_at, p.exit_at


class SameTradesWhicheverWay(unittest.TestCase):
    maxDiff = None

    def test_each_way_of_managing_a_trade_through_every_route(self):
        for name, (orders, trades) in CASES.items():
            for route in ROUTES:
                with self.subTest(case=name, route=route.__name__):
                    found = route(orders)
                    self.assertEqual([shape(p) for p in found], trades)
                    self.assertTrue(all(p.complete and p.root == "MGC" for p in found))

    def test_a_whole_day_of_them_through_every_route(self):
        orders = [x for of_case, _trades in CASES.values() for x in of_case]
        trades = [t for _orders, of_case in CASES.values() for t in of_case]
        for route in ROUTES:
            with self.subTest(route=route.__name__):
                self.assertEqual([shape(p) for p in route(orders)], trades)

    def test_the_screenshot_import_has_no_doubt_about_any_of_them(self):
        for name, (orders, trades) in CASES.items():
            with self.subTest(case=name):
                self.assertEqual([(t.doubts, t.cautions) for t in read_fills(orders)], [([], [])] * len(trades))

    def test_a_trade_still_open_is_the_same_one_too(self):
        # only these list a fill whose trade hasn't closed: a paired report has no row for it
        orders = CASES["scaled in, part out, in again, all out"][0][:4]
        for route in (read_fills, tradovate_fills, tradovate_orders, generic_fills):
            with self.subTest(route=route.__name__):
                (p,) = route(orders)
                self.assertEqual((p.direction, p.contracts, p.traded, p.entry_price, p.complete),
                                 ("long", 2, 3, 4100, False))
                self.assertEqual([f.price for f in p.exits], [4106])


# ---- the walk itself -------------------------------------------------------------------------------------------

def fill(key: str, side: str, qty: float, price: float = 4100.0, **more) -> ti.Fill:
    return ti.Fill("MGCZ6", "MGC", side, qty, price, datetime(2026, 12, 3, 9), key, **more)


class Walk(unittest.TestCase):
    def test_module_imports_only_the_standard_library_and_config(self):
        lines = (CODE / "positions.py").read_text(encoding="utf-8").splitlines()
        self.assertEqual([ln for ln in lines if ln.lstrip().startswith(("import ", "from "))],
                         ["from __future__ import annotations", "from dataclasses import dataclass, field, replace"])

    def test_nothing_in_nothing_out(self):
        self.assertEqual(positions.walk([]), [])

    def test_a_reversal_keeps_the_endings_its_fills_are_saved_under(self):
        buy, sell = fill("a", BUY, 2), fill("b", SELL, 5)
        long, short = positions.walk([buy, sell], account="A")
        self.assertEqual([(f.key, f.qty) for f in long.exits + short.entries], [("b/close", 2), ("b/open", 3)])
        self.assertEqual((long.account, long.complete, short.account, short.complete), ("A", True, "A", False))
        self.assertEqual((sell.key, sell.qty), ("b", 5), "the fill itself is left as it was")
        # the fills as they came in, each with what it did: the reversing one is in both trades
        self.assertEqual([(f.key, opened) for f, opened in long.steps], [("a", True), ("b", False)])
        self.assertEqual([(f.key, opened) for f, opened in short.steps], [("b", True)])

    def test_fractions_that_do_not_quite_add_up_are_flat(self):
        # 0.7 + 0.1 is 0.7999999999999999 to a computer, so a sell of 0.8 leaves a trace of itself
        fills = [fill("a", BUY, 0.7), fill("b", BUY, 0.1), fill("c", SELL, 0.8)]
        for noise, key in ((positions.EPS, "c"), (0.0, "c/close")):   # a CSV import; the screenshot import, as it always saved it
            with self.subTest(noise=noise):
                (p,) = positions.walk(fills, noise=noise)
                self.assertEqual((p.complete, p.exits[0].key), (True, key))


if __name__ == "__main__":
    unittest.main()
