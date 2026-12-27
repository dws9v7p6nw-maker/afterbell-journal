"""The table facts that come with the fills (whether the Orders table had finished loading, rows that were skipped,
the Orders view), what the journal makes of them, and what the review window says about them.

Nothing here touches the live journal: the data folder is a fresh temp folder (set before any app module is
imported) and every database is a new file inside it. Message boxes are stubs, and exec() / show() are never called
on a dialog.

Run:  python -I -B -X utf8 -m unittest discover -s tests -p "test_fill_review_tables.py" -v
"""
from __future__ import annotations

import atexit
import itertools
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

CODE = Path(__file__).resolve().parents[1]
TESTS = CODE / "tests"

# ---- the environment, BEFORE any app module is imported -----------------------------------------------------
_TEMP_ROOT = Path(tempfile.gettempdir()).resolve()
if "config" in sys.modules:
    # Another test file in the same run imported the app first, so the data folder is already decided. That is
    # only acceptable when it is a throwaway folder; this file then keeps to its own sub-folder of the temp dir.
    _DATA = Path(sys.modules["config"].DATA_DIR).resolve()
    if _TEMP_ROOT not in _DATA.parents:
        raise RuntimeError(f"refusing to run: the journal's data folder is {_DATA}, not a temp folder")
    WORK = Path(tempfile.mkdtemp(prefix="tj-fill-screenshot-tables-")).resolve()
    _OWN_DATA_DIR = False
else:
    WORK = Path(tempfile.mkdtemp(prefix="tj-fill-screenshot-tables-")).resolve()
    os.environ["AFTERBELL_JOURNAL_DIR"] = str(WORK)
    _OWN_DATA_DIR = True
atexit.register(shutil.rmtree, str(WORK), True)

for _p in (str(TESTS), str(CODE)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import config  # noqa: E402
import trader  # noqa: E402, F401

if Path(config.__file__).resolve().parent != CODE:
    raise RuntimeError(f"config.py was imported from {config.__file__}, not from the copy under test ({CODE})")
_DATA = Path(config.DATA_DIR).resolve()
if _OWN_DATA_DIR:
    assert _DATA == WORK or WORK in _DATA.parents, f"config.DATA_DIR is {_DATA}, expected inside {WORK}"
assert _TEMP_ROOT in _DATA.parents, f"config.DATA_DIR is {_DATA}: not a temp folder, refusing to run"
assert "TradingJournal" not in _DATA.parts, f"config.DATA_DIR is the live journal ({_DATA}): refusing to run"
_DATA.mkdir(parents=True, exist_ok=True)   # (a temp folder: another test file may have removed it already)

from PySide6.QtGui import QFont  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel, QMessageBox  # noqa: E402

APP = QApplication.instance() or QApplication(["test_fill_review_tables"])
APP.setFont(QFont("Segoe UI", 10))

import style  # noqa: E402

style.apply_theme(APP)


import fill_review as fs  # noqa: E402

from db import Database, Trade  # noqa: E402
from fill_review_view import NEW_TRADE, FillReviewDialog  # noqa: E402

READ_AT = "2026-12-03T05:00:00Z"          # 4:00 pm on Thu 3 Dec 2026 in Sydney (UTC+11)
SYDNEY = {"kind": "offset", "minutes": 660, "shown": "UTC+11"}
DAY = "2026-12-03"
GOLD = "Micro Gold (COMEX)"

HEADERS = ["Symbol", "Side", "Type", "Qty", "Limit Price", "Stop Price", "Avg Fill Price", "Status", "Update Time",
           "Order ID"]
COLUMNS = {"symbol": 0, "side": 1, "type": 2, "qty": 3, "limitPrice": 4, "stopPrice": 5, "price": 6, "status": 7,
           "time": 8, "orderId": 9}

BOXES: list[tuple] = []                     # what QMessageBox.information was asked to show
_originals: list[tuple[object, str, object]] = []


def setUpModule():
    def information(*args, **_kwargs):
        BOXES.append(args)
        return QMessageBox.Ok

    _originals.append((QMessageBox, "information", QMessageBox.__dict__["information"]))
    QMessageBox.information = staticmethod(information)


def tearDownModule():
    for _ in range(4):
        APP.processEvents()
    while _originals:
        owner, name, value = _originals.pop()
        setattr(owner, name, value)


def row(symbol, side, qty, price, time, order_id=None, place=None) -> dict:
    """One filled row of the Orders table, cells as text; `place`: its index in the table, as 1.7.0 sends it."""
    r = {"symbol": symbol, "side": side, "qty": str(qty), "price": str(price),
         "time": time if " " in time else f"{DAY} {time}", "status": "Filled", "table": "table 1"}
    if order_id is not None:
        r["orderId"] = str(order_id)
    if place is not None:
        r["row"] = place
    return r


def table(rows=2, fills=2, skipped=(), columns=COLUMNS, **over) -> dict:
    """One table as the message describes it (orders_shot.payload)."""
    return {"table": "table 1", "headers": HEADERS, "columns": dict(columns) if isinstance(columns, dict) else columns,
            "rows": rows, "used": True, "note": "", "fills": fills, "orders": rows, "empty": 0,
            "cellCounts": {"10": rows}, "skipped": list(skipped) if isinstance(skipped, (list, tuple)) else skipped,
            **over}


def old_message(rows, zone=SYDNEY) -> dict:
    """A message with no table facts at all."""
    return {"source": "tradingview", "readAt": READ_AT, "timeZone": zone,
            "locale": "en-AU", "fills": rows}


def message(rows, zone=SYDNEY, tables=None, settled=True, view="All") -> dict:
    """A message with its table facts."""
    out = old_message(rows, zone)
    out.update(tables=[table(len(rows), len(rows))] if tables is None else tables,
               ordersFilter=view)
    if settled is not None:
        out["settled"] = settled
    return out


ONE_TRADE = [row("MGCZ2026", "Buy", 2, 4100, "10:00:00", 1, 0), row("MGCZ2026", "Sell", 2, 4110, "10:30:00", 2, 1)]
STILL_OPEN = [row("MGCZ2026", "Buy", 2, 4100, "10:00:00", 1, 0)]
TWO_TRADES = [row("MGCZ2026", "Buy", 1, 4090, "09:00:00", 11, 0), row("MGCZ2026", "Sell", 1, 4095, "09:10:00", 12, 1),
              row("MGCZ2026", "Buy", 2, 4100, "10:00:00", 1, 2), row("MGCZ2026", "Sell", 2, 4110, "10:30:00", 2, 3)]
ONE_TRADE_KEYS = {"MGC|buy|2|4100|order:1#1": 8, "MGC|sell|2|4110|order:2#1": 8}
SHORT_ROW = {"row": 3, "code": "short", "why": 'it has 1 cell(s) where the table has 10 columns ("Today")'}
PARTIAL_ROW = {"row": 5, "code": "partial", "why": 'MGCZ2026 Buy is "Partially filled" and the table has no Filled '
                                                   "Qty column, so how much of it filled can't be read"}

_numbers = itertools.count(1)


def new_db() -> Database:
    return Database(WORK / f"journal-{next(_numbers)}.db")


def a_trade(tid: int, at: str, **kw) -> Trade:
    t = Trade(trade_date=DAY, trade_time=at, symbol=GOLD, **kw)
    t.id = tid
    return t


# ---- the two sides read a cell the same way --------------------------------------------------------------------

class CellsAgree(unittest.TestCase):
    """tests/samples/cells.json: how fill_review.py reads a cell's text."""

    @classmethod
    def setUpClass(cls):
        cls.cells = json.loads((TESTS / "samples" / "cells.json").read_text(encoding="utf-8"))

    def test_numbers(self):
        self.assertGreater(len(self.cells["numbers"]), 20)
        for text, value in self.cells["numbers"]:
            with self.subTest(text=text):
                self.assertEqual(fs.parse_number(text), value)

    def test_quantities(self):
        self.assertGreater(len(self.cells["quantities"]), 5)
        for text, value in self.cells["quantities"]:
            with self.subTest(text=text):
                self.assertEqual(fs.parse_quantity(text), value)

    def test_sides(self):
        self.assertGreater(len(self.cells["sides"]), 10)
        for text, value in self.cells["sides"]:
            with self.subTest(text=text):
                self.assertEqual(fs.parse_side(text), value)


# ---- the table facts ------------------------------------------------------------------------------------------------

class TableFacts(unittest.TestCase):
    def test_a_whole_settled_table_on_all_says_nothing(self):
        self.assertEqual(fs.table_facts(message(ONE_TRADE)), ([], []))
        parsed = fs.parse_payload(message(ONE_TRADE))
        self.assertEqual((parsed.problems, parsed.blocks, parsed.warnings), ([], {}, []))

    def test_a_message_without_facts_is_a_warning_not_a_block(self):
        self.assertEqual(fs.table_facts(old_message(ONE_TRADE)), ([], [fs.FACTS_UNKNOWN]))
        self.assertIn(fs.TAKE_AGAIN, fs.FACTS_UNKNOWN)
        parsed = fs.parse_payload(old_message(ONE_TRADE))
        self.assertEqual(parsed.blocks, {})
        self.assertEqual(parsed.warnings, [fs.FACTS_UNKNOWN])
        self.assertEqual(len(parsed.fills), 2)

    def test_a_table_that_never_settled_blocks_every_new_trade(self):
        payload = message(ONE_TRADE, settled=False)
        self.assertEqual(fs.table_facts(payload), ([fs.TABLE_UNSETTLED], []))
        parsed = fs.parse_payload(payload)
        self.assertEqual(parsed.blocks, {"": [fs.TABLE_UNSETTLED]})
        proposals = fs.propose(fs.round_trips(parsed.fills), [], {})
        fs.validate(proposals, parsed)
        self.assertEqual((proposals[0].blocked, proposals[0].shot_blocks), ([fs.TABLE_UNSETTLED], [fs.TABLE_UNSETTLED]))
        self.assertEqual(fs.latest_position(proposals), (None, ""))     # said once, as the whole screenshot's reason

    def test_settled_not_said_is_unknown_a_warning(self):
        for payload in (message(ONE_TRADE, settled=None), message(ONE_TRADE, settled="yes")):
            self.assertEqual(fs.table_facts(payload), ([], [fs.FACTS_UNKNOWN]))

    def test_skipped_rows_block_and_say_which_and_why(self):
        blocking, warnings = fs.table_facts(message(ONE_TRADE, tables=[table(6, 2, [SHORT_ROW, PARTIAL_ROW])]))
        self.assertEqual(warnings, [])
        (why,) = blocking
        self.assertTrue(why.startswith("2 rows of the Orders table couldn't be read and were left out, so a fill "
                                       "may be missing"), why)
        self.assertIn('row 4: it has 1 cell(s) where the table has 10 columns ("Today")', why)
        self.assertIn('row 6: MGCZ2026 Buy is "Partially filled"', why)

    def test_a_skipped_row_that_shows_its_symbol_blocks_that_contract_only(self):
        skipped = {"row": 5, "code": "unknown-qty", "symbol": "MNQZ6", "why": "MNQZ6 Sell is \"Cancelled\" but shows a fill price"}
        payload = message(ONE_TRADE, tables=[table(6, 2, [skipped])])
        self.assertEqual(fs.table_facts(payload), ([], []))
        parsed = fs.parse_payload(payload)
        self.assertEqual(list(parsed.blocks), ["MNQZ2026"])
        self.assertIn("row 6: MNQZ6 Sell", parsed.blocks["MNQZ2026"][0])
        proposals = fs.propose(fs.round_trips(parsed.fills), [], {})
        fs.validate(proposals, parsed)
        self.assertIs(fs.latest_position(proposals)[0], proposals[0])        # an MGC trade
        for unreadable in ("", "  ", None, 5):
            payload = message(ONE_TRADE, tables=[table(6, 2, [skipped | {"symbol": unreadable}])])
            self.assertEqual(list(fs.parse_payload(payload).blocks), [""])

    def test_one_skipped_row_reads_as_one(self):
        (why,), _ = fs.table_facts(message(ONE_TRADE, tables=[table(3, 2, [SHORT_ROW])]))
        self.assertTrue(why.startswith("1 row of the Orders table couldn't be read and was left out"), why)

    def test_many_skipped_rows_are_counted_not_all_spelled_out(self):
        skipped = [{"row": i, "code": "short", "why": f"reason {i}"} for i in range(7)]
        (why,), _ = fs.table_facts(message(ONE_TRADE, tables=[table(9, 2, skipped)]))
        self.assertIn("7 rows", why)
        self.assertIn("row 3: reason 2", why)
        self.assertNotIn("reason 3", why)
        self.assertTrue(why.endswith("; and 4 more"), why)

    def test_a_skipped_row_in_any_table_counts(self):
        tables = [table(2, 2), table(1, 0, [SHORT_ROW], table="table 2")]
        self.assertEqual(len(fs.table_facts(message(ONE_TRADE, tables=tables))[0]), 1)

    def test_a_skipped_row_with_nothing_readable_about_it_still_blocks(self):
        for odd in ("x", {}, {"row": "three"}, {"row": True, "why": None}):
            with self.subTest(odd=odd):
                (why,), _ = fs.table_facts(message(ONE_TRADE, tables=[table(3, 2, [odd])]))
                self.assertIn("a row", why)

    def test_the_orders_view_is_said_when_it_isnt_all(self):
        _, warnings = fs.table_facts(message(ONE_TRADE, view="Filled"))
        self.assertEqual(len(warnings), 1)
        self.assertIn("“Filled” view", warnings[0])
        self.assertIn("Choose All", warnings[0])
        for all_or_not_known in ("All", "all", " ALL ", "", None, 7):
            with self.subTest(view=all_or_not_known):
                self.assertEqual(fs.table_facts(message(ONE_TRADE, view=all_or_not_known)), ([], []))

    def test_no_stop_column_anywhere_is_said(self):
        no_stop = {k: v for k, v in COLUMNS.items() if k != "stopPrice"}
        _, warnings = fs.table_facts(message(ONE_TRADE, tables=[table(columns=no_stop)]))
        self.assertEqual(warnings, ["The Orders table shows no Stop Price or Stop Loss column, so the stop loss "
                                    "can't be read from your orders"])
        bracket = dict(no_stop, stopLoss=10)
        self.assertEqual(fs.table_facts(message(ONE_TRADE, tables=[table(columns=bracket)])), ([], []))
        two = [table(columns=no_stop), table(columns=COLUMNS, table="table 2")]
        self.assertEqual(fs.table_facts(message(ONE_TRADE, tables=two)), ([], []))

    def test_no_status_column_is_said_and_stops_nothing(self):
        no_status = {k: v for k, v in COLUMNS.items() if k != "status"}
        blocking, warnings = fs.table_facts(message(ONE_TRADE, tables=[table(columns=no_status)]))
        self.assertEqual(blocking, [])
        self.assertEqual(len(warnings), 1)
        self.assertIn("The Orders table shows no Status column", warnings[0])
        self.assertIn("by its fill price alone", warnings[0])
        # a table that wasn't read for fills (the Positions table, say) is not what this is about
        other = table(columns={"symbol": 0, "side": 1}, used=False, table="table 2")
        self.assertEqual(fs.table_facts(message(ONE_TRADE, tables=[table(), other])), ([], []))

    def test_facts_that_arent_as_expected_are_unknown_never_a_crash(self):
        for tables in ("yes", 3, {"table": "x"}, [1, 2], [None], [table(), "x"]):
            with self.subTest(tables=tables):
                payload = message(ONE_TRADE, tables=tables)
                self.assertEqual(fs.table_facts(payload), ([], [fs.FACTS_UNKNOWN]))
                self.assertEqual(len(fs.parse_payload(payload).fills), 2)
                self.assertIn("table facts", fs.describe_tables(payload))
        for odd in (table(skipped="none"), table(columns=None), table(rows="?", headers=None), {}):
            with self.subTest(table=odd):
                payload = message(ONE_TRADE, tables=[odd])
                self.assertEqual(fs.table_facts(payload)[0], [])
                self.assertEqual(len(fs.parse_payload(payload).fills), 2)
                self.assertIn("table facts: settled True", fs.describe_tables(payload))

    def test_the_log_line_says_what_the_table_looked_like(self):
        line = fs.describe_tables(message(ONE_TRADE, tables=[table(6, 2, [SHORT_ROW])], settled=False, view="Filled"))
        for said in ("settled False", "Orders view 'Filled'", "table 1: 6 row(s), 2 fill(s)", "'Stop Price'",
                     "Today", "used"):
            self.assertIn(said, line)
        self.assertNotIn("\n", line)
        self.assertEqual(fs.describe_tables(old_message(ONE_TRADE)), "table facts: not sent")
        self.assertIn("Orders view 'not known'", fs.describe_tables(message(ONE_TRADE, view="")))


class RowPlaces(unittest.TestCase):
    """The row index that comes with a table is only used to put fills that show the same time in order. The table
    here lists the newest order first: a sell and a buy in the same second, above an older closed trade."""

    @staticmethod
    def rows(places=True, same_second=("Sell", "Buy")) -> list[dict]:
        price = {"Sell": 4110, "Buy": 4100}
        place = {"Sell": 0, "Buy": 1}                       # where each sits in the table, whatever order it is sent in
        same = [row("MGCZ2026", side, 1, price[side], "10:00:00", None, place[side] if places else None)
                for side in same_second]
        return same + [row("MGCZ2026", "Sell", 1, 4095, "09:30:00", None, 2 if places else None),
                       row("MGCZ2026", "Buy", 1, 4090, "09:00:00", None, 3 if places else None)]

    @staticmethod
    def last(rows) -> fs.RoundTrip:
        return fs.round_trips(fs.parse_payload(message(rows)).fills)[-1]

    def test_two_fills_in_one_second_are_ordered_by_where_they_sit_in_the_table(self):
        trip = self.last(self.rows())
        self.assertEqual((trip.direction, trip.entry_price, trip.exit_price, trip.doubts),
                         ("long", 4100.0, 4110.0, []))

    def test_the_index_decides_not_the_order_the_rows_were_sent_in(self):
        trip = self.last(self.rows(same_second=("Buy", "Sell")))
        self.assertEqual((trip.direction, trip.entry_price, trip.exit_price, trip.doubts),
                         ("long", 4100.0, 4110.0, []))

    def test_without_indexes_the_order_sent_is_used_as_it_always_was(self):
        trip = self.last(self.rows(places=False))
        self.assertEqual((trip.direction, trip.entry_price, trip.exit_price), ("long", 4100.0, 4110.0))
        other_way = self.last(self.rows(places=False, same_second=("Buy", "Sell")))
        self.assertEqual((other_way.direction, other_way.entry_price), ("short", 4110.0))

    def test_indexes_that_cant_be_right_are_not_used(self):
        rows = self.rows(same_second=("Buy", "Sell"))
        rows[0]["row"] = rows[1]["row"] = 0                   # the same place twice: the order sent is used instead
        self.assertEqual(self.last(rows).direction, "short")
        rows = self.rows(same_second=("Buy", "Sell"))
        rows[2]["row"] = "2"
        self.assertEqual(self.last(rows).direction, "short")


class KeysUnchanged(unittest.TestCase):
    """A fill is stored under its key (trade_fills.fill_key). What 1.7.0 added must not change one character of
    it, or every trade read so far would be offered again."""

    def test_the_new_fields_change_no_key(self):
        rows = ONE_TRADE + [row("MNQZ2026", "Sell", 1, "29,875.25", "10:00:00", None, 2)]
        bare = [{k: v for k, v in r.items() if k != "row"} for r in rows]
        new = fs.parse_payload(message(rows, tables=[table(3, 3, [SHORT_ROW])], settled=False, view="Filled")).fills
        old = fs.parse_payload(old_message(bare)).fills
        self.assertEqual([f.key for f in new], [f.key for f in old])
        self.assertEqual(sorted(f.key for f in new), [
            "MGC|buy|2|4100|order:1#1", "MGC|sell|2|4110|order:2#1", "MNQ|sell|1|29875.25|2026-12-03T10:00:00|#1"])


# ---- the review window ---------------------------------------------------------------------------------------------------

class Window(unittest.TestCase):
    def setUp(self):
        BOXES.clear()
        self.db = new_db()
        self.addCleanup(self.db.conn.close)

    def open(self, payload) -> FillReviewDialog:
        dialog = FillReviewDialog(self.db, payload)
        self.addCleanup(dialog.deleteLater)
        return dialog

    @staticmethod
    def texts(dialog) -> str:
        return "\n".join(label.text() for label in dialog.findChildren(QLabel))

    def test_a_clean_screenshot_shows_no_blocking_note_and_no_warning(self):
        dialog = self.open(message(ONE_TRADE))
        self.assertIsNone(dialog.blocking)
        self.assertNotIn(fs.FACTS_UNKNOWN, self.texts(dialog))
        self.assertEqual([c.combo.currentData() for c in dialog.cards], [NEW_TRADE])

    def test_a_table_that_never_settled_nothing_can_be_created_and_the_window_says_why(self):
        dialog = self.open(message(ONE_TRADE, settled=False))
        (card,) = dialog.cards
        self.assertIsNone(card.combo.currentData())
        self.assertLess(card.combo.findData(NEW_TRADE), 0)
        self.assertEqual(card.no_create.text(),
                         "⚠  A new trade can't be created from these fills (see the note at the top).")
        self.assertIn(fs.TABLE_UNSETTLED, dialog.blocking.text())
        self.assertIsNone(dialog.no_latest)
        self.assertEqual(self.texts(dialog).count(fs.TABLE_UNSETTLED), 1)   # said once, not once per card as well
        dialog._apply()
        self.assertEqual(self.db.trades(), [])

    def test_skipped_rows_nothing_can_be_created(self):
        dialog = self.open(message(TWO_TRADES, tables=[table(5, 4, [SHORT_ROW])]))
        self.assertEqual(len(dialog.cards), 2)
        for card in dialog.cards:
            self.assertLess(card.combo.findData(NEW_TRADE), 0)
        self.assertIn("1 row of the Orders table couldn't be read and was left out", self.texts(dialog))

    def test_the_block_is_said_even_when_every_position_is_already_in_the_journal(self):
        (trip,) = fs.round_trips(fs.parse_payload(message(ONE_TRADE)).fills)
        fs.create(self.db, trip)
        dialog = self.open(message(ONE_TRADE, settled=False))
        self.assertEqual(dialog.cards, [])
        self.assertIsNotNone(dialog.blocking)
        self.assertEqual(dialog.blocking.objectName(), "overrideMark")
        self.assertIn("No new trade can be created from these fills:", dialog.blocking.text())
        self.assertIn(fs.TABLE_UNSETTLED, dialog.blocking.text())

    def test_a_trade_you_already_have_can_still_be_filled_in_from_a_doubtful_table(self):
        tid = self.db.save_trade(Trade(trade_date=DAY, trade_time="10:01", symbol=GOLD))
        dialog = self.open(message(ONE_TRADE, settled=False))
        (card,) = dialog.cards
        self.assertEqual(card.combo.currentData(), tid)
        self.assertIn(fs.TABLE_UNSETTLED, dialog.blocking.text())
        dialog._apply()
        t = self.db.trade(tid)
        self.assertEqual((t.exit_time, t.entry_price, t.exit_price), ("10:30", 4100.0, 4110.0))
        self.assertEqual(len(self.db.trades()), 1)

    def test_a_message_without_table_facts_still_works_and_says_so(self):
        dialog = self.open(old_message(ONE_TRADE))
        self.assertEqual([c.combo.currentData() for c in dialog.cards], [NEW_TRADE])
        self.assertIsNone(dialog.blocking)
        self.assertIn(fs.FACTS_UNKNOWN, self.texts(dialog))
        dialog._apply()
        self.assertEqual(len(self.db.trades()), 1)

    def test_the_orders_view_warning_is_shown(self):
        self.assertIn("“Filled” view", self.texts(self.open(message(ONE_TRADE, view="Filled"))))


if __name__ == "__main__":
    unittest.main()
