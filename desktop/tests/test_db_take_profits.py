"""Schema v15 (every take-profit order of a trade) and the guarded fill-in of a trade already in the journal.

Run (from anywhere):
    python -I -B -X utf8 -m unittest discover -s tests -p "test_db_take_profits.py" -v

Every test gets its own journal.db in a temporary folder. The live journal is never opened: AFTERBELL_JOURNAL_DIR
points at a temporary folder before any app module is imported.
"""
from __future__ import annotations

import atexit
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

CODE = Path(__file__).resolve().parents[1]
TESTS = Path(__file__).resolve().parent
ROOT = Path(tempfile.mkdtemp(prefix="tj-take-profits-"))
# Removed when Python exits, not when this file's tests end: in a run of several test files config.DATA_DIR may be
# the folder made here, and the files that run later still use it.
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

import db as dbm  # noqa: E402
from db import Trade, TradeExit, TradeImage  # noqa: E402

GUARD_KEYS = {"stop_price", "target_price", "risk_amount", "rr", "rr_manual", "entry_price", "contracts",
              "exit_outcome", "pnl_override", "exits"}
CHILD_TABLES = ("trade_tags", "trade_images", "trade_exits", "trade_checklist", "trade_fills")


def trade_row(conn, trade_id) -> dict:
    row = conn.execute("SELECT * FROM trades WHERE id = ?", (trade_id,)).fetchone()
    return dict(row) if row else {}


def children(conn, trade_id) -> dict:
    return {table: [tuple(r) for r in conn.execute(f"SELECT * FROM {table} WHERE trade_id = ? ORDER BY rowid",
                                                    (trade_id,))] for table in CHILD_TABLES}


class Case(unittest.TestCase):
    """A journal of its own per test, with one plain trade (self.plain: no stop, target, risk or R:R) and one full
    trade (self.full: tags, screenshots, partial exits, checklist, notes)."""

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix="case-", dir=ROOT))
        self.path = self.folder / "journal.db"
        self.db = dbm.Database(self.path)
        self.addCleanup(lambda: self.db.close())
        self.conn = self.db.conn
        self.tag_ids = {t.id for t in self.db.tags()[:3]}
        self.plain = self.db.save_trade(Trade(
            trade_date="2026-12-01", trade_time="09:35", exit_time="09:50", symbol="MNQ", outcome="win",
            amount=122.0, entry_price=25600.0, exit_price=25630.5, contracts=2.0, notes="Plain trade."))
        self.full = self.db.save_trade(Trade(
            trade_date="2026-12-02", trade_time="10:05", exit_time="10:40", symbol="MNQ", strategy="Pullback",
            outcome="win", amount=180.0, exit_outcome="tp", entry_price=25700.0, stop_price=25680.0,
            target_price=25740.0, contracts=2.0, risk_amount=80.0, rr=2.0, quality=4, notes="Full trade.",
            other_reason="Held through news.", tag_ids=set(self.tag_ids),
            images=[TradeImage("aaa.png", "15m"), TradeImage("bbb.png", "1m")],
            exits=[TradeExit("partial", 25720.0, 1.0, 40.0), TradeExit("runner", 25740.0, 1.0, 80.0, False, "tp")],
            checklist={"Pullback.level_held": 4, "Pullback.waited": 1}))

    def stored_take_profits(self, trade_id) -> str:
        return self.conn.execute("SELECT take_profits FROM trades WHERE id = ?", (trade_id,)).fetchone()[0]


class TakeProfits(Case):

    def test_take_profits_round_trip_and_bad_json_empty(self):
        self.assertEqual(Trade().take_profits, [])
        self.assertEqual(self.db.trade(self.plain).take_profits, [])
        self.db.set_take_profits(self.plain, [25630.5, 25650, 25700.0])
        self.assertEqual(self.stored_take_profits(self.plain), "[25630.5, 25650.0, 25700.0]")
        got = self.db.trade(self.plain).take_profits
        self.assertEqual(got, [25630.5, 25650.0, 25700.0])
        self.assertTrue(all(type(p) is float for p in got))
        self.assertEqual(self.db.trade(self.full).take_profits, [], "another trade got the list")
        self.db.set_take_profits(self.full, (25740.0,))   # the import plans them as a tuple
        self.assertEqual(self.db.trade(self.full).take_profits, [25740.0])
        self.db.set_take_profits(self.full, [])
        self.assertEqual(self.stored_take_profits(self.full), "")
        self.assertEqual(self.db.trade(self.full).take_profits, [])

        for bad in ("not json", "[25630.5,", '{"a": 1}', '"25630.5"', "25630.5", "null", '["25630.5"]', "[25630.5, null]",
                    "[true]", "[[25630.5]]", "[NaN]", "[Infinity]", "[1" + "0" * 400 + "]", "[" * 100000):
            with self.conn:
                self.conn.execute("UPDATE trades SET take_profits = ? WHERE id = ?", (bad, self.plain))
            self.assertEqual(self.db.trade(self.plain).take_profits, [], bad[:40])
        with self.conn:
            self.conn.execute("UPDATE trades SET take_profits = '[25630, 25650.25]' WHERE id = ?", (self.plain,))
        self.assertEqual(self.db.trade(self.plain).take_profits, [25630.0, 25650.25])

    def test_take_profits_is_not_a_saved_field_so_save_trade_leaves_the_list(self):
        self.assertNotIn("take_profits", dbm.Database._FIELDS)
        self.db.set_take_profits(self.plain, [25630.5, 25650.0])
        fresh = self.db.trade(self.plain)
        fresh.take_profits = []          # a Trade built without the list, as the editor's form builds one
        fresh.notes = "Edited."
        self.db.save_trade(fresh)
        after = self.db.trade(self.plain)
        self.assertEqual((after.notes, after.take_profits), ("Edited.", [25630.5, 25650.0]))

    def test_writing_the_contract_leaves_the_take_profits(self):
        with self.conn:
            self.db._write_contract(self.plain, "MNQZ2026")
        self.assertEqual(self.db.trade(self.plain).contract, "MNQZ2026")
        # the public way in (View on chart on a trade that has no contract yet)
        t = self.db.trade(self.full)
        self.assertEqual(t.contract, "")
        t.symbol = "MNQ1!"
        self.assertEqual(self.db.ensure_contract(t), "MNQZ2026")
        self.assertEqual(self.db.trade(self.full).contract, "MNQZ2026")
        self.assertEqual(self.db.trade(self.full).take_profits, [], "writing the contract touched the other column")


class FillIn(Case):

    def test_fill_guard_reads_what_a_fill_in_depends_on(self):
        self.assertEqual(self.db.fill_guard(self.plain), {
            "stop_price": None, "target_price": None, "risk_amount": None, "rr": None, "rr_manual": 0,
            "entry_price": 25600.0, "contracts": 2.0, "exit_outcome": "", "pnl_override": 0,
            "exits": 0})
        self.assertEqual(self.db.fill_guard(self.full), {
            "stop_price": 25680.0, "target_price": 25740.0, "risk_amount": 80.0, "rr": 2.0, "rr_manual": 0,
            "entry_price": 25700.0, "contracts": 2.0, "exit_outcome": "tp", "pnl_override": 0,
            "exits": 2})
        self.assertEqual(self.db.fill_guard(999999), {})

    def test_fill_blanks_fills_only_whitelisted_columns(self):
        before, kids = trade_row(self.conn, self.plain), children(self.conn, self.plain)
        other = trade_row(self.conn, self.full)
        sets = {"stop_price": 25580.0, "target_price": 25630.5, "risk_amount": 80.0, "rr": 1.525}
        self.assertIs(self.db.fill_blanks(self.plain, sets, self.db.fill_guard(self.plain)), True)
        after = trade_row(self.conn, self.plain)
        self.assertEqual({k: after[k] for k in sets}, sets)
        untouched = set(before) - set(sets)
        self.assertEqual({k: after[k] for k in untouched}, {k: before[k] for k in untouched})
        self.assertEqual(children(self.conn, self.plain), kids)
        self.assertEqual(trade_row(self.conn, self.full), other, "another trade was written")
        self.assertFalse(self.conn.in_transaction)
        # one field at a time works too, and a blank (NULL) guard value matches a blank
        with self.conn:
            self.conn.execute("UPDATE trades SET rr = NULL WHERE id = ?", (self.plain,))
        seen = self.db.fill_guard(self.plain)
        self.assertIsNone(seen["rr"])
        self.assertIs(self.db.fill_blanks(self.plain, {"rr": 1.5}, seen), True)
        t = self.db.trade(self.plain)
        self.assertEqual((t.stop_price, t.target_price, t.risk_amount, t.rr), (25580.0, 25630.5, 80.0, 1.5))

    def test_fill_blanks_refuses_a_key_that_is_not_whitelisted(self):
        seen = self.db.fill_guard(self.plain)
        before = trade_row(self.conn, self.plain)
        for key in ("amount", "outcome", "exit_outcome", "pnl_override", "entry_price", "exit_price", "contracts",
                    "rr_manual", "notes", "take_profits", "contract", "needs_review",
                    "stop_price = 1, amount", ""):
            for sets in ({key: 1.0}, {"stop_price": 25580.0, key: 1.0}):
                with self.assertRaises(ValueError, msg=key):
                    self.db.fill_blanks(self.plain, sets, seen)
        self.assertEqual(trade_row(self.conn, self.plain), before, "a refused fill-in still wrote something")
        self.assertFalse(self.conn.in_transaction)

    def test_fill_blanks_writes_nothing_when_a_guarded_value_changed_meanwhile(self):
        sets = {"stop_price": 25580.0, "target_price": 25630.5, "risk_amount": 80.0, "rr": 1.525}
        meanwhile = {"stop_price": 25590.0, "target_price": 25640.0, "risk_amount": 50.0, "rr": 3.0, "rr_manual": 1,
                     "entry_price": 25601.0, "contracts": 3.0, "exit_outcome": "tp", "pnl_override": 1}
        self.assertEqual(set(meanwhile) | {"exits"}, GUARD_KEYS)
        for column, value in meanwhile.items():
            with self.subTest(column=column):
                seen = self.db.fill_guard(self.plain)
                self.assertEqual(set(seen), GUARD_KEYS)
                with self.conn:
                    self.conn.execute(f"UPDATE trades SET {column} = ? WHERE id = ?", (value, self.plain))
                before = trade_row(self.conn, self.plain)
                self.assertIs(self.db.fill_blanks(self.plain, sets, seen), False)
                self.assertEqual(trade_row(self.conn, self.plain), before)
                with self.conn:   # back to how it was, for the next column
                    self.conn.execute(f"UPDATE trades SET {column} = ? WHERE id = ?", (seen[column], self.plain))
        self.assertIs(self.db.fill_blanks(self.plain, sets, self.db.fill_guard(self.plain)), True,
                      "put back exactly as it was seen, the trade must be filled in")

    def test_fill_blanks_writes_nothing_to_a_trade_that_is_gone(self):
        sets = {"stop_price": 25580.0, "risk_amount": 80.0}
        # the trade was deleted
        seen = self.db.fill_guard(self.plain)
        self.db.delete_trade(self.plain)
        self.assertIs(self.db.fill_blanks(self.plain, sets, seen), False)
        self.assertIsNone(self.db.trade(self.plain))
        # a guard that isn't one (the trade was already gone when the preview was built, or a key is missing)
        full = trade_row(self.conn, self.full)
        whole = self.db.fill_guard(self.full)
        self.assertIs(self.db.fill_blanks(self.full, {"rr": 9.0}, {}), False)
        for key in GUARD_KEYS:
            self.assertIs(self.db.fill_blanks(self.full, {"rr": 9.0}, {k: v for k, v in whole.items() if k != key}),
                          False, key)
        self.assertEqual(trade_row(self.conn, self.full), full)

    def test_fill_blanks_writes_nothing_when_a_partial_exit_was_added(self):
        sets = {"stop_price": 25580.0, "risk_amount": 80.0}
        seen = self.db.fill_guard(self.plain)
        self.assertEqual(seen["exits"], 0)
        with self.conn:   # so that only the count of exits can stop the fill-in
            self.conn.executemany(
                "INSERT INTO trade_exits (trade_id, kind, price, size, pnl, sort_order) VALUES (?, ?, ?, ?, ?, ?)",
                [(self.plain, "partial", 25620.0, 1.0, 40.0, 0), (self.plain, "runner", 25630.5, 1.0, 61.0, 1)])
        before, kids = trade_row(self.conn, self.plain), children(self.conn, self.plain)
        self.assertEqual({k: before[k] for k in seen if k != "exits"}, {k: v for k, v in seen.items() if k != "exits"})
        self.assertIs(self.db.fill_blanks(self.plain, sets, seen), False)
        self.assertEqual((trade_row(self.conn, self.plain), children(self.conn, self.plain)), (before, kids))
        # the ordinary way (the editor saves the trade with its exits) is refused as well
        seen = self.db.fill_guard(self.full)
        t = self.db.trade(self.full)
        t.exits.insert(1, TradeExit("partial", 25730.0, 0.5, 30.0))
        self.db.save_trade(t)
        before = trade_row(self.conn, self.full)
        self.assertEqual(self.db.fill_guard(self.full), {**seen, "exits": 3})
        self.assertIs(self.db.fill_blanks(self.full, {"rr": 9.0}, seen), False)
        self.assertEqual(trade_row(self.conn, self.full), before)
        # and one that was removed
        seen = self.db.fill_guard(self.full)
        with self.conn:
            self.conn.execute("DELETE FROM trade_exits WHERE trade_id = ? AND sort_order = 0", (self.full,))
        self.assertIs(self.db.fill_blanks(self.full, {"rr": 9.0}, seen), False)
        self.assertEqual(trade_row(self.conn, self.full), before)

    def test_fill_blanks_with_nothing_to_set_checks_the_guard_and_writes_nothing(self):
        # A trade whose P/L comes from its Outcome gets no stop or risk, but its take-profit list may still be
        # stored: the import asks with empty sets whether the trade is still as the preview saw it.
        seen = self.db.fill_guard(self.full)
        before = trade_row(self.conn, self.full)
        changes = self.conn.total_changes
        self.assertIs(self.db.fill_blanks(self.full, {}, seen), True)
        self.assertEqual(self.conn.total_changes, changes)
        self.assertEqual(trade_row(self.conn, self.full), before)

    def test_fill_blanks_leaves_tags_images_exits_checklist_and_notes_untouched(self):
        with self.conn:   # the full trade, with room for a fill-in: no stop or risk, P/L typed by hand
            self.conn.execute("UPDATE trades SET stop_price = NULL, risk_amount = NULL, rr = NULL, pnl_override = 1 "
                              "WHERE id = ?", (self.full,))
        self.db.set_take_profits(self.full, [25740.0, 25760.0])
        before, kids = self.db.trade(self.full), children(self.conn, self.full)
        self.assertEqual((len(kids["trade_tags"]), len(kids["trade_images"]), len(kids["trade_exits"]),
                          len(kids["trade_checklist"])), (3, 2, 2, 2))
        seen = self.db.fill_guard(self.full)
        self.assertEqual(seen["exits"], 2)
        self.assertTrue(self.db.fill_blanks(self.full, {"stop_price": 25680.0, "risk_amount": 80.0, "rr": 2.0}, seen))
        after = self.db.trade(self.full)
        self.assertEqual(children(self.conn, self.full), kids, "child rows were rewritten (ids or order changed)")
        self.assertEqual((after.stop_price, after.risk_amount, after.rr), (25680.0, 80.0, 2.0))
        self.assertEqual((after.tag_ids, after.images, after.exits, after.checklist),
                         (before.tag_ids, before.images, before.exits, before.checklist))
        self.assertEqual((after.notes, after.other_reason, after.take_profits, after.amount, after.outcome,
                          after.exit_outcome, after.pnl_override, after.entry_price, after.target_price,
                          after.contracts, after.quality, after.strategy, after.screenshot, after.rr_manual),
                         ("Full trade.", "Held through news.", [25740.0, 25760.0], 180.0, "win", "tp", True, 25700.0,
                          25740.0, 2.0, 4, "Pullback", "aaa.png", False))
        after.stop_price, after.risk_amount, after.rr = before.stop_price, before.risk_amount, before.rr
        self.assertEqual(after, before)


if __name__ == "__main__":
    unittest.main()
