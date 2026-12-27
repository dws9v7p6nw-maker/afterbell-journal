"""The screenshot import against a real journal file: a trade that is already in the journal is never made a second time.

Run (from anywhere):
    python -I -B -X utf8 -m unittest discover -s tests -p "test_fill_review_db.py" -v

Nothing here opens the live journal: AFTERBELL_JOURNAL_DIR points at a temporary folder before any app module is
imported, every database is a new file inside it.

Covered: trades that came from a CSV import (their fills are stored under "csv:" keys with Tradovate's order
numbers), an order first read partly filled, create() refusing at the moment of saving, and every fill key
already stored still being found.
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
from unittest import mock

CODE = Path(__file__).resolve().parents[1]
TESTS = Path(__file__).resolve().parent
ROOT = Path(tempfile.mkdtemp(prefix="tj-fill-screenshot-db-"))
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
import trade_import as ti  # noqa: E402
from db import Database, Trade  # noqa: E402

READ_AT = "2026-12-03T05:00:00Z"          # 4:00 pm on Thu 3 Dec 2026 in Sydney (UTC+11)
SYDNEY = {"kind": "offset", "minutes": 660, "shown": "UTC+11"}
DAY = "2026-12-03"
GOLD = "Micro Gold (COMEX)"                 # the journal's name for MGC (config.TV_SYMBOLS)
SAMPLES = TESTS / "samples"


def row(symbol, side, qty, price, time, order_id=None) -> dict:
    """One filled row of the Orders table, cells as text."""
    r = {"symbol": symbol, "side": side, "qty": str(qty), "price": str(price),
         "time": time if " " in time else f"{DAY} {time}", "status": "Filled", "table": "table 1"}
    if order_id is not None:
        r["orderId"] = str(order_id)
    return r


def message(rows, read_at=READ_AT) -> dict:
    return {"source": "tradingview", "readAt": read_at, "timeZone": SYDNEY,
            "locale": "en-AU", "fills": rows}


def review(db, rows, read_at=READ_AT) -> list[fs.Proposal]:
    """What the review dialog works out when it opens (fill_review_view.FillReviewDialog.__init__)."""
    parsed = fs.parse_payload(message(rows, read_at))
    in_journal, order_links = fs.journal_links(db)
    proposals = fs.propose(fs.round_trips(parsed.fills, parsed.orders), db.trades(), in_journal, order_links)
    fs.validate(proposals, parsed)
    return proposals


def csv_fill(key, side, qty, price, at, order_id, symbol="MGCZ6") -> fs.Fill:
    """One execution the way a Tradovate CSV import stores it: its own "csv:" key, the broker's order number."""
    return fs.Fill(symbol, fs.symbol_root(symbol), side, float(qty), float(price), datetime.fromisoformat(at),
                   str(order_id), at, key)


# A long 2 MGC, in at 4,100 and out at 4,110, with Tradovate's ten-digit order numbers.
ENTRY, EXIT = 7000000001, 7000000002
ONE_TRADE = [row("MGCZ2026", "Buy", 2, 4100, "10:00:00", ENTRY), row("MGCZ2026", "Sell", 2, 4110, "10:30:00", EXIT)]

_numbers = itertools.count(1)


class DbCase(unittest.TestCase):
    def setUp(self):
        folder = Path(config.DATA_DIR) / "fill-screenshot-db-tests"
        folder.mkdir(parents=True, exist_ok=True)
        self.db = Database(folder / f"journal-{os.getpid()}-{next(_numbers)}.db")
        self.addCleanup(self.db.conn.close)

    def fills(self, trade_id=None) -> list[tuple]:
        """(key, trade id, side, quantity, price, time, order number) of every stored fill, in key order."""
        where = "" if trade_id is None else f" WHERE trade_id = {int(trade_id)}"
        return [tuple(r) for r in self.db.conn.execute(
            "SELECT fill_key, trade_id, side, qty, price, filled_at, order_id FROM trade_fills" + where +
            " ORDER BY fill_key")]

    def imported(self, time="10:00", symbol=GOLD, day=DAY, entry_at=None, exit_at=None, with_exit=True) -> int:
        """ONE_TRADE as a CSV import saved it: the entry order came in as two executions."""
        entry_at = entry_at or f"{day} {time}:00"
        exit_at = exit_at or f"{day} 10:30:00"
        tid = self.db.save_trade(Trade(trade_date=day, trade_time=time, exit_time="10:30", symbol=symbol,
                                       entry_price=4100.0, exit_price=4110.0, contracts=2.0, outcome="win",
                                       amount=200.0))
        rows = [csv_fill("csv:tradovate:fill:9001", "buy", 1, 4100, entry_at, ENTRY),
                csv_fill("csv:tradovate:fill:9002", "buy", 1, 4100, entry_at, ENTRY)]
        if with_exit:
            rows.append(csv_fill("csv:tradovate:fill:9003", "sell", 2, 4110, exit_at, EXIT))
        self.db.add_trade_fills(tid, rows)
        return tid


# ---- F, F2, F3: a trade imported from a Tradovate CSV file --------------------------------------------------------

class ImportedTrade(DbCase):
    def assertAlreadyThere(self, tid):
        (p,) = review(self.db, ONE_TRADE)
        self.assertEqual((p.status, p.trade_id, p.linked, p.candidates), (fs.IN_JOURNAL, tid, tid, [tid]))
        self.assertEqual(fs.latest_position([p]), (None, ""))
        self.assertEqual(fs.older_unmatched([p]), [])
        return p

    def test_f_imported_at_the_same_time_is_already_in_the_journal(self):
        self.assertAlreadyThere(self.imported())

    def test_f2_imported_with_its_time_hours_out_was_set_to_create_a_second_copy(self):
        # a time-zone slip in the file: the trade is dated the next day, 16 hours later
        tid = self.imported("02:00", day="2026-12-04", entry_at="2026-12-04 02:00:00", exit_at="2026-12-04 02:30:00")
        self.assertAlreadyThere(tid)

    def test_f3_imported_under_the_full_size_symbol_was_set_to_create_a_second_copy(self):
        self.assertAlreadyThere(self.imported(symbol="GOLD"))

    def test_without_the_order_numbers_it_would_not_be_recognised(self):
        # what made the duplicates: by keys alone a "csv:" fill is never one of the screenshot import' own
        tid = self.imported("02:00", day="2026-12-04", entry_at="2026-12-04 02:00:00", exit_at="2026-12-04 02:30:00")
        parsed = fs.parse_payload(message(ONE_TRADE))
        (p,) = fs.propose(fs.round_trips(parsed.fills), self.db.trades(), self.db.stored_fill_keys())
        self.assertNotEqual(p.status, fs.IN_JOURNAL)
        self.assertNotEqual(p.linked, tid)

    def test_a_trade_imported_while_still_open_is_the_only_place_its_exit_can_go(self):
        tid = self.imported(with_exit=False)
        nearer = self.db.save_trade(Trade(trade_date=DAY, trade_time="10:01", symbol=GOLD))
        (p,) = review(self.db, ONE_TRADE)
        self.assertEqual((p.status, p.trade_id, p.linked, p.candidates), (fs.CLEAR, tid, tid, [tid]))
        self.assertNotIn(nearer, p.candidates)
        self.assertEqual(fs.latest_position([p]), (None, ""))

    def test_create_refuses_it_and_writes_nothing(self):
        tid = self.imported()
        before = self.fills()
        (p,) = review(self.db, ONE_TRADE)
        with self.assertRaises(ValueError) as refused:
            fs.create(self.db, p.trip)
        self.assertIn("already in your journal, on the trade of 3 Dec 2026, 10:00 am", str(refused.exception))
        self.assertIn("a second trade wasn't created", str(refused.exception))
        self.assertEqual([t.id for t in self.db.trades()], [tid])
        self.assertEqual(self.fills(), before)

    def test_applying_to_the_imported_trade_does_not_list_its_fills_twice(self):
        tid = self.imported("10:02")
        self.db.conn.execute("UPDATE trades SET exit_time = '' WHERE id = ?", (tid,))
        self.db.conn.commit()
        before = self.fills()
        (p,) = review(self.db, ONE_TRADE)
        fs.apply(self.db, tid, p.trip, {"trade_time", "exit_time"})
        t = self.db.trade(tid)
        self.assertEqual((t.trade_time, t.exit_time), ("10:00", "10:30"))
        self.assertEqual(self.fills(), before)      # the executions from the file, untouched; nothing beside them

    def test_a_row_from_the_file_is_never_rewritten_with_what_the_orders_table_shows(self):
        # One execution per order in the file, at the exact price and second; the Orders table shows 4,100 / 4,110
        # on the round second. Applying the screenshot import to the imported trade must leave the file's rows as they are.
        tid = self.db.save_trade(Trade(trade_date=DAY, trade_time="10:00", symbol=GOLD, entry_price=4100.25,
                                       contracts=2.0, outcome="win", amount=200.0))
        self.db.add_trade_fills(tid, [csv_fill("csv:tradovate:fill:9001", "buy", 2, 4100.25, f"{DAY} 10:00:03", ENTRY),
                                      csv_fill("csv:tradovate:fill:9003", "sell", 2, 4110.5, f"{DAY} 10:30:07", EXIT)])
        before = self.fills()
        self.assertEqual([(f[3], f[4], f[5]) for f in before],
                         [(2.0, 4100.25, "2026-12-03 10:00:03"), (2.0, 4110.5, "2026-12-03 10:30:07")])
        (p,) = review(self.db, ONE_TRADE)
        self.assertEqual((p.status, p.linked), (fs.IN_JOURNAL, tid))
        notes = fs.apply(self.db, tid, p.trip, {"exit_time"})
        self.assertEqual(self.fills(), before)
        self.assertFalse(any("left exactly" in n for n in notes), notes)   # nothing to say: that is how it should be

    def test_another_market_with_the_same_order_numbers_is_not_this_trade(self):
        tid = self.db.save_trade(Trade(trade_date=DAY, trade_time="10:00", symbol="Micro E-mini NASDAQ (MNQ)"))
        self.db.add_trade_fills(tid, [
            csv_fill("csv:tradovate:fill:9001", "buy", 2, 25600, f"{DAY} 10:00:00", ENTRY, "MNQZ6"),
            csv_fill("csv:tradovate:fill:9003", "sell", 2, 25610, f"{DAY} 10:30:00", EXIT, "MNQZ6")])
        (p,) = review(self.db, ONE_TRADE)
        self.assertEqual((p.status, p.linked), (fs.UNMATCHED, None))
        self.assertIs(fs.latest_position([p])[0], p)


class RealTradovateFile(DbCase):
    """tests/samples/tradovate_fills.csv imported for real, then the same orders read by the screenshot import."""
    ACCOUNT = "DEMO-25K-01"

    def test_every_trade_of_an_imported_file_is_already_in_the_journal(self):
        pv = ti.preview(ti.read_table(SAMPLES / "tradovate_fills.csv"), "tradovate_fills", self.db, pc_offset=660)
        saved = ti.save(self.db, pv.candidates, backup=False)
        self.assertEqual(saved.failed, [])
        mine = sorted(c.saved_id for c in pv.candidates if c.account == self.ACCOUNT and c.saved_id is not None)
        self.assertGreaterEqual(len(mine), 6)
        # What TradingView's Orders table shows for those trades: one row an order, the quantity filled in all and
        # the average price, the time of its last execution. (A reversal's order sits on two trades.)
        orders: dict[tuple, list] = {}
        for tid in mine:
            for r in self.db.trade_fills(tid):
                self.assertTrue(r["fill_key"].startswith("csv:"))
                self.assertTrue(r["order_id"])
                orders.setdefault((r["order_id"], r["symbol"], r["side"]), []).append(r)
        rows = []
        for (order_id, symbol, side), parts in orders.items():
            qty = sum(r["qty"] for r in parts)
            price = sum(r["qty"] * r["price"] for r in parts) / qty
            rows.append(row(symbol, side.title(), f"{qty:g}", repr(round(price, 6)),
                            max(r["filled_at"] for r in parts), order_id))
        before = self.fills()
        proposals = review(self.db, rows, "2026-12-06T05:00:00Z")
        self.assertEqual(len(proposals), len(mine))
        self.assertEqual([p.status for p in proposals], [fs.IN_JOURNAL] * len(mine), [p.reasons for p in proposals])
        self.assertEqual(sorted(p.trade_id for p in proposals), mine)
        self.assertEqual(fs.latest_position(proposals), (None, ""))
        self.assertEqual(fs.older_unmatched(proposals), [])
        for p in proposals:
            with self.subTest(position=fs.describe_position(p.trip)), self.assertRaises(ValueError):
                fs.create(self.db, p.trip)
        self.assertEqual(len(self.db.trades()), len(saved.trade_ids))
        self.assertEqual(self.fills(), before)


class FillsReportAndSync(DbCase):
    """The same orders as Tradovate's Fills report lists them (execution by execution) and as TradingView's Orders
    table does (one row an order): whichever comes first, the other one finds the trades already there."""
    # (order, side, time, the executions: quantity and price)
    WHOLE = [(1, "Buy", "12:00:00", [(2, 25600)]), (2, "Sell", "12:10:00", [(2, 25610)])]
    IN_PIECES = [(1, "Buy", "12:00:00", [(1, 25600), (1, 25601)]), (2, "Sell", "12:10:00", [(1, 25610), (1, 25612)])]
    REVERSING = [(1, "Buy", "12:00:00", [(1, 25600)]), (2, "Sell", "12:10:00", [(2, 25610)]),
                 (3, "Buy", "12:20:00", [(2, 25605)]), (4, "Sell", "12:30:00", [(1, 25615)])]
    REVERSING_IN_PIECES = [(1, "Buy", "12:00:00", [(1, 25600)]), (2, "Sell", "12:10:00", [(1, 25610), (1, 25610)]),
                           (3, "Buy", "12:20:00", [(1, 25605), (1, 25605)]), (4, "Sell", "12:30:00", [(1, 25615)])]
    PIECE_ACROSS = [(1, "Buy", "12:00:00", [(1, 25600)]), (2, "Sell", "12:10:00", [(2, 25610), (1, 25610)]),
                    (3, "Buy", "12:20:00", [(1, 25605), (1, 25605)])]
    CASES = {"whole orders": (WHOLE, 1), "orders filled in pieces": (IN_PIECES, 1), "reversing orders": (REVERSING, 3),
             "reversing orders filled in pieces": (REVERSING_IN_PIECES, 3),
             "a reversing order with one piece on both trades": (PIECE_ACROSS, 2)}
    ACCOUNT = "DEMO-25K-01"

    def orders_table(self, orders) -> list[dict]:
        return [row("MNQZ2026", side, sum(q for q, _p in parts),
                    repr(sum(q * p for q, p in parts) / sum(q for q, _p in parts)), at, 700000000000 + n)
                for n, side, at, parts in orders]

    def fills_report(self, orders, account_id=None) -> ti.Preview:
        lines = ["_id,_orderId,_timestamp,_action,_qty,_price,_active,Account,Contract,Product"]
        for n, side, at, parts in orders:
            utc = datetime.fromisoformat(f"{DAY} {at}") - timedelta(hours=11)
            lines += [f"{700000009000 + 10 * n + i},{700000000000 + n},{utc:%Y-%m-%d %H:%M:%S}.000Z,"
                      f"{int(side == 'Sell')},{q},{p},true,{self.ACCOUNT},MNQZ6,MNQ" for i, (q, p) in enumerate(parts)]
        return ti.preview(ti.read_table("\n".join(lines) + "\n", name="Fills.csv"), "tradovate_fills", self.db,
                          pc_offset=660, account_ids={self.ACCOUNT: account_id} if account_id else None)

    def test_imported_first_sync_finds_every_trade_and_adds_nothing(self):
        for name, (orders, trades) in self.CASES.items():
            with self.subTest(case=name):
                self.setUp()          # a new journal
                saved = ti.save(self.db, self.fills_report(orders).candidates, backup=False)
                self.assertEqual((len(saved.trade_ids), saved.failed), (trades, []))
                before = self.fills()
                proposals = review(self.db, self.orders_table(orders))
                self.assertEqual([(p.status, p.trade_id) for p in proposals],
                                 [(fs.IN_JOURNAL, tid) for tid in saved.trade_ids])
                for p in proposals:
                    with self.assertRaises(ValueError):
                        fs.create(self.db, p.trip)
                    fs.apply(self.db, p.trade_id, p.trip, set())
                self.assertEqual(self.fills(), before)
                self.assertEqual(len(self.db.trades()), trades)

    def test_synced_first_an_import_finds_every_trade_even_for_another_account(self):
        for name, (orders, trades) in self.CASES.items():
            with self.subTest(case=name):
                self.setUp()          # a new journal
                made = [fs.create(self.db, p.trip)[0] for p in review(self.db, self.orders_table(orders))]
                self.assertEqual(len(made), trades)
                found = self.fills_report(orders, account_id=2).candidates
                self.assertEqual([(c.status, c.duplicate_of, c.include) for c in found],
                                 [(ti.DUPLICATE, tid, False) for tid in made])

    def test_the_part_of_a_reversal_not_in_the_journal_is_still_new(self):
        # only the first trade is there: the order it was closed by also opened the second, which nothing holds
        for name in ("reversing orders", "reversing orders filled in pieces"):
            orders = self.CASES[name][0]
            with self.subTest(case=name, first="import"):
                self.setUp()          # a new journal
                (tid,) = ti.save(self.db, self.fills_report(orders).candidates[:1], backup=False).trade_ids
                proposals = review(self.db, self.orders_table(orders))
                self.assertEqual([p.linked for p in proposals], [tid, None, None])
            with self.subTest(case=name, first="sync"):
                self.setUp()          # a new journal
                first, *_rest = review(self.db, self.orders_table(orders))
                tid, _notes = fs.create(self.db, first.trip)
                found = self.fills_report(orders, account_id=2).candidates
                self.assertEqual([(c.status, c.duplicate_of) for c in found],
                                 [(ti.DUPLICATE, tid), (ti.NEW, None), (ti.NEW, None)])

    def test_what_a_fill_does_is_only_known_when_the_first_fill_is(self):
        tid = self.db.save_trade(Trade(trade_date=DAY, trade_time="10:00", symbol=GOLD))
        self.db.add_trade_fills(tid, [csv_fill("csv:x:1", "buy", 1, 4100, f"{DAY} 10:00:00", ""),
                                      csv_fill("csv:x:2", "sell", 1, 4110, f"{DAY} 10:30:00", EXIT)])
        (closing,) = fs.journal_links(self.db)[1][str(EXIT)]
        self.assertIsNone(closing.opens)      # the opening fill has no order number, so it isn't among these
        with self.db.conn:
            self.db.conn.execute("UPDATE trade_fills SET order_id = ? WHERE fill_key = 'csv:x:1'", (str(ENTRY),))
        links = fs.journal_links(self.db)[1]
        self.assertEqual((links[str(ENTRY)][0].opens, links[str(EXIT)][0].opens), (True, False))


class ExitsOf(DbCase):
    """What the Journal's Partials section shows of how a closed trade went (fill_review.exits_of), from the fills kept
    with it."""

    def test_fills_whose_orders_were_never_tracked_still_show_the_exits_with_no_stop(self):
        tid = self.imported()
        self.assertIsNone(self.db.track(tid), "nothing tracked: the fills alone say it")
        track = fs.exits_of(self.db, self.db.trade(tid))
        self.assertEqual([(x.key, x.price, x.qty, x.at, x.pnl, x.r, x.side, x.order_id) for x in track.exits],
                         [("csv:tradovate:fill:9003", 4110.0, 2.0, datetime(2026, 12, 3, 10, 30), 200.0, None, "sell",
                           str(EXIT))])
        self.assertEqual((track.stop, track.state, track.method, track.risk, track.size),
                         (None, "unclear", "the orders weren’t kept", None, "2 from 4100"))

    def test_nothing_when_the_fills_aren_t_one_whole_closed_position(self):
        no_exit = self.imported(with_exit=False)
        self.assertIsNone(fs.exits_of(self.db, self.db.trade(no_exit)))
        same_second = self.db.save_trade(Trade(trade_date=DAY, trade_time="11:00", exit_time="11:00", symbol=GOLD,
                                               outcome="win", amount=20.0))
        self.db.add_trade_fills(same_second, [csv_fill("csv:x:1", "buy", 1, 4100, f"{DAY} 11:00:00", ""),
                                              csv_fill("csv:x:2", "sell", 1, 4110, f"{DAY} 11:00:00", "")])
        self.assertEqual(len(self.fills(same_second)), 2)
        self.assertIsNone(fs.exits_of(self.db, self.db.trade(same_second)), "which came first isn't known")
        self.assertIsNone(fs.exits_of(self.db, Trade(trade_date=DAY, outcome="win")), "not saved yet")
        still_open = self.db.trade(self.imported(time="12:00"))
        still_open.is_open = True
        self.assertIsNone(fs.exits_of(self.db, still_open))


class SavedWholeReadAsHalves(DbCase):
    """Made-up fills. Two orders filled in the same second. They were saved in order of their numbers, as one long trade;
    the table lists them the other way round, which makes three trades of the same fills. All of it is in the journal."""
    BUY, SELL = 700000000102, 700000000104
    TABLE = [row("MGCZ2026", "Sell", 1, 4108, "10:20:00", 700000000106), row("MGCZ2026", "Buy", 2, 4104, "10:10:00", BUY),
             row("MGCZ2026", "Sell", 2, 4105, "10:10:00", SELL), row("MGCZ2026", "Buy", 1, 4100, "10:00:00", 700000000101),
             row("MGCZ2026", "Sell", 1, 4095, "09:30:00", 700000000092), row("MGCZ2026", "Sell", 1, 4095, "09:30:00", 700000000091),
             row("MGCZ2026", "Buy", 2, 4090, "09:00:00", 700000000090)]

    def saved(self, key, orders=True) -> int:
        """The four later fills on one trade, each whole, under the keys `key` gives them."""
        tid = self.db.save_trade(Trade(trade_date=DAY, trade_time="10:00", symbol=GOLD, entry_price=4102.67,
                                       exit_price=4106.0, contracts=3.0, outcome="win", amount=100.0))
        fills = fs.parse_payload(message(self.rows(orders))).fills[-4:]
        for f in fills:
            f.key = key(f)
        self.db.add_trade_fills(tid, fills)
        return tid

    def rows(self, orders=True) -> list[dict]:
        return self.TABLE if orders else [{k: v for k, v in r.items() if k != "orderId"} for r in self.TABLE]

    def test_none_of_it_is_new(self):
        for name, key, orders in (("by the screenshot import", lambda f: f.key, True),
                                  ("from a CSV file", lambda f: f"csv:tradovate:order:{f.order_id}", True),
                                  ("with no order numbers", lambda f: f.key, False)):
            with self.subTest(name):
                self.setUp()          # a new journal
                tid = self.saved(key, orders)
                before = self.fills()
                _first, *rest = review(self.db, self.rows(orders))
                self.assertEqual([(p.trip.direction, p.status, p.trade_id) for p in rest],
                                 [("long", fs.IN_JOURNAL, tid), ("short", fs.IN_JOURNAL, tid), ("long", fs.IN_JOURNAL, tid)])
                for p in rest:
                    with self.assertRaises(ValueError):
                        fs.create(self.db, p.trip)
                    fs.apply(self.db, tid, p.trip, set())
                self.assertEqual(self.fills(), before)

    def test_an_order_saved_only_in_part_leaves_the_rest_new(self):
        tid = self.db.save_trade(Trade(trade_date=DAY, trade_time="10:00", symbol=GOLD))
        self.db.add_trade_fills(tid, [csv_fill("csv:x:1", "buy", 1, 4100, f"{DAY} 10:00:00", 700000000101),
                                      csv_fill("csv:x:2", "sell", 1, 4105, f"{DAY} 10:10:00", self.SELL)])
        self.assertEqual([p.linked for p in review(self.db, self.TABLE)], [None, tid, None, None])


class PerformanceReport(DbCase):
    """Tradovate's Performance report has fill numbers but no order numbers: a trade imported from it is asked about,
    and picking it must not list its fills twice."""

    def picked(self, rows, tid, read_at="2026-12-02T05:00:00Z"):
        (p,) = review(self.db, rows, read_at)
        self.assertEqual((p.status, p.linked), (fs.CONFIRM, None))
        self.assertIn(tid, p.candidates)
        fs.apply(self.db, tid, p.trip, set())

    def test_picking_the_imported_trade_keeps_its_fills_once_and_it_is_recognised_from_then_on(self):
        pv = ti.preview(ti.read_table(SAMPLES / "tradovate_performance.csv"), "tradovate_performance", self.db,
                        pc_offset=660)
        first = next(c for c in pv.candidates if c.entry_price == 25600.0)
        saved = ti.save(self.db, [first], backup=False)
        (tid,) = saved.trade_ids
        self.assertEqual(saved.failed, [])
        before = self.fills()
        self.assertEqual([f[6] for f in before], ["", ""])
        rows = [row("MNQZ2026", "Buy", 2, 25600, "2026-12-01 01:35:10", 700000000100),
                row("MNQZ2026", "Sell", 2, 25630.5, "2026-12-01 01:52:40", 700000000121)]
        self.picked(rows, tid)
        after = self.fills()
        self.assertEqual([f[:6] for f in after], [f[:6] for f in before])       # the file's own rows, nothing beside them
        self.assertEqual([f[6] for f in after], ["700000000100", "700000000121"])
        (again,) = review(self.db, rows, "2026-12-02T05:00:00Z")
        self.assertEqual((again.status, again.trade_id), (fs.IN_JOURNAL, tid))

    def from_file(self, fills) -> int:
        tid = self.db.save_trade(Trade(trade_date=DAY, trade_time="10:00", symbol=GOLD))
        self.db.add_trade_fills(tid, [csv_fill(f"csv:tradovate:fill:{n}", side, q, p, f"{DAY} {at}", "")
                                      for n, (side, q, p, at) in enumerate(fills)])
        return tid

    def test_picking_the_imported_trade_keeps_its_fills_once_and_it_is_recognised_from_then_on(self):
        tid = self.from_file([("buy", 2, 4100, "10:00:00"), ("sell", 2, 4110, "10:30:00")])
        before = self.fills()
        self.picked(ONE_TRADE, tid, READ_AT)
        after = self.fills()
        self.assertEqual([f[:6] for f in after], [f[:6] for f in before])       # the file's own rows, nothing beside them
        self.assertEqual([f[6] for f in after], [str(ENTRY), str(EXIT)])
        (again,) = review(self.db, ONE_TRADE)
        self.assertEqual((again.status, again.trade_id), (fs.IN_JOURNAL, tid))

    FILE = [("buy", 1, 4100, "10:00:00"), ("buy", 1, 4102, "10:00:00"), ("buy", 1, 4104, "10:05:00"),
            ("sell", 3, 4110, "10:30:00")]

    def test_two_entry_orders_each_get_their_own_number(self):
        tid = self.from_file(self.FILE)
        self.picked([row("MGCZ2026", "Buy", 2, 4101, "10:00:00", 7000000021),
                     row("MGCZ2026", "Buy", 1, 4104, "10:05:00", 7000000022),
                     row("MGCZ2026", "Sell", 3, 4110, "10:30:00", 7000000023)], tid, READ_AT)
        self.assertEqual([f[6] for f in self.fills()], ["7000000021", "7000000021", "7000000022", "7000000023"])

    def test_orders_that_cant_be_told_apart_get_no_number_and_nothing_is_doubled(self):
        tid = self.from_file(self.FILE)
        rows = [row("MGCZ2026", "Buy", 2, 4103, "10:00:00", 7000000021),      # not the first two rows' average
                row("MGCZ2026", "Buy", 1, 4100, "10:05:00", 7000000022),
                row("MGCZ2026", "Sell", 3, 4110, "10:30:00", 7000000023)]
        self.picked(rows, tid, READ_AT)
        self.assertEqual([f[6] for f in self.fills()], ["", "", "", "7000000023"])
        (again,) = review(self.db, rows)
        self.assertEqual(again.linked, tid)
        fs.apply(self.db, tid, again.trip, set())
        self.assertEqual(len(self.fills()), 4)

    def test_an_average_price_shown_rounded_is_still_the_same_order(self):
        for shown in (4100.07, 4100.1):                                       # really 4100.0667
            with self.subTest(shown=shown):
                self.setUp()          # a new journal
                tid = self.from_file([("buy", 1, 4100, "10:00:00"), ("buy", 1, 4100.1, "10:00:00"),
                                      ("buy", 1, 4100.1, "10:00:00"), ("sell", 3, 4110, "10:30:00")])
                self.picked([row("MGCZ2026", "Buy", 3, shown, "10:00:00", ENTRY),
                             row("MGCZ2026", "Sell", 3, 4110, "10:30:00", EXIT)], tid, READ_AT)
                self.assertEqual([f[6] for f in self.fills()], [str(ENTRY)] * 3 + [str(EXIT)])

    def test_no_order_numbers_on_either_side(self):
        tid = self.from_file(self.FILE)
        before = self.fills()
        rows = [row("MGCZ2026", "Buy", 3, 4102, "10:00:00"), row("MGCZ2026", "Sell", 3, 4110, "10:30:00")]
        self.picked(rows, tid, READ_AT)
        self.assertEqual(self.fills(), before)

    def test_fills_the_file_does_not_have_are_still_added(self):
        for name, side in (("another size", [("buy", 2, 4100, "10:00:00")]),
                           ("another price", [("buy", 3, 4101, "10:00:00")])):
            with self.subTest(case=name):
                self.setUp()          # a new journal
                tid = self.from_file(side)
                self.picked([row("MGCZ2026", "Buy", 3, 4100, "10:00:00", ENTRY),
                             row("MGCZ2026", "Sell", 3, 4110, "10:30:00", EXIT)], tid, READ_AT)
                self.assertEqual(len(self.fills()), 3)


# ---- create(): checked again at the moment of saving ---------------------------------------------------------------

class CreateRefuses(DbCase):
    def trip(self, rows=ONE_TRADE) -> fs.RoundTrip:
        (trip,) = fs.round_trips(fs.parse_payload(message(rows)).fills)
        return trip

    def assertRefused(self, trip, trades: int):
        before = self.fills()
        with self.assertRaises(ValueError) as refused:
            fs.create(self.db, trip)
        self.assertIn("already in your journal", str(refused.exception))
        self.assertEqual(len(self.db.trades()), trades)
        self.assertEqual(self.fills(), before)

    def test_a_position_that_is_not_in_the_journal_is_created(self):
        tid, _notes = fs.create(self.db, self.trip())
        self.assertEqual([t.id for t in self.db.trades()], [tid])
        self.assertEqual([f[0] for f in self.fills()], [f"MGC|buy|2|4100|order:{ENTRY}#1", f"MGC|sell|2|4110|order:{EXIT}#1"])

    def test_the_same_position_twice(self):
        # two review windows open on the same fills, or Apply pressed after another screenshot already made the trade
        trip = self.trip()
        fs.create(self.db, trip)
        self.assertRefused(trip, 1)

    def test_one_fill_of_it_linked_by_order_number_only(self):
        # the entry was read when 1 of the 2 had filled: another key, the same order
        tid = self.db.save_trade(Trade(trade_date=DAY, trade_time="10:00", symbol=GOLD))
        self.db.add_trade_fills(tid, fs.parse_payload(message(
            [row("MGCZ2026", "Buy", 1, 4100, "10:00:00", ENTRY)])).fills)
        self.assertRefused(self.trip(), 1)

    def test_no_order_numbers_the_same_fills_again(self):
        rows = [row("MGCZ2026", "Buy", 2, 4100, "10:00:00"), row("MGCZ2026", "Sell", 2, 4110, "10:30:00")]
        fs.create(self.db, self.trip(rows))
        self.assertRefused(self.trip(rows), 1)

    def test_the_same_small_order_numbers_on_another_day_are_another_trade(self):
        day_one = [row("MGCZ2026", "Buy", 2, 4100, "10:00:00", 1), row("MGCZ2026", "Sell", 2, 4110, "10:30:00", 2)]
        later = [row("MGCZ2026", "Buy", 2, 4120, "2026-12-07 10:00:00", 1),
                 row("MGCZ2026", "Sell", 2, 4125, "2026-12-07 10:30:00", 2)]
        first, _ = fs.create(self.db, self.trip(day_one))
        (trip,) = fs.round_trips(fs.parse_payload(message(later, "2026-12-07T05:00:00Z")).fills)
        second, _ = fs.create(self.db, trip)
        self.assertNotEqual(first, second)
        self.assertEqual(len(self.fills()), 4)

    def test_the_two_halves_of_a_reversal_are_two_trades(self):
        rows = [row("MGCZ2026", "Buy", 1, 4100, "10:00:00", 7000000011), row("MGCZ2026", "Sell", 2, 4110, "10:30:00", 7000000012),
                row("MGCZ2026", "Buy", 1, 4104, "10:40:00", 7000000013)]
        long, short = fs.round_trips(fs.parse_payload(message(rows)).fills)
        first, _ = fs.create(self.db, long)
        second, _ = fs.create(self.db, short)      # shares order ...12 with the first: its other half
        self.assertNotEqual(first, second)
        self.assertEqual([p.status for p in review(self.db, rows)], [fs.IN_JOURNAL, fs.IN_JOURNAL])
        for trip in (long, short):
            self.assertRefused(trip, 2)


# ---- H: an order first read partly filled, then completely filled ----------------------------------------------------

class PartlyFilledOrder(DbCase):
    PART = [row("MGCZ2026", "Buy", "1/2", 4100, "10:00:00", ENTRY)]
    WHOLE = [row("MGCZ2026", "Buy", 2, "4,100.5", "10:00:20", ENTRY), row("MGCZ2026", "Sell", 2, 4110, "10:30:00", EXIT)]
    OLD_KEY, NEW_KEY = f"MGC|buy|1|4100|order:{ENTRY}#1", f"MGC|buy|2|4100.5|order:{ENTRY}#1"

    def read_while_part_filled(self) -> int:
        tid = self.db.save_trade(Trade(trade_date=DAY, trade_time="10:00", symbol=GOLD))
        (p,) = review(self.db, self.PART)
        # still open, so it is asked about; the trade is picked by hand
        self.assertEqual((p.status, p.candidates, p.trip.contracts, p.trip.complete), (fs.CONFIRM, [tid], 1.0, False))
        fs.apply(self.db, tid, p.trip, {"entry_price", "contracts"})
        self.assertEqual(self.fills(), [(self.OLD_KEY, tid, "buy", 1.0, 4100.0, "2026-12-03 10:00:00", str(ENTRY))])
        return tid

    def test_the_key_changes_but_it_is_the_same_trade(self):
        tid = self.read_while_part_filled()
        self.db.save_trade(Trade(trade_date=DAY, trade_time="10:01", symbol=GOLD))   # nearer in time, not its trade
        (p,) = review(self.db, self.WHOLE)
        self.assertEqual(p.trip.entries[0].key, self.NEW_KEY)
        self.assertEqual((p.status, p.trade_id, p.linked, p.candidates), (fs.CLEAR, tid, tid, [tid]))

    def test_the_stored_fill_is_brought_up_to_date_never_added_twice(self):
        tid = self.read_while_part_filled()
        (p,) = review(self.db, self.WHOLE)
        fs.apply(self.db, tid, p.trip, {"entry_price", "exit_price", "contracts", "exit_time"})
        self.assertEqual(self.fills(), [
            (self.OLD_KEY, tid, "buy", 2.0, 4100.5, "2026-12-03 10:00:20", str(ENTRY)),      # same row, same key
            (f"MGC|sell|2|4110|order:{EXIT}#1", tid, "sell", 2.0, 4110.0, "2026-12-03 10:30:00", str(EXIT))])
        t = self.db.trade(tid)
        self.assertEqual((t.entry_price, t.exit_price, t.contracts), (4100.5, 4110.0, 2.0))
        # the next screenshot: nothing new, under the old key form and the new one alike
        (again,) = review(self.db, self.WHOLE)
        self.assertEqual((again.status, again.trade_id), (fs.IN_JOURNAL, tid))
        fs.apply(self.db, tid, again.trip, set())
        self.assertEqual(len(self.fills()), 2)
        with self.assertRaises(ValueError):
            fs.create(self.db, again.trip)

    def test_two_real_fills_of_one_order_are_both_kept(self):
        # a table that lists each execution: the same order number on two rows at two prices
        tid = self.read_while_part_filled()
        rows = [row("MGCZ2026", "Buy", 1, 4100, "10:00:00", ENTRY), row("MGCZ2026", "Buy", 1, 4101, "10:00:20", ENTRY),
                row("MGCZ2026", "Sell", 2, 4110, "10:30:00", EXIT)]
        (p,) = review(self.db, rows)
        self.assertEqual((p.status, p.trade_id), (fs.CLEAR, tid))
        fs.apply(self.db, tid, p.trip, set())
        self.assertEqual([(f[0], f[3], f[4]) for f in self.fills()],
                         [(self.OLD_KEY, 1.0, 4100.0), (f"MGC|buy|1|4101|order:{ENTRY}#1", 1.0, 4101.0),
                          (f"MGC|sell|2|4110|order:{EXIT}#1", 2.0, 4110.0)])

    def test_a_fill_on_another_trade_is_never_moved_or_changed(self):
        tid = self.read_while_part_filled()
        other = self.db.save_trade(Trade(trade_date=DAY, trade_time="10:30", symbol=GOLD))
        (p,) = review(self.db, self.WHOLE)
        notes = fs.apply(self.db, other, p.trip, set())      # chosen by hand against what the review offered
        self.assertEqual(self.fills(tid), [(self.OLD_KEY, tid, "buy", 1.0, 4100.0, "2026-12-03 10:00:00", str(ENTRY))])
        self.assertEqual([f[0] for f in self.fills(other)], [f"MGC|sell|2|4110|order:{EXIT}#1"])
        # and it is said, not skipped without a word
        self.assertEqual(notes[-1], "1 fill of this position is already in the journal under its order number (on "
                                    "another trade, or in more than one piece) and was left exactly as it is.")


# ---- applying to a trade --------------------------------------------------------------------------------------------

class Applying(DbCase):
    def test_all_of_it_is_saved_or_nothing(self):
        tid = self.db.save_trade(Trade(trade_date=DAY, trade_time="10:00", symbol=GOLD))
        before = self.db.trade(tid)
        (p,) = review(self.db, ONE_TRADE)
        with mock.patch.object(Database, "save_track", side_effect=RuntimeError("the disk is full")):
            with self.assertRaisesRegex(RuntimeError, "the disk is full"):
                fs.apply(self.db, tid, p.trip, {"entry_price", "exit_price"})
        self.assertEqual((self.db.trade(tid), self.fills()), (before, []))
        fs.apply(self.db, tid, p.trip, {"entry_price", "exit_price"})
        self.assertEqual((self.db.trade(tid).entry_price, len(self.fills(tid))), (4100.0, 2))

    def test_a_short_order_number_that_came_round_again_closes_nothing(self):
        # Order 1 opened the trade that is open. A day later another order 1 opened another position.
        tid = self.db.save_trade(Trade(trade_date=DAY, trade_time="10:00", symbol=GOLD, entry_price=4100.0,
                                       contracts=2.0, is_open=True))
        fs.link_fills(self.db, tid, fs.parse_payload(message([row("MGCZ2026", "Buy", 2, 4100, "10:00:00", 1)])).fills)
        rows = [row("MGCZ2026", "Buy", 2, 4150, "2026-12-04 10:00:00", 1),
                row("MGCZ2026", "Sell", 2, 4160, "2026-12-04 10:30:00", 2)]
        (trip,) = fs.round_trips(fs.parse_payload(message(rows, "2026-12-04T05:00:00Z")).fills)
        with self.assertRaisesRegex(ValueError, "it is another trade"):
            fs.apply(self.db, tid, trip, set())
        self.assertTrue(self.db.trade(tid).is_open)


# ---- every key already stored is still found -------------------------------------------------------------------------

class StoredKeys(DbCase):
    def test_every_stored_key_form_is_recognised_and_left_as_it_is(self):
        tid = self.db.save_trade(Trade(trade_date=DAY, trade_time="10:00", symbol=GOLD))
        other = self.db.save_trade(Trade(trade_date=DAY, trade_time="11:00", symbol=GOLD))
        stored = [("MGC|buy|2|4100|order:1#1", tid, "buy", "1"),                     # an order number
                  ("MGC|sell|2|4110|order:2#1", tid, "sell", "2"),
                  ("MGC|buy|1|4120|2026-12-03T11:00:00|#1", other, "buy", ""),       # no Order ID column
                  ("MGC|sell|3|4125|order:4#1/close", other, "sell", "4"),           # a reversal's closing part...
                  ("MGC|sell|3|4125|order:4#1/open", other, "sell", "4")]            # ...and (here) its opening part
        with self.db.conn:
            self.db.conn.executemany(
                "INSERT INTO trade_fills (trade_id, fill_key, symbol, side, qty, price, filled_at, order_id) "
                "VALUES (?, ?, 'MGCZ2026', ?, 1, 1, '2026-12-03 10:00:00', ?)",
                [(t, k, side, oid) for k, t, side, oid in stored])
        rows = [row("MGCZ2026", "Buy", 2, 4100, "10:00:00", 1), row("MGCZ2026", "Sell", 2, 4110, "10:30:00", 2),
                row("MGCZ2026", "Buy", 1, 4120, "11:00:00"), row("MGCZ2026", "Sell", 3, 4125, "11:10:00", 4),
                row("MGCZ2026", "Buy", 2, 4121, "11:20:00", 5)]
        before = self.fills()
        proposals = review(self.db, rows)
        self.assertEqual([(p.status, p.trade_id, p.linked) for p in proposals],
                         [(fs.IN_JOURNAL, tid, tid), (fs.IN_JOURNAL, other, other), (fs.CLEAR, other, other)])
        fs.apply(self.db, other, proposals[2].trip, set())
        new_row = ("MGC|buy|2|4121|order:5#1", other, "buy", 2.0, 4121.0, "2026-12-03 11:20:00", "5")
        self.assertEqual(self.fills(), sorted(before + [new_row]))     # only the new fill; nothing moved or changed
        self.assertEqual([p.status for p in review(self.db, rows)], [fs.IN_JOURNAL] * 3)
        for p in proposals:
            with self.subTest(position=fs.describe_position(p.trip)), self.assertRaises(ValueError):
                fs.create(self.db, p.trip)
        self.assertEqual(len(self.db.trades()), 2)


if __name__ == "__main__":
    unittest.main()
