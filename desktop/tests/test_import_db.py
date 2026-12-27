"""CSV import: everything that touches the database.

Run (from anywhere):
    python -I -B -X utf8 -m unittest discover -s tests -p "test_import_db.py" -v

Every test gets its own journal.db in a temporary folder, seeded with a handful of ordinary trades (two symbols,
three accounts, tags, stops, risk, partial exits, a checklist, screenshots, and one trade that has fills from
the screenshot import). The live journal is never opened: AFTERBELL_JOURNAL_DIR points at a temporary folder before any app
module is imported, and nothing here starts a download.

Expected values come from tests/make_samples.py (EXPECTED, FILLS) and from hand arithmetic, not from what
trade_import.py returns today.
"""
from __future__ import annotations

import atexit
import copy
import csv
import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

CODE = Path(__file__).resolve().parents[1]
TESTS = Path(__file__).resolve().parent
ROOT = Path(tempfile.mkdtemp(prefix="tj-import-db-"))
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
if _CONFIG_WAS_LOADED:   # config is imported once per run: the test file that got there first chose the folder
    if not _inside(config.DATA_DIR, Path(tempfile.gettempdir())):
        raise RuntimeError(f"config.DATA_DIR is {config.DATA_DIR}, not a temporary folder: refusing to run")
elif not _inside(config.DATA_DIR, ROOT):
    raise RuntimeError(f"config.DATA_DIR is {config.DATA_DIR}, not inside the temporary folder {ROOT}")

import chart_link  # noqa: E402
import contracts  # noqa: E402
import db as dbm  # noqa: E402
import fill_review  # noqa: E402
import make_samples  # noqa: E402
import stats  # noqa: E402
import trade_import as ti  # noqa: E402
from db import MissedRead, Trade, TradeExit, TradeImage  # noqa: E402
from make_samples import A1, A2, EXPECTED, FILLS  # noqa: E402

SAMPLE_DIR = make_samples.OUT
PC_OFFSET = make_samples.PC_OFFSET    # 660: the PC that "downloaded" the Tradovate samples was on Sydney time
SYDNEY_AHEAD = timedelta(hours=11)    # Sydney is UTC+11 on every date in the samples (30 Nov - 4 Dec 2026)
SYDNEY = ti.Zone("Australia/Sydney")

MNQ_NAME = "Micro E-mini NASDAQ (MNQ)"
GOLD_NAME = "Micro Gold (COMEX)"
JOURNAL_SYMBOL = {"MNQ": MNQ_NAME, "MGC": GOLD_NAME}
STORED_CONTRACT = {"MNQZ6": "MNQZ2026", "MGCG7": "MGCG2027"}
TV_CONTRACT = {"MNQZ6": "CME_MINI:MNQZ2026", "MGCG7": "COMEX_MINI:MGCG2027"}

ALL_KEYS = set(EXPECTED)
A1_KEYS = {k for k, e in EXPECTED.items() if e["account"] == A1}   # files without an Account column hold these
# Hand arithmetic: 122 + 8 - 126 + 69.5 + 260 + 0 - 15 + 40 + 60
IMPORTED_PNL = 418.5
SEEDED_PNL = 394.9                    # 240 - 100 + 0 - 55.5 + 310.4 (the trades seeded below)

GENERIC_TRADES_MAPPING = {
    "kind": "trades",
    "cols": {"symbol": "Instrument", "date": "Opened", "side": "Direction", "qty": "Size",
             "entry_price": "Entry Price", "exit_price": "Exit Price", "exit_date": "Closed", "pnl": "Net P/L",
             "account": "Account"},
    "day_first": True, "zone": "Australia/Sydney",
}
GENERIC_FILLS_MAPPING = {
    "kind": "fills",
    "cols": {"symbol": "Symbol", "date": "Datum", "time": "Uhrzeit", "side": "Seite", "qty": "Menge",
             "price": "Kurs", "order_id": "Ordernummer", "account": "Konto"},
    "day_first": True, "zone": "Australia/Sydney",
}
# file -> (format, extra arguments for preview, the EXPECTED trades it holds)
SAMPLES = {
    "tradovate_fills.csv": ("tradovate_fills", {}, ALL_KEYS),
    "tradovate_orders.csv": ("tradovate_orders", {}, ALL_KEYS),
    "tradovate_performance.csv": ("tradovate_performance", {}, A1_KEYS),
    "tradovate_position_history.csv": ("tradovate_positions", {}, ALL_KEYS),
    "deepcharts.csv": ("deepcharts", {"zone": SYDNEY}, A1_KEYS),
    "generic_trades.csv": ("generic", {"zone": SYDNEY, "mapping": GENERIC_TRADES_MAPPING}, ALL_KEYS),
    "generic_fills_semicolon.csv": ("generic", {"zone": SYDNEY, "mapping": GENERIC_FILLS_MAPPING}, ALL_KEYS),
}
# The five other formats the task names for the cross-format check, plus the second generic sample.
OTHER_FORMATS = [n for n in SAMPLES if n != "tradovate_fills.csv"]
# The first ten rows of the Fills report (T1, T9, T2, T3): for "part of the file first, then all of it".
FIRST_TWO_DAYS = "tradovate_fills_first_two_days.csv"
FIRST_TWO_DAYS_KEYS = {"T1", "T9", "T2", "T3"}
# Files whose rows carry Tradovate's own fill or order numbers: a second import is recognised by those numbers.
NUMBERED = {"tradovate_fills.csv", "tradovate_orders.csv", "tradovate_performance.csv",
            "tradovate_position_history.csv", "generic_fills_semicolon.csv"}

CHILDREN = ("trade_tags", "trade_fills", "trade_exits", "trade_images", "trade_checklist")


# ---- helpers -------------------------------------------------------------------------------------------

def make_preview(db, name: str):
    fmt, extra, _keys = SAMPLES.get(name) or ("tradovate_fills", {}, FIRST_TWO_DAYS_KEYS)
    table = ti.read_table(SAMPLE_DIR / name)
    return ti.preview(table, fmt, db, pc_offset=PC_OFFSET, **copy.deepcopy(extra))


def key_of(root: str, trade_date: str, trade_time: str) -> str | None:
    """Which EXPECTED trade this is, from its market, Sydney date and entry minute (unique in the samples)."""
    hits = [k for k, e in EXPECTED.items()
            if e["symbol"][:3] == root and e["date"] == trade_date and e["time"] == trade_time]
    return hits[0] if len(hits) == 1 else None


def candidate_key(c) -> str | None:
    return key_of(c.root, c.trade_date, c.trade_time)


def snapshot(conn) -> dict:
    """Every table's rows plus the schema: two equal snapshots mean nothing at all was written."""
    master = [tuple(r) for r in conn.execute(
        "SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name")]
    out = {"(schema)": master, "(user_version)": conn.execute("PRAGMA user_version").fetchone()[0]}
    for kind, name, _tbl, _sql in master:
        if kind == "table":
            out[name] = sorted((tuple(r) for r in conn.execute(f'SELECT * FROM "{name}"')), key=repr)
    return out


def changed_tables(before: dict, after: dict) -> list[str]:
    return [k for k in sorted(set(before) | set(after)) if before.get(k) != after.get(k)]


def journal_label(t) -> str:
    """How a flag names a journal trade: '1 Dec 2026, 1:35 am' (journal numbers like '#6' are shown nowhere)."""
    d = date.fromisoformat(t.trade_date)
    h, m = int(t.trade_time[:2]), t.trade_time[3:5]
    return f"{d.day} {d.strftime('%b %Y')}, {h % 12 or 12}:{m} {'am' if h < 12 else 'pm'}"


def trade_rows(conn, ids) -> dict:
    """The complete rows of these trades and of everything hanging off them."""
    ids = list(ids)
    marks = ",".join("?" * len(ids))
    out = {"trades": [tuple(r) for r in conn.execute(f"SELECT * FROM trades WHERE id IN ({marks}) ORDER BY id", ids)]}
    for child in CHILDREN:
        out[child] = sorted((tuple(r) for r in conn.execute(
            f"SELECT * FROM {child} WHERE trade_id IN ({marks})", ids)), key=repr)
    return out


def file_hash(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def expected_fills(key: str) -> list[tuple]:
    """(contract, side, qty, price, Sydney 'YYYY-MM-DD HH:MM:SS') of one EXPECTED trade, oldest first.
    The one sell of 4 that closes T7 and opens T8 counts as 2 for each of them."""
    rows = []
    for tag, _account, contract, side, qty, price, at in FILLS:
        if key in tag.split("+"):
            rows.append((contract, side, 2.0 if "+" in tag else float(qty), float(price),
                         (at + SYDNEY_AHEAD).strftime("%Y-%m-%d %H:%M:%S")))
    return rows


def order_number(i: int) -> str:
    """Tradovate's order number of FILLS[i] in the samples (see make_samples.main)."""
    return str(700000000100 + i * 7)


class Journal:
    """A fresh journal.db in its own folder with a handful of ordinary trades already in it."""

    def __init__(self, folder: Path):
        self.folder = folder
        self.path = folder / "journal.db"
        db = self.db = dbm.Database(self.path)
        db.conn.execute("PRAGMA synchronous = OFF")   # a throw-away file: no need to wait for the disk on every save
        names = {a.name: a.id for a in db.accounts()}
        self.acc25, self.acc50 = names["25K"], names["50K"]
        self.acc_apex = db.add_account("Apex 50K PA", 50_000)
        db.set_sticky_account(self.acc50)   # the account a new hand-typed trade would start on
        tags = db.tags()
        mistake = next(t.id for t in tags if config.is_mistake(t))
        plain = [t.id for t in tags if not config.is_mistake(t)][:3]
        self.account_ids = {A1: self.acc25, A2: self.acc_apex, "": self.acc25}

        t1 = Trade(account_id=self.acc25, risk_amount=120.0, trade_date="2026-11-10", trade_time="09:31",
                   exit_time="10:02", symbol=MNQ_NAME, strategy="Pullback", outcome="win", amount=240.0,
                   exit_outcome="tp", entry_price=25110.25, stop_price=25080.25, target_price=25170.25,
                   contracts=2.0, rr=2.0, quality=4.5, rules_followed=True,
                   notes="Clean Pullback after the open.\nHeld to target.", tag_ids=set(plain[:2]),
                   images=[TradeImage("0a1b2c3d.png", "15m"), TradeImage("4e5f6a7b.png", "4H")])
        t2 = Trade(account_id=self.acc50, risk_amount=100.0, trade_date="2026-11-12", trade_time="21:05",
                   exit_time="21:40", symbol=GOLD_NAME, strategy="Reversal", outcome="loss", amount=100.0,
                   exit_outcome="sl", entry_price=4105.3, stop_price=4100.3, target_price=4120.3, contracts=2.0,
                   rr=3.0, needs_review=True, tag_ids={mistake, plain[2]},
                   checklist={"Reversal.level_held": 4, "Reversal.direction": 1, "Reversal.stop_placed": 1},
                   notes="Stopped out, the level was weak.")
        t3 = Trade(account_id=self.acc25, trade_date="2026-11-13", trade_time="", symbol=GOLD_NAME,
                   strategy=config.OTHER_STRATEGY, strategy_other="News fade", outcome="breakeven", amount=0.0,
                   notes="No time logged, no stop, no risk: not an imported trade.")
        t4 = Trade(account_id=self.acc_apex, risk_amount=100.0, trade_date="2026-11-20", trade_time="14:40",
                   exit_time="15:10", symbol=MNQ_NAME, strategy="Pullback", outcome="loss", amount=55.5,
                   pnl_override=True, entry_price=25285.0, stop_price=25260.0, contracts=2.0, reduced_risk=True,
                   rules_followed=False, tag_ids={mistake},
                   exits=[TradeExit("partial", 25300.0, 1.0, 30.0, False, ""),
                          TradeExit("runner", 25257.25, 1.0, -85.5, True, "sl")])
        t5 = Trade(account_id=self.acc25, risk_amount=150.0, trade_date="2026-11-27", trade_time="23:15",
                   exit_time="00:05", symbol="BTC", strategy="Breakout", outcome="win", amount=310.4,
                   entry_price=91250.5, stop_price=90900.0, tag_ids={plain[0]})
        self.old_ids = [db.save_trade(t) for t in (t1, t2, t3, t4, t5)]
        self.shot_trade = self.old_ids[1]
        # The gold trade's fills came from the screenshot import (TradingView): order numbers, "order:" keys.
        at_in, at_out = datetime(2026, 11, 12, 21, 5, 12), datetime(2026, 11, 12, 21, 40, 3)
        db.add_trade_fills(self.shot_trade, [
            fill_review.Fill("MGCZ2026", "MGC", "buy", 2.0, 4105.3, at_in, "2231455001", "2026-11-12 21:05:12",
                           "MGC|buy|2|4105.3|order:2231455001#1"),
            fill_review.Fill("MGCZ2026", "MGC", "sell", 2.0, 4100.3, at_out, "2231455017", "2026-11-12 21:40:03",
                           "MGC|sell|2|4100.3|order:2231455017#1"),
        ])
        db.save_missed_read(MissedRead(read_date="2026-11-18", read_time="10:15", symbol=GOLD_NAME, direction="long",
                                       setup="Reversal", entry_price=4090.0, stop_price=4085.0, target_price=4105.0,
                                       outcome="full_tp", notes="Hesitated."))

    def count(self, table: str = "trades") -> int:
        return self.db.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

    def imported_tags(self) -> list:
        return [tuple(r) for r in self.db.conn.execute(
            "SELECT id, category, name, active FROM tags WHERE name = ? COLLATE NOCASE", (ti.TAG_NAME,))]


class DbCase(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        self.j = self.journal()
        self.db = self.j.db

    def journal(self) -> Journal:
        folder = Path(tempfile.mkdtemp(dir=ROOT))
        j = Journal(folder)
        self.addCleanup(j.db.close)
        return j

    def run(self, result=None):
        # backup_before() writes into trade_import.DATA_DIR: every test gets a folder of its own for it.
        self.data_dir = Path(tempfile.mkdtemp(dir=ROOT, prefix="data-"))
        with mock.patch.object(ti, "DATA_DIR", self.data_dir):
            return super().run(result)

    def safety_copies(self) -> list[Path]:
        return sorted(self.data_dir.rglob("before-import-*.db"))

    def import_file(self, name: str = "tradovate_fills.csv", j: Journal | None = None, **kw):
        j = j or self.j
        pv = make_preview(j.db, name)
        saved = ti.save(j.db, pv.candidates, j.account_ids, **kw)
        return pv, saved

    def by_key(self, trade_ids, j: Journal | None = None) -> dict:
        """EXPECTED key -> the saved db.Trade."""
        j = j or self.j
        out = {}
        roots = {v: k for k, v in JOURNAL_SYMBOL.items()}
        for tid in trade_ids:
            t = j.db.trade(tid)
            self.assertIsNotNone(t, f"trade {tid} reported as saved isn't in the journal")
            key = key_of(roots.get(t.symbol, t.symbol), t.trade_date, t.trade_time)
            self.assertIsNotNone(key, f"saved trade #{tid} ({t.symbol} {t.trade_date} {t.trade_time}) "
                                      "is none of the sample trades")
            self.assertNotIn(key, out, f"{key} was saved twice")
            out[key] = t
        return out

    def assertSameDatabase(self, before: dict, conn, what: str):
        self.assertEqual(changed_tables(before, snapshot(conn)), [], f"{what} changed these tables")


# ---- (0) the test data itself ----------------------------------------------------------------------------

class Fixture(DbCase):
    def test_data_folder_is_temporary(self):
        self.assertFalse(_inside(config.DATA_DIR, _LIVE))
        self.assertTrue(_inside(self.j.path, ROOT))
        self.assertEqual(Path(self.db.path), self.j.path)

    def test_hand_totals(self):
        self.assertAlmostEqual(sum(e["pnl"] for e in EXPECTED.values()), IMPORTED_PNL, places=6)
        self.assertAlmostEqual(sum(t.pnl for t in self.db.trades()), SEEDED_PNL, places=6)
        self.assertEqual(self.j.count(), 5)
        self.assertEqual(self.j.count("trade_fills"), 2)
        self.assertEqual(self.db.trade(self.j.shot_trade).contract, "MGCZ2026")

    def test_sample_files_exist(self):
        for name in SAMPLES:
            self.assertTrue((SAMPLE_DIR / name).is_file(), name)


# ---- (1) a preview writes nothing -------------------------------------------------------------------------

class PreviewWritesNothing(DbCase):
    def test_1_preview_of_every_format_leaves_the_database_untouched(self):
        for name in SAMPLES:
            with self.subTest(file=name):
                before, changes, digest = snapshot(self.db.conn), self.db.conn.total_changes, file_hash(self.j.path)
                pv = make_preview(self.db, name)
                self.assertTrue(pv.candidates, "the sample produced no trades at all")
                self.assertSameDatabase(before, self.db.conn, f"previewing {name}")
                self.assertEqual(self.db.conn.total_changes, changes, "the preview ran a write statement")
                self.assertEqual(file_hash(self.j.path), digest, "journal.db changed on disk")
                self.assertFalse(self.db.conn.in_transaction, "the preview left a transaction open")
                self.assertEqual(self.j.imported_tags(), [], "the Imported tag was created by a preview")
                self.assertIsNone(self.db.setting(ti.TAG_SETTING))
                self.assertIsNone(ti.import_tag_id(self.db))

    def test_1_cancel_after_a_preview_saves_nothing(self):
        # Cancel = the preview is thrown away and save() is never called. Nothing may have been remembered either.
        before = snapshot(self.db.conn)
        pv = make_preview(self.db, "generic_trades.csv")
        del pv
        self.assertSameDatabase(before, self.db.conn, "a cancelled import")
        for key in (ti.TAG_SETTING, ti.MAPPINGS_SETTING, ti.ACCOUNTS_SETTING):
            self.assertIsNone(self.db.setting(key), key)

    def test_1_save_with_every_row_unticked_writes_nothing(self):
        before = snapshot(self.db.conn)
        pv = make_preview(self.db, "tradovate_fills.csv")
        for c in pv.candidates:
            c.include = False
        saved = ti.save(self.db, pv.candidates, self.j.account_ids)
        self.assertEqual((saved.trade_ids, saved.failed, saved.backup), ([], [], None))
        self.assertSameDatabase(before, self.db.conn, "saving with nothing ticked")
        self.assertEqual(self.safety_copies(), [], "a safety copy was made although nothing was imported")

    def test_1_the_read_only_helpers_write_nothing(self):
        before, changes = snapshot(self.db.conn), self.db.conn.total_changes
        table = ti.read_table(SAMPLE_DIR / "generic_trades.csv")
        self.assertEqual(ti.unfinished(self.db), [])
        self.assertEqual(ti.unfinished_count(self.db), 0)
        self.assertIsNone(ti.import_tag_id(self.db))
        self.assertIsNone(ti.saved_mapping(self.db, table))
        self.assertEqual(ti.saved_accounts(self.db), {})
        ti.journal_links(self.db)
        self.assertSameDatabase(before, self.db.conn, "the read-only helpers")
        self.assertEqual(self.db.conn.total_changes, changes)


# ---- (2) save ---------------------------------------------------------------------------------------------

class Save(DbCase):
    def setUp(self):
        super().setUp()
        self.before_all = snapshot(self.db.conn)
        self.before_old = trade_rows(self.db.conn, self.j.old_ids)
        self.pv, self.saved = self.import_file("tradovate_fills.csv")
        self.trades = self.by_key(self.saved.trade_ids)

    def test_2_the_right_number_of_trades(self):
        self.assertEqual(self.saved.failed, [])
        self.assertEqual(len(self.saved.trade_ids), 9)
        self.assertEqual(len(set(self.saved.trade_ids)), 9)
        self.assertEqual(self.j.count(), 5 + 9)
        self.assertEqual(set(self.trades), ALL_KEYS)
        self.assertFalse(set(self.saved.trade_ids) & set(self.j.old_ids))

    def test_2_existing_trades_are_byte_identical(self):
        self.assertEqual(trade_rows(self.db.conn, self.j.old_ids), self.before_old)

    def test_2_nothing_else_in_the_journal_changed(self):
        after = snapshot(self.db.conn)
        for table in ("symbols", "accounts", "missed_reads", "missed_read_images", "(schema)", "(user_version)"):
            self.assertEqual(after[table], self.before_all[table], table)
        # tags: every old row as it was, plus exactly one new one
        new_tags = [r for r in after["tags"] if r not in self.before_all["tags"]]
        self.assertEqual([r for r in self.before_all["tags"] if r not in after["tags"]], [], "an existing tag changed")
        self.assertEqual(len(new_tags), 1, new_tags)
        # settings: every old one as it was, plus only the import's own keys
        old_settings, new_settings = dict(self.before_all["settings"]), dict(after["settings"])
        self.assertEqual({k: v for k, v in new_settings.items() if k in old_settings}, old_settings)
        self.assertEqual(set(new_settings) - set(old_settings), {ti.TAG_SETTING})
        self.assertEqual(self.db.sticky_account_id(), self.j.acc50, "the import changed the account new trades start on")

    def test_2_every_imported_trade_has_the_imported_tag_and_only_that(self):
        tags = self.j.imported_tags()
        self.assertEqual(len(tags), 1, tags)
        tag_id, category, name, active = tags[0]
        self.assertEqual((category, name, active), ("Source", "Imported", 1))
        for key, t in self.trades.items():
            self.assertEqual(t.tag_ids, {tag_id}, key)
        linked = {r[0] for r in self.db.conn.execute("SELECT trade_id FROM trade_tags WHERE tag_id = ?", (tag_id,))}
        self.assertEqual(linked, set(self.saved.trade_ids), "the Imported tag is on a trade that wasn't imported")

    def test_2_what_a_csv_cannot_know_is_left_blank(self):
        for key, t in self.trades.items():
            with self.subTest(trade=key):
                r = self.db.conn.execute("SELECT * FROM trades WHERE id = ?", (t.id,)).fetchone()
                self.assertEqual(r["strategy"], "")
                self.assertEqual(r["strategy_other"], "")
                for column in ("stop_price", "target_price", "risk_amount", "rr", "rules_followed"):
                    self.assertIsNone(r[column], column)
                for column in ("notes", "other_reason", "screenshot", "exit_outcome"):
                    self.assertEqual(r[column], "", column)
                for column in ("pnl_override", "needs_review", "rr_manual", "reduced_risk"):
                    self.assertEqual(r[column], 0, column)
                self.assertEqual(r["quality"], 0)
                for child in ("trade_images", "trade_exits", "trade_checklist"):
                    n = self.db.conn.execute(f"SELECT COUNT(*) FROM {child} WHERE trade_id = ?", (t.id,)).fetchone()[0]
                    self.assertEqual(n, 0, child)
                self.assertEqual((t.images, t.exits, t.checklist), ([], [], {}))
                self.assertIsNone(t.r_multiple)
                self.assertIsNone(t.risk_pct)

    def test_2_result_and_amount(self):
        for key, t in self.trades.items():
            with self.subTest(trade=key):
                pnl = EXPECTED[key]["pnl"]
                want = "breakeven" if pnl == 0 else "win" if pnl > 0 else "loss"
                self.assertEqual(t.outcome, want)
                self.assertAlmostEqual(t.amount, abs(pnl), places=2)
                self.assertAlmostEqual(t.pnl, pnl, places=2)
                r = self.db.conn.execute("SELECT outcome, breakeven, amount FROM trades WHERE id = ?", (t.id,)).fetchone()
                self.assertEqual(r["breakeven"], int(pnl == 0))
                self.assertEqual(r["outcome"], "loss" if pnl < 0 else "win")   # breakeven is stored as win + flag
                self.assertGreaterEqual(r["amount"], 0)

    def test_2_date_times_size_and_prices(self):
        for key, t in self.trades.items():
            with self.subTest(trade=key):
                e = EXPECTED[key]
                self.assertEqual((t.trade_date, t.trade_time, t.exit_time), (e["date"], e["time"], e["exit_time"]))
                self.assertEqual(t.contracts, e["contracts"])
                self.assertAlmostEqual(t.entry_price, e["entry"], delta=0.0001)
                self.assertAlmostEqual(t.exit_price, e["exit"], delta=0.0001)

    def test_2_weighted_averages_by_hand(self):
        # T3: bought 1 @ 25700.25 and 2 @ 25700.50 -> 77101.25 / 3 = 25700.41666...
        self.assertAlmostEqual(self.trades["T3"].entry_price, 77101.25 / 3, delta=0.0001)
        # T4: bought 2 @ 3660, 2 @ 3657, 1 @ 3659 -> 18293 / 5 = 3658.6; sold 2 @ 3662, 3 @ 3665 -> 18319 / 5 = 3663.8
        self.assertAlmostEqual(self.trades["T4"].entry_price, 3658.6, places=6)
        self.assertAlmostEqual(self.trades["T4"].exit_price, 3663.8, places=6)
        self.assertEqual(self.trades["T4"].contracts, 4)   # the biggest position held, not the 5 traded

    def test_2_symbol_and_exact_contract(self):
        for key, t in self.trades.items():
            with self.subTest(trade=key):
                file_symbol = EXPECTED[key]["symbol"]
                self.assertEqual(t.symbol, JOURNAL_SYMBOL[file_symbol[:3]])
                self.assertEqual(t.contract, STORED_CONTRACT[file_symbol])
        self.assertEqual(sorted(self.db.symbols(active_only=False)), sorted(config.DEFAULT_SYMBOLS),
                         "the import added or renamed a quick-pick symbol")

    def test_2_account_chosen_through_account_ids(self):
        for key, t in self.trades.items():
            want = self.j.acc_apex if EXPECTED[key]["account"] == A2 else self.j.acc25
            self.assertEqual(t.account_id, want, key)
        self.assertEqual(self.trades["T9"].account_name, "Apex 50K PA")
        self.assertEqual(self.trades["T1"].account_name, "25K")

    def test_2_fills_are_linked_with_csv_keys(self):
        all_keys = []
        for key, t in self.trades.items():
            with self.subTest(trade=key):
                rows = self.db.trade_fills(t.id)
                got = [(r["symbol"], r["side"], r["qty"], r["price"], r["filled_at"]) for r in rows]
                self.assertEqual(sorted(got, key=lambda g: (g[4], g[1])),
                                 sorted(expected_fills(key), key=lambda g: (g[4], g[1])))
                for r in rows:
                    self.assertTrue(r["fill_key"].startswith("csv:"), r["fill_key"])
                    all_keys.append(r["fill_key"])
                bought = sum(r["qty"] for r in rows if r["side"] == "buy")
                sold = sum(r["qty"] for r in rows if r["side"] == "sell")
                self.assertEqual(bought, sold, "a saved trade must go from flat back to flat")
        self.assertEqual(len(all_keys), len(set(all_keys)))
        # 21 closed fills in the file; the reversal is stored once on each of its two trades
        self.assertEqual(self.j.count("trade_fills"), 2 + 22)
        self.assertEqual(self.db.conn.execute(
            "SELECT COUNT(*) FROM trade_fills WHERE fill_key LIKE 'csv:%' AND trade_id IN ({})".format(
                ",".join(map(str, self.j.old_ids)))).fetchone()[0], 0)

    def test_2_fills_keep_tradovates_order_numbers(self):
        # The Fills report has an Order ID on every row; it is what lets a later the screenshot import / Orders import
        # recognise the same execution.
        wanted = {}
        for i, (tag, *_rest) in enumerate(FILLS):
            for key in tag.split("+"):
                wanted.setdefault(key, set()).add(order_number(i))
        for key, t in self.trades.items():
            got = {r["order_id"] for r in self.db.trade_fills(t.id)}
            self.assertEqual(got, wanted[key], key)

    def test_2_the_open_position_is_never_saved(self):
        still_open = [c for c in self.pv.candidates if c.status == ti.OPEN]
        self.assertEqual(len(still_open), 1)
        self.assertFalse(still_open[0].include)
        # ...not even when it is ticked by force
        j = self.journal()
        pv = make_preview(j.db, "tradovate_fills.csv")
        for c in pv.candidates:
            c.include = True
        saved = ti.save(j.db, pv.candidates, j.account_ids)
        self.assertEqual(len(saved.trade_ids), 9)
        self.assertEqual(j.count(), 5 + 9)
        latest = j.db.conn.execute("SELECT MAX(filled_at) FROM trade_fills").fetchone()[0]
        self.assertEqual(latest, "2026-12-04 01:55:00", "the unclosed buy at 12:00 on 4 Dec was linked to a trade")

    def test_2_only_ticked_rows_are_saved(self):
        j = self.journal()
        pv = make_preview(j.db, "tradovate_fills.csv")
        for c in pv.candidates:
            if candidate_key(c) in ("T2", "T5"):
                c.include = False
        saved = ti.save(j.db, pv.candidates, j.account_ids)
        self.assertEqual(set(self.by_key(saved.trade_ids, j)), ALL_KEYS - {"T2", "T5"})
        self.assertEqual(j.count(), 5 + 7)

    def test_2_no_account_chosen_falls_back_to_the_account_new_trades_start_on(self):
        j = self.journal()
        pv = make_preview(j.db, "tradovate_fills.csv")
        saved = ti.save(j.db, pv.candidates, {})
        self.assertEqual(len(saved.trade_ids), 9)
        for tid in saved.trade_ids:
            self.assertEqual(j.db.trade(tid).account_id, j.acc50)

    def test_2_an_archived_symbol_is_still_the_journals_name_for_it(self):
        j = self.journal()
        j.db.set_symbol_active(GOLD_NAME, False)
        pv = make_preview(j.db, "tradovate_fills.csv")
        saved = ti.save(j.db, pv.candidates, j.account_ids)
        self.assertEqual(self.by_key(saved.trade_ids, j)["T2"].symbol, GOLD_NAME)

    def test_2_a_symbol_the_journal_does_not_have(self):
        # ES isn't one of the journal's symbols: the trade is saved under the contract root, with its exact
        # contract, and the P/L from config.CONTRACT_SPECS (ES: $12.50 per 0.25 = $50 a point; 2 x 4.5 x 50 = 450).
        head = (SAMPLE_DIR / "tradovate_fills.csv").read_text(encoding="utf-8").splitlines()[0]
        rows = [head,
                "800000000001,800000000000,1,2026-12-07 14:35:00.000Z,2026-12-07,0,2,6900.0,true,1000001,"
                "800000000001,800000000000,12/08/2026 01:35:00,12/8/26,DEMO-25K-01, Buy,2,6900.00,-2,0,0.25,ESZ6,ES,"
                "E-mini S&P 500,2.0",
                "800000000008,800000000007,1,2026-12-07 14:50:00.000Z,2026-12-07,1,2,6904.5,true,1000001,"
                "800000000008,800000000007,12/08/2026 01:50:00,12/8/26,DEMO-25K-01, Sell,2,6904.50,-2,0,0.25,ESZ6,ES,"
                "E-mini S&P 500,2.0"]
        j = self.journal()
        table = ti.read_table("\r\n".join(rows) + "\r\n", name="Fills.csv")
        pv = ti.preview(table, "tradovate_fills", j.db, pc_offset=PC_OFFSET)
        saved = ti.save(j.db, pv.candidates, j.account_ids)
        self.assertEqual((len(saved.trade_ids), saved.failed), (1, []))
        t = j.db.trade(saved.trade_ids[0])
        self.assertEqual((t.symbol, t.contract), ("ES", "ESZ2026"))
        self.assertEqual((t.trade_date, t.trade_time, t.exit_time), ("2026-12-08", "01:35", "01:50"))
        self.assertEqual((t.outcome, t.amount, t.contracts), ("win", 450.0, 2))
        self.assertEqual(contracts.chart_symbol(t.symbol, t.contract), ("CME_MINI:ESZ2026", ""))
        self.assertEqual(sorted(j.db.symbols(active_only=False)), sorted(config.DEFAULT_SYMBOLS))

    def test_2_a_contract_with_no_dollar_value_is_saved_with_a_zero_amount(self):
        # config.CONTRACT_SPECS: "A contract not listed here gets no risk and a $0 amount to fill in" (the same as a
        # trade made by the screenshot import). ZB isn't listed. Bought 2 @ 118.5, sold 2 @ 119.0: a win by the prices.
        self.assertNotIn("ZB", config.CONTRACT_SPECS)
        head = (SAMPLE_DIR / "tradovate_fills.csv").read_text(encoding="utf-8").splitlines()[0]
        rows = [head,
                "800000000001,800000000000,1,2026-12-07 14:35:00.000Z,2026-12-07,0,2,118.5,true,1000001,"
                "800000000001,800000000000,12/08/2026 01:35:00,12/8/26,DEMO-25K-01, Buy,2,118.50,-2,0,0.25,ZBH7,ZB,"
                "T-Bond,2.0",
                "800000000008,800000000007,1,2026-12-07 14:50:00.000Z,2026-12-07,1,2,119.0,true,1000001,"
                "800000000008,800000000007,12/08/2026 01:50:00,12/8/26,DEMO-25K-01, Sell,2,119.00,-2,0,0.25,ZBH7,ZB,"
                "T-Bond,2.0"]
        j = self.journal()
        pv = ti.preview(ti.read_table("\r\n".join(rows) + "\r\n", name="Fills.csv"), "tradovate_fills", j.db,
                        pc_offset=PC_OFFSET)
        saved = ti.save(j.db, pv.candidates, j.account_ids)
        self.assertEqual((len(saved.trade_ids), saved.failed), (1, []))
        t = j.db.trade(saved.trade_ids[0])
        self.assertEqual((t.symbol, t.contract, t.outcome, t.amount, t.pnl), ("ZB", "ZBH2027", "win", 0.0, 0.0))
        self.assertEqual((t.entry_price, t.exit_price, t.contracts), (118.5, 119.0, 2))
        self.assertEqual(len(j.db.trade_fills(t.id)), 2)

    def test_2_trades_are_saved_oldest_first(self):
        # New ids in the order the trades happened, whatever order the rows are ticked or listed in.
        j = self.journal()
        pv = make_preview(j.db, "tradovate_fills.csv")
        saved = ti.save(j.db, list(reversed(pv.candidates)), j.account_ids)
        self.assertEqual(saved.trade_ids, sorted(saved.trade_ids))
        when = [(t.trade_date, t.trade_time) for t in (j.db.trade(i) for i in saved.trade_ids)]
        self.assertEqual(when, sorted(when))
        self.assertEqual(len(when), 9)


class SaveEveryFormat(DbCase):
    """The same trades must end up in the journal whichever export they came from."""

    def test_2_every_format_saves_the_expected_trades(self):
        for name, (_fmt, _extra, keys) in SAMPLES.items():
            with self.subTest(file=name):
                j = self.journal()
                before_old = trade_rows(j.db.conn, j.old_ids)
                pv, saved = self.import_file(name, j)
                self.assertEqual(saved.failed, [])
                trades = self.by_key(saved.trade_ids, j)
                self.assertEqual(set(trades), keys)
                self.assertEqual(j.count(), 5 + len(keys))
                self.assertEqual(trade_rows(j.db.conn, j.old_ids), before_old, "an existing trade changed")
                tag_id = ti.import_tag_id(j.db)
                for key, t in trades.items():
                    e = EXPECTED[key]
                    where = f"{name} {key}"
                    self.assertEqual((t.trade_date, t.trade_time, t.exit_time),
                                     (e["date"], e["time"], e["exit_time"]), where)
                    self.assertEqual(t.symbol, JOURNAL_SYMBOL[e["symbol"][:3]], where)
                    self.assertEqual(t.contract, STORED_CONTRACT[e["symbol"]], where)
                    self.assertEqual(t.contracts, e["contracts"], where)
                    self.assertAlmostEqual(t.entry_price, e["entry"], delta=0.0001, msg=where)
                    self.assertAlmostEqual(t.exit_price, e["exit"], delta=0.0001, msg=where)
                    self.assertAlmostEqual(t.pnl, e["pnl"], places=2, msg=where)
                    self.assertEqual(t.outcome, "breakeven" if e["pnl"] == 0 else "win" if e["pnl"] > 0 else "loss",
                                     where)
                    self.assertEqual(t.tag_ids, {tag_id}, where)
                    # only the Orders report says what closed a trade (here always a market order). The one that was
                    # closed in part and added to again has neither: its exits are for more than its 4 contracts.
                    ended = "manual" if name == "tradovate_orders.csv" and key != "T4" else ""
                    self.assertEqual((t.strategy, t.notes, t.screenshot, t.exit_outcome), ("", "", "", ended), where)
                    # only the Orders report lists orders, and in the sample only T1 has one (a cancelled Sell
                    # Stop at 25580 for its 2 MNQ: 20 points = 80 ticks x $0.50 x 2 = $80); no file gives a target
                    read = (25580.0, None, 80.0, None) if (name, key) == ("tradovate_orders.csv", "T1") else (None,) * 4
                    self.assertEqual((t.stop_price, t.target_price, t.risk_amount, t.rr), read, where)
                    self.assertEqual((t.needs_review, t.pnl_override), (False, bool(ended)), where)
                    want_account = j.acc_apex if e["account"] == A2 and name not in (
                        "tradovate_performance.csv", "deepcharts.csv") else j.acc25
                    self.assertEqual(t.account_id, want_account, where)
                    fills = j.db.trade_fills(t.id)
                    self.assertTrue(fills, f"{where}: no fills linked")
                    self.assertTrue(all(f["fill_key"].startswith("csv:") for f in fills), where)
                    self.assertEqual(sum(f["qty"] for f in fills if f["side"] == "buy"),
                                     sum(f["qty"] for f in fills if f["side"] == "sell"), where)
                    self.assertEqual(contracts.chart_symbol(t.symbol, t.contract), (TV_CONTRACT[e["symbol"]], ""),
                                     where)


# ---- (3) the same file twice --------------------------------------------------------------------------------

class SameFileTwice(DbCase):
    def test_3_second_import_of_the_same_file_is_all_duplicates(self):
        for name, (_fmt, _extra, keys) in SAMPLES.items():
            with self.subTest(file=name):
                j = self.journal()
                _pv, saved = self.import_file(name, j)
                trades = self.by_key(saved.trade_ids, j)
                before, changes = snapshot(j.db.conn), j.db.conn.total_changes
                again = make_preview(j.db, name)
                closed = [c for c in again.candidates if c.status != ti.OPEN]
                self.assertEqual({candidate_key(c) for c in closed}, keys)
                self.assertEqual(len(closed), len(keys))
                for c in closed:
                    key = candidate_key(c)
                    self.assertEqual(c.status, ti.DUPLICATE, f"{key} is offered as a new trade again")
                    self.assertTrue(c.certain, f"{key}: the very same file, but only a 'looks like' ({c.reason})")
                    self.assertFalse(c.include, f"{key} is a duplicate but ticked")
                    self.assertEqual(c.duplicate_of, trades[key].id, f"{key} points at the wrong trade: {c.reason}")
                    self.assertTrue(c.reason)
                for c in again.candidates:
                    if c.status == ti.OPEN:
                        self.assertFalse(c.include)
                self.assertEqual(again.new, [])
                result = ti.save(j.db, again.candidates, j.account_ids)
                self.assertEqual((result.trade_ids, result.failed, result.backup), ([], [], None))
                self.assertSameDatabase(before, j.db.conn, "the second import")
                self.assertEqual(j.db.conn.total_changes, changes)

    def test_3_part_of_the_file_first_then_all_of_it(self):
        first, saved_first = self.import_file("tradovate_fills_first_two_days.csv")
        self.assertEqual(set(self.by_key(saved_first.trade_ids)), {"T1", "T9", "T2", "T3"})
        full = make_preview(self.db, "tradovate_fills.csv")
        status = {candidate_key(c): c for c in full.candidates if c.status != ti.OPEN}
        for key in ("T1", "T9", "T2", "T3"):
            self.assertEqual((status[key].status, status[key].certain, status[key].include),
                             (ti.DUPLICATE, True, False), key)
        for key in ("T4", "T5", "T6", "T7", "T8"):
            self.assertEqual((status[key].status, status[key].include), (ti.NEW, True), key)
        saved = ti.save(self.db, full.candidates, self.j.account_ids)
        self.assertEqual(set(self.by_key(saved.trade_ids)), {"T4", "T5", "T6", "T7", "T8"})
        self.assertEqual(self.j.count(), 5 + 9)
        self.assertEqual(len(self.j.imported_tags()), 1)

    def test_3_the_same_file_again_with_another_time_zone_picked(self):
        # The second time the "Times in the file" box is set differently (or the PC's clock offset differs):
        # every time in the preview shifts, but these are still the same rows of the same file.
        for name, (fmt, extra, keys) in SAMPLES.items():
            with self.subTest(file=name):
                j = self.journal()
                _pv, saved = self.import_file(name, j)
                self.assertEqual(len(saved.trade_ids), len(keys))
                other = dict(copy.deepcopy(extra), zone=ti.Zone("America/Chicago"))
                again = ti.preview(ti.read_table(SAMPLE_DIR / name), fmt, j.db, pc_offset=0, **other)
                closed = [c for c in again.candidates if c.status != ti.OPEN]
                self.assertEqual(len(closed), len(keys))
                for c in closed:
                    self.assertEqual((c.status, c.certain, c.include), (ti.DUPLICATE, True, False),
                                     f"{c.symbol} {c.entry_at}: {c.reason or 'offered as new'}")
                self.assertEqual(set(c.duplicate_of for c in closed), set(saved.trade_ids))
                self.assertEqual(ti.save(j.db, again.candidates, j.account_ids).trade_ids, [])
                self.assertEqual(j.count(), 5 + len(keys))

    def test_3_still_a_duplicate_after_the_trade_was_edited(self):
        _pv, saved = self.import_file()
        trades = self.by_key(saved.trade_ids)
        t = self.db.trade(trades["T2"].id)
        t.trade_time, t.entry_price, t.stop_price, t.risk_amount, t.strategy = "09:00", 3649.0, 3660.0, 300.0, "Reversal"
        t.notes = "Finished by hand."
        self.db.save_trade(t)
        self.assertEqual(len(self.db.trade_fills(t.id)), 2, "editing the trade dropped its imported fills")
        again = make_preview(self.db, "tradovate_fills.csv")
        self.assertEqual(again.new, [], "an edited imported trade is offered as new again")
        c = next(c for c in again.candidates if c.symbol == "MGCG7" and c.direction == "short")
        self.assertEqual((c.status, c.certain, c.include, c.duplicate_of), (ti.DUPLICATE, True, False, t.id))

    def test_3_a_deleted_imported_trade_can_be_imported_again(self):
        _pv, saved = self.import_file()
        trades = self.by_key(saved.trade_ids)
        self.db.delete_trade(trades["T4"].id)
        again = make_preview(self.db, "tradovate_fills.csv")
        self.assertEqual([candidate_key(c) for c in again.new], ["T4"])
        self.assertTrue(again.new[0].include)
        result = ti.save(self.db, again.candidates, self.j.account_ids)
        self.assertEqual(set(self.by_key(result.trade_ids)), {"T4"})
        self.assertEqual(self.j.count(), 5 + 9)


# ---- (4) the same trades from another export ----------------------------------------------------------------

class CrossFormat(DbCase):
    def check(self, first: str, then: str):
        j = self.journal()
        _pv, saved = self.import_file(first, j)
        trades = self.by_key(saved.trade_ids, j)
        in_journal, in_file = SAMPLES[first][2], SAMPLES[then][2]
        before, changes = snapshot(j.db.conn), j.db.conn.total_changes
        pv = make_preview(j.db, then)
        self.assertSameDatabase(before, j.db.conn, f"previewing {then}")
        closed = {candidate_key(c): c for c in pv.candidates if c.status != ti.OPEN}
        self.assertEqual(set(closed), in_file, f"{then} doesn't hold the trades it should")
        kinds = {}
        for key in sorted(in_file):
            c = closed[key]
            kinds[key] = "new" if c.status == ti.NEW else "certain" if c.certain else "probable"
            if key in in_journal:
                self.assertEqual(c.status, ti.DUPLICATE,
                                 f"{key} from {then} is already in the journal (from {first}) but is offered as new")
                self.assertFalse(c.include, f"{key}: a duplicate that is still ticked")
                self.assertEqual(c.duplicate_of, trades[key].id,
                                 f"{key} from {then} is matched to trade #{c.duplicate_of}, not #{trades[key].id} "
                                 f"({c.reason})")
                self.assertIn(f"the trade of {journal_label(trades[key])}", c.reason)
                self.assertNotIn(f"#{trades[key].id}", c.reason, "a journal number is shown to the user")
            else:
                self.assertEqual(c.status, ti.NEW, f"{key} isn't in the journal, but: {c.reason}")
                self.assertTrue(c.include, key)
                self.assertIsNone(c.duplicate_of)
        # Which kind: the same executions, at the same second, size and price, are the same trade for certain,
        # whether they are recognised by Tradovate's numbers or by time, size and entry price.
        not_certain = {k: v for k, v in kinds.items() if k in in_journal and v != "certain"}
        self.assertEqual(not_certain, {}, f"{first} then {then}: kinds {kinds}")
        for c in pv.candidates:
            if c.status == ti.OPEN:
                self.assertFalse(c.include)
                self.assertIsNone(c.duplicate_of, "the open position was matched to a journal trade")
        result = ti.save(j.db, pv.candidates, j.account_ids)
        self.assertEqual(set(self.by_key(result.trade_ids, j)), in_file - in_journal)
        self.assertEqual(j.count(), 5 + len(in_journal | in_file))
        return kinds

    def test_4_after_the_fills_report_every_other_format_is_all_duplicates(self):
        for name in OTHER_FORMATS:
            with self.subTest(then=name):
                kinds = self.check("tradovate_fills.csv", name)
                self.assertEqual(set(kinds.values()), {"certain"}, kinds)

    def test_4_the_reason_says_how_each_duplicate_was_recognised(self):
        # Files that carry Tradovate's fill or order numbers are recognised by those numbers; DeepCharts and a
        # one-row-per-trade file have none, so they are recognised by market, entry minute, size and entry price.
        for name in OTHER_FORMATS:
            with self.subTest(then=name):
                j = self.journal()
                self.import_file("tradovate_fills.csv", j)
                pv = make_preview(j.db, name)
                self.assertEqual(len(pv.duplicates), len(SAMPLES[name][2]))
                for c in pv.duplicates:
                    self.assertIn("already in your journal", c.reason)
                    self.assertIn("fills" if name in NUMBERED else "time", c.reason, c.reason)
                    self.assertNotIn("time" if name in NUMBERED else "fills", c.reason, c.reason)
                self.assertIn(f"{len(pv.duplicates)} already in your journal", pv.summary())
                self.assertIn("0 new", pv.summary())

    def test_4_the_fills_report_after_any_other_format(self):
        # The other way round: T9 (the second account) is only new when the first file didn't hold it.
        for name in OTHER_FORMATS:
            with self.subTest(first=name):
                self.check(name, "tradovate_fills.csv")

    def test_4_between_the_other_formats(self):
        for first, then in (("tradovate_orders.csv", "tradovate_performance.csv"),
                            ("tradovate_performance.csv", "tradovate_position_history.csv"),
                            ("deepcharts.csv", "generic_trades.csv"),
                            ("generic_trades.csv", "deepcharts.csv"),
                            ("tradovate_position_history.csv", "generic_fills_semicolon.csv"),
                            ("generic_fills_semicolon.csv", "tradovate_orders.csv")):
            with self.subTest(first=first, then=then):
                self.check(first, then)

    def test_4_existing_trades_are_never_mistaken_for_duplicates(self):
        # The seeded trades are in other weeks: nothing in any sample may be matched to them.
        for name in SAMPLES:
            with self.subTest(file=name):
                pv = make_preview(self.db, name)
                self.assertEqual(pv.duplicates, [], [c.reason for c in pv.duplicates])
                self.assertEqual({candidate_key(c) for c in pv.new}, SAMPLES[name][2])


class OrderNumbers(DbCase):
    """A generic one-fill-per-row file with an "ID" column: guess_mapping takes it for the order / fill number."""
    HEAD = "Symbol,Side,Qty,Price,Time,ID\n"
    MONDAY = HEAD + "MNQZ6,Buy,1,25600,2026-12-01 01:35:10,1\nMNQZ6,Sell,1,25610,2026-12-01 01:45:10,2\n"
    # another market, a week later, other prices and size: nothing in common but the numbering starting at 1 again
    NEXT_WEEK = HEAD + "MGCG7,Sell,2,3650,2026-12-08 10:05:00,1\nMGCG7,Buy,2,3645,2026-12-08 10:20:00,2\n"

    def preview_text(self, text: str):
        table = ti.read_table(text, name="export.csv")
        mapping = ti.guess_mapping(table)
        self.assertEqual((mapping["kind"], mapping["cols"].get("order_id")), ("fills", "ID"))
        return ti.preview(table, "generic", self.db, zone=SYDNEY, mapping=mapping, pc_offset=PC_OFFSET)

    def test_4_the_same_numbered_file_again_is_a_duplicate(self):
        first = self.preview_text(self.MONDAY)
        saved = ti.save(self.db, first.candidates, self.j.account_ids)
        self.assertEqual((len(saved.trade_ids), saved.failed), (1, []))
        again = self.preview_text(self.MONDAY)
        self.assertEqual([(c.status, c.certain, c.include, c.duplicate_of) for c in again.candidates],
                         [(ti.DUPLICATE, True, False, saved.trade_ids[0])])

    # Regression test (was a bug, fixed): an order number alone (no market, time or price) makes a "certain" duplicate
    def test_4_another_file_whose_numbers_start_at_1_again_is_not_a_duplicate(self):
        first = self.preview_text(self.MONDAY)
        saved = ti.save(self.db, first.candidates, self.j.account_ids)
        self.assertEqual(len(saved.trade_ids), 1)
        other = self.preview_text(self.NEXT_WEEK)
        self.assertEqual(len(other.candidates), 1)
        c = other.candidates[0]
        self.assertEqual((c.symbol, c.direction, c.trade_date, c.trade_time), ("MGCG7", "short", "2026-12-08", "10:05"))
        self.assertEqual((c.status, c.include, c.duplicate_of), (ti.NEW, True, None),
                         f"a gold short on 8 Dec is flagged as the MNQ long of 1 Dec: {c.reason}")


# ---- (5) a trade typed by hand ---------------------------------------------------------------------------

class HandTyped(DbCase):
    def hand_trade(self, **kw) -> int:
        base = dict(account_id=self.j.acc25, trade_date="2026-12-01", trade_time="01:33", symbol=MNQ_NAME,
                    strategy="Pullback", outcome="win", amount=120.0, entry_price=25598.75, stop_price=25580.0,
                    risk_amount=75.0, contracts=2.0, notes="typed by hand")
        base.update(kw)
        return self.db.save_trade(Trade(**base))

    def test_5_a_hand_typed_trade_two_minutes_earlier_is_a_probable_duplicate(self):
        mine = self.hand_trade()
        row_before = trade_rows(self.db.conn, [mine])
        pv = make_preview(self.db, "tradovate_fills.csv")
        by = {candidate_key(c): c for c in pv.candidates if c.status != ti.OPEN}
        t1 = by["T1"]
        self.assertEqual(t1.status, ti.DUPLICATE, "T1 (01:35) next to a hand-typed MNQ trade at 01:33 isn't flagged")
        self.assertFalse(t1.certain, "a look-alike was called a certain duplicate")
        self.assertFalse(t1.include)
        self.assertEqual(t1.duplicate_of, mine)
        self.assertEqual(t1.reason, "looks like the trade of 1 Dec 2026, 1:33 am already in your journal "
                                    "(same market, about the same time)")
        for key in ALL_KEYS - {"T1"}:   # one journal trade can only be the twin of one imported trade
            self.assertEqual((by[key].status, by[key].include), (ti.NEW, True), f"{key}: {by[key].reason}")
        self.assertEqual(len(pv.duplicates), 1)
        saved = ti.save(self.db, pv.candidates, self.j.account_ids)
        self.assertEqual(set(self.by_key(saved.trade_ids)), ALL_KEYS - {"T1"})
        self.assertEqual(trade_rows(self.db.conn, [mine]), row_before, "the hand-typed trade was changed")

    def test_5_every_format_flags_it(self):
        mine = self.hand_trade()
        for name in SAMPLES:
            with self.subTest(file=name):
                pv = make_preview(self.db, name)
                flagged = {candidate_key(c): c for c in pv.duplicates}
                self.assertEqual(set(flagged), {"T1"})
                self.assertEqual((flagged["T1"].certain, flagged["T1"].include, flagged["T1"].duplicate_of),
                                 (False, False, mine))

    def test_5_a_hand_typed_trade_with_no_time_on_the_same_day(self):
        mine = self.hand_trade(trade_date="2026-12-02", trade_time="", symbol=GOLD_NAME, entry_price=3670.0,
                               stop_price=None, risk_amount=None, contracts=None)
        pv = make_preview(self.db, "tradovate_fills.csv")
        flagged = {candidate_key(c): c for c in pv.duplicates}
        self.assertEqual(set(flagged), {"T6"}, {k: c.reason for k, c in flagged.items()})   # T6: long 1 MGC @ 3670
        self.assertEqual((flagged["T6"].certain, flagged["T6"].include, flagged["T6"].duplicate_of),
                         (False, False, mine))

    def test_5_the_same_trade_typed_exactly_is_a_duplicate_too(self):
        mine = self.hand_trade(trade_time="01:35", entry_price=25600.0)
        pv = make_preview(self.db, "tradovate_fills.csv")
        flagged = {candidate_key(c): c for c in pv.duplicates}
        self.assertEqual(set(flagged), {"T1"})
        self.assertEqual((flagged["T1"].include, flagged["T1"].duplicate_of), (False, mine))

    def test_5_another_market_or_another_time_is_not_a_duplicate(self):
        self.hand_trade(symbol="BTC", entry_price=91000.0)                 # same minute, another market
        self.hand_trade(trade_date="2026-11-30", trade_time="23:20")       # same market, over two hours earlier
        self.hand_trade(trade_date="2026-12-08", trade_time="01:35")       # same clock time, a week later
        pv = make_preview(self.db, "tradovate_fills.csv")
        self.assertEqual(pv.duplicates, [], [c.reason for c in pv.duplicates])
        self.assertEqual(len(pv.new), 9)
        self.assertTrue(all(c.include for c in pv.new))


# ---- (6) imported trades still missing a stop or the risk -------------------------------------------------

class Unfinished(DbCase):
    def test_6_lists_exactly_the_imported_trades_and_shrinks(self):
        self.assertEqual((ti.unfinished(self.db), ti.unfinished_count(self.db)), ([], 0))
        _pv, saved = self.import_file()
        ids = set(saved.trade_ids)
        trades = self.by_key(saved.trade_ids)
        listed = ti.unfinished(self.db)
        self.assertEqual({t.id for t in listed}, ids)
        self.assertEqual(len(listed), 9)
        self.assertEqual(ti.unfinished_count(self.db), 9)
        # newest first, like every list in the journal
        order = [(t.trade_date, t.trade_time) for t in listed]
        self.assertEqual(order, sorted(order, reverse=True))
        # the seeded gold trade has no stop and no risk either, but it wasn't imported
        self.assertNotIn(self.j.old_ids[2], {t.id for t in listed})

        a = self.db.trade(trades["T1"].id)
        a.stop_price = 25580.0                      # a stop but no risk yet: still unfinished
        self.db.save_trade(a)
        self.assertEqual(ti.unfinished_count(self.db), 9)
        self.assertIn(a.id, {t.id for t in ti.unfinished(self.db)})

        b = self.db.trade(trades["T2"].id)
        b.risk_amount = 90.0                        # the risk but no stop: still unfinished
        self.db.save_trade(b)
        self.assertEqual(ti.unfinished_count(self.db), 9)

        a = self.db.trade(a.id)
        a.risk_amount = 80.0                        # both: done
        self.db.save_trade(a)
        self.assertEqual(ti.unfinished_count(self.db), 8)
        self.assertEqual({t.id for t in ti.unfinished(self.db)}, ids - {a.id})
        self.assertEqual(self.db.trade(a.id).tag_ids, {ti.import_tag_id(self.db)}, "finishing a trade lost its tag")
        self.assertAlmostEqual(self.db.trade(a.id).r_multiple, 122.0 / 80.0)

        b = self.db.trade(b.id)
        b.stop_price = 3653.0
        self.db.save_trade(b)
        self.assertEqual(ti.unfinished_count(self.db), 7)
        self.assertEqual({t.id for t in ti.unfinished(self.db)}, ids - {a.id, b.id})

    def test_6_count_and_list_always_agree(self):
        _pv, saved = self.import_file("tradovate_fills_first_two_days.csv")
        self.assertEqual(ti.unfinished_count(self.db), len(ti.unfinished(self.db)))
        self.assertEqual(ti.unfinished_count(self.db), 4)
        self.db.delete_trade(saved.trade_ids[0])
        self.assertEqual((ti.unfinished_count(self.db), len(ti.unfinished(self.db))), (3, 3))

    def test_6_a_trade_whose_imported_tag_was_taken_off_is_not_listed(self):
        _pv, saved = self.import_file("tradovate_fills_first_two_days.csv")
        t = self.db.trade(saved.trade_ids[0])
        t.tag_ids = set()
        self.db.save_trade(t)
        self.assertEqual(ti.unfinished_count(self.db), 3)
        self.assertNotIn(t.id, {x.id for x in ti.unfinished(self.db)})


# ---- (7) the Imported tag -----------------------------------------------------------------------------------

class ImportedTag(DbCase):
    def test_7_created_once_by_the_first_import(self):
        self.assertIsNone(ti.import_tag_id(self.db))
        self.assertEqual(self.j.imported_tags(), [])
        tags_before = self.j.count("tags")
        _pv, first = self.import_file("tradovate_fills_first_two_days.csv")
        tag_id = ti.import_tag_id(self.db)
        self.assertIsNotNone(tag_id)
        self.assertEqual(self.j.imported_tags(), [(tag_id, "Source", "Imported", 1)])
        self.assertEqual(self.db.setting(ti.TAG_SETTING), str(tag_id))
        _pv, second = self.import_file("tradovate_fills.csv")
        self.assertEqual(len(second.trade_ids), 5)
        self.assertEqual(self.j.count("tags"), tags_before + 1, "a second Imported tag was made")
        self.assertEqual(ti.import_tag_id(self.db), tag_id)
        for tid in first.trade_ids + second.trade_ids:
            self.assertEqual(self.db.trade(tid).tag_ids, {tag_id})

    def test_7_survives_a_rename(self):
        _pv, first = self.import_file("tradovate_fills_first_two_days.csv")
        tag_id = ti.import_tag_id(self.db)
        tags_before = self.j.count("tags")
        self.db.rename_tag(tag_id, "From my broker")
        self.assertEqual(ti.import_tag_id(self.db), tag_id)
        self.assertEqual(ti.unfinished_count(self.db), 4)
        _pv, second = self.import_file("tradovate_fills.csv")
        self.assertEqual(self.j.count("tags"), tags_before, "a new tag was created instead of using the renamed one")
        self.assertEqual(self.j.imported_tags(), [])
        self.assertEqual(self.db.tags_by_id()[tag_id].name, "From my broker")
        for tid in second.trade_ids:
            self.assertEqual(self.db.trade(tid).tag_ids, {tag_id})
        self.assertEqual(ti.unfinished_count(self.db), 9)
        self.assertEqual(ti.import_tag_id(self.db), tag_id)

    def test_7_reactivated_if_archived(self):
        _pv, _first = self.import_file("tradovate_fills_first_two_days.csv")
        tag_id = ti.import_tag_id(self.db)
        self.db.set_tag_active(tag_id, False)
        # looking it up, or building a preview, doesn't switch it back on...
        self.assertEqual(ti.import_tag_id(self.db), tag_id)
        make_preview(self.db, "tradovate_fills.csv")
        self.assertFalse(self.db.tags_by_id()[tag_id].active)
        self.assertEqual(ti.unfinished_count(self.db), 4, "archiving the tag hid the unfinished imported trades")
        # ...the next import does
        _pv, second = self.import_file("tradovate_fills.csv")
        self.assertTrue(self.db.tags_by_id()[tag_id].active)
        self.assertEqual(len(self.j.imported_tags()), 1)
        for tid in second.trade_ids:
            self.assertEqual(self.db.trade(tid).tag_ids, {tag_id})

    def test_7_a_tag_of_that_name_made_by_hand_is_used_not_duplicated(self):
        mine = self.db.add_tag("Source", "Imported")
        self.db.set_tag_active(mine, False)
        changes = self.db.conn.total_changes
        self.assertEqual(ti.import_tag_id(self.db), mine)
        self.assertEqual(self.db.conn.total_changes, changes, "just looking the tag up wrote to the database")
        _pv, saved = self.import_file("tradovate_fills_first_two_days.csv")
        self.assertEqual(saved.failed, [])
        self.assertEqual(self.j.imported_tags(), [(mine, "Source", "Imported", 1)])
        self.assertEqual(self.db.setting(ti.TAG_SETTING), str(mine))
        for tid in saved.trade_ids:
            self.assertEqual(self.db.trade(tid).tag_ids, {mine})

    def test_7_a_stale_or_broken_remembered_id_does_not_stop_an_import(self):
        for stale in ("999999", "not a number", "", "-3", "1.5"):
            with self.subTest(setting=stale):
                j = self.journal()
                j.db.set_setting(ti.TAG_SETTING, stale)
                self.assertIsNone(ti.import_tag_id(j.db))
                self.assertEqual(ti.unfinished_count(j.db), 0)
                _pv, saved = self.import_file("tradovate_fills_first_two_days.csv", j)
                self.assertEqual((len(saved.trade_ids), saved.failed), (4, []))
                tags = j.imported_tags()
                self.assertEqual(len(tags), 1)
                self.assertEqual(j.db.setting(ti.TAG_SETTING), str(tags[0][0]))
                self.assertEqual(ti.unfinished_count(j.db), 4)

    def test_7_the_remembered_id_never_points_at_somebody_elses_tag_by_accident(self):
        # The tag an import uses must be the Imported tag, not whichever tag happens to have a remembered id.
        _pv, saved = self.import_file("tradovate_fills_first_two_days.csv")
        tag = self.db.tags_by_id()[ti.import_tag_id(self.db)]
        self.assertEqual((tag.category, tag.name), ("Source", "Imported"))
        used_elsewhere = self.db.conn.execute(
            "SELECT COUNT(*) FROM trade_tags WHERE tag_id = ? AND trade_id IN ({})".format(
                ",".join(map(str, self.j.old_ids))), (tag.id,)).fetchone()[0]
        self.assertEqual(used_elsewhere, 0)


# ---- (8) remembered column mapping and accounts ----------------------------------------------------------

class Remembered(DbCase):
    def setUp(self):
        super().setUp()
        self.table = ti.read_table(SAMPLE_DIR / "generic_trades.csv")
        self.other = ti.read_table(SAMPLE_DIR / "generic_fills_semicolon.csv")

    def test_8_mapping_round_trip(self):
        self.assertIsNone(ti.saved_mapping(self.db, self.table))
        ti.remember_mapping(self.db, self.table, copy.deepcopy(GENERIC_TRADES_MAPPING))
        self.assertEqual(ti.saved_mapping(self.db, self.table), GENERIC_TRADES_MAPPING)
        self.assertIsNone(ti.saved_mapping(self.db, self.other), "a file with other columns got this mapping")
        ti.remember_mapping(self.db, self.other, copy.deepcopy(GENERIC_FILLS_MAPPING))
        self.assertEqual(ti.saved_mapping(self.db, self.other), GENERIC_FILLS_MAPPING)
        self.assertEqual(ti.saved_mapping(self.db, self.table), GENERIC_TRADES_MAPPING)
        # the remembered mapping really is usable: it produces the same trades
        pv = ti.preview(self.table, "generic", self.db, mapping=ti.saved_mapping(self.db, self.table),
                        pc_offset=PC_OFFSET)
        self.assertEqual({candidate_key(c) for c in pv.new}, ALL_KEYS)
        self.assertEqual(pv.parsed.zone.name, "Australia/Sydney", "the remembered time zone wasn't used")

    def test_8_mapping_survives_reopening_the_journal(self):
        ti.remember_mapping(self.db, self.table, copy.deepcopy(GENERIC_TRADES_MAPPING))
        again = dbm.Database(self.j.path)
        self.addCleanup(again.close)
        self.assertEqual(ti.saved_mapping(again, self.table), GENERIC_TRADES_MAPPING)

    def test_8_a_newer_mapping_replaces_the_older_one_for_the_same_columns(self):
        ti.remember_mapping(self.db, self.table, copy.deepcopy(GENERIC_TRADES_MAPPING))
        changed = copy.deepcopy(GENERIC_TRADES_MAPPING)
        changed["zone"] = "America/Chicago"
        del changed["cols"]["pnl"]
        ti.remember_mapping(self.db, self.table, changed)
        self.assertEqual(ti.saved_mapping(self.db, self.table), changed)
        self.assertEqual(len(json.loads(self.db.setting(ti.MAPPINGS_SETTING))), 1)

    def test_8_only_the_twenty_most_recent_layouts_are_kept(self):
        tables = [ti.read_table(f"Symbol,Side,Qty,Price,When,Extra{i}\nMNQZ6,Buy,1,25600,2026-12-01 01:35:10,x\n")
                  for i in range(25)]
        mapping = {"kind": "fills", "cols": {"symbol": "Symbol", "side": "Side", "qty": "Qty", "price": "Price",
                                              "date": "When"}, "day_first": None, "zone": ""}
        for t in tables:
            ti.remember_mapping(self.db, t, copy.deepcopy(mapping))
        self.assertEqual(len(json.loads(self.db.setting(ti.MAPPINGS_SETTING))), 20)
        for t in tables[:5]:
            self.assertIsNone(ti.saved_mapping(self.db, t))
        for t in tables[5:]:
            self.assertEqual(ti.saved_mapping(self.db, t), mapping)
        ti.remember_mapping(self.db, tables[5], copy.deepcopy(mapping))    # used again: now the newest
        ti.remember_mapping(self.db, tables[0], copy.deepcopy(mapping))    # pushes out the oldest, which is tables[6]
        self.assertIsNone(ti.saved_mapping(self.db, tables[6]))
        self.assertEqual(ti.saved_mapping(self.db, tables[5]), mapping)
        self.assertEqual(ti.saved_mapping(self.db, tables[0]), mapping)

    def test_8_corrupt_mapping_setting_is_tolerated(self):
        for junk in ("{not json", "", "null", "[1, 2, 3]", '"text"', "42", "{}", '{"other|file": 5}',
                     json.dumps({self.table.signature: "oops"}), json.dumps({self.table.signature: None}),
                     json.dumps({self.table.signature: {"kind": "nonsense", "cols": {}}}),
                     json.dumps({self.table.signature: {"cols": {"symbol": "Instrument"}}}),
                     json.dumps({self.table.signature: [1, 2]})):
            with self.subTest(setting=junk):
                self.db.set_setting(ti.MAPPINGS_SETTING, junk)
                self.assertIsNone(ti.saved_mapping(self.db, self.table))
                ti.remember_mapping(self.db, self.table, copy.deepcopy(GENERIC_TRADES_MAPPING))
                self.assertEqual(ti.saved_mapping(self.db, self.table), GENERIC_TRADES_MAPPING)

    def check_corrupt_columns(self, cols):
        # Valid JSON of the wrong shape (a hand-edited or half-written setting) must not crash the Import window:
        # the mapping is forgotten, or comes back with the unusable columns left out.
        self.db.set_setting(ti.MAPPINGS_SETTING, json.dumps({self.table.signature: {"kind": "trades", "cols": cols}}))
        found = ti.saved_mapping(self.db, self.table)
        if found is not None:
            self.assertIsInstance(found.get("cols"), dict)
            self.assertTrue(all(v in self.table.headers for v in found["cols"].values()))

    def test_8_remembered_columns_that_are_not_in_the_file_are_left_out(self):
        for cols in ({"symbol": 5}, {"symbol": "No such column"}, {}, None):
            with self.subTest(cols=cols):
                self.check_corrupt_columns(cols)
                self.assertEqual(ti.saved_mapping(self.db, self.table)["cols"], {})
        self.check_corrupt_columns({"symbol": "No such column", "qty": "Size"})
        self.assertEqual(ti.saved_mapping(self.db, self.table)["cols"], {"qty": "Size"})

    # Regression test (was a bug, fixed): saved_mapping raises AttributeError when "cols" isn't a JSON object
    def test_8_remembered_columns_that_are_text_are_tolerated(self):
        self.check_corrupt_columns("Instrument")

    # Regression test (was a bug, fixed): the same, AttributeError
    def test_8_remembered_columns_that_are_a_list_are_tolerated(self):
        self.check_corrupt_columns(["Instrument"])

    # Regression test (was a bug, fixed): the same, AttributeError
    def test_8_remembered_columns_that_are_a_number_are_tolerated(self):
        self.check_corrupt_columns(7)

    # Regression test (was a bug, fixed): saved_mapping raises TypeError (unhashable) when a column name is a list
    def test_8_a_remembered_column_name_that_is_a_list_is_tolerated(self):
        self.check_corrupt_columns({"symbol": ["Instrument"]})

    # Regression test (was a bug, fixed): an unreadable remembered zone raises ValueError / AttributeError in preview
    def test_8_a_remembered_time_zone_that_cannot_be_read_does_not_crash_the_preview(self):
        for zone in ("offset:abc", 5, ["Australia/Sydney"]):
            with self.subTest(zone=zone):
                mapping = dict(copy.deepcopy(GENERIC_TRADES_MAPPING), zone=zone)
                self.db.set_setting(ti.MAPPINGS_SETTING, json.dumps({self.table.signature: mapping}))
                found = ti.saved_mapping(self.db, self.table)
                if found is None:
                    continue   # forgotten: fine
                try:
                    pv = ti.preview(self.table, "generic", self.db, mapping=found, pc_offset=PC_OFFSET)
                except ti.CsvError:
                    continue   # a message for the user: fine
                self.assertEqual(len(pv.candidates), 9)

    # Regression test (was a bug, fixed): header found without regard to capitals, its columns compared with them
    def test_8_same_columns_in_other_capitals_get_a_usable_mapping_or_none(self):
        # The header row is recognised without regard to capitals (Table.signature is lower-cased). Then the
        # remembered columns must still be usable for that file, or the mapping must count as not remembered:
        # never "these are the columns you chose last time" with every column blank.
        ti.remember_mapping(self.db, self.table, copy.deepcopy(GENERIC_TRADES_MAPPING))
        text = (SAMPLE_DIR / "generic_trades.csv").read_bytes().decode("utf-8-sig")
        head, _, rest = text.partition("\r\n")
        shouting = ti.read_table(head.upper() + "\r\n" + rest)
        self.assertEqual(shouting.signature, self.table.signature)
        found = ti.saved_mapping(self.db, shouting)
        if found is not None:
            self.assertEqual(ti.missing_fields(found), [],
                             "the mapping is reported as remembered, but its columns are gone")

    def test_8_accounts_round_trip(self):
        self.assertEqual(ti.saved_accounts(self.db), {})
        ti.remember_accounts(self.db, {A1: self.j.acc25, A2: self.j.acc_apex})
        self.assertEqual(ti.saved_accounts(self.db), {A1: self.j.acc25, A2: self.j.acc_apex})
        ti.remember_accounts(self.db, {A2: self.j.acc50, "OTHER-01": self.j.acc25})   # one changed, one added
        self.assertEqual(ti.saved_accounts(self.db), {A1: self.j.acc25, A2: self.j.acc50, "OTHER-01": self.j.acc25})
        again = dbm.Database(self.j.path)
        self.addCleanup(again.close)
        self.assertEqual(ti.saved_accounts(again), {A1: self.j.acc25, A2: self.j.acc50, "OTHER-01": self.j.acc25})
        for value in ti.saved_accounts(again).values():
            self.assertIsInstance(value, int)

    def test_8_corrupt_accounts_setting_is_tolerated(self):
        for junk in ("{not json", "", "null", "[1, 2]", '"text"', "7", '{"A": "x"}', '{"A": null}', '{"A": [1]}',
                     '{"A": {"id": 1}}', '{"A": NaN}'):
            with self.subTest(setting=junk):
                self.db.set_setting(ti.ACCOUNTS_SETTING, junk)
                self.assertEqual(ti.saved_accounts(self.db), {})
                ti.remember_accounts(self.db, {A1: self.j.acc25})
                self.assertEqual(ti.saved_accounts(self.db), {A1: self.j.acc25})

    # Regression test (was a bug, fixed): saved_accounts lets OverflowError through (int(inf))
    def test_8_accounts_setting_with_a_number_too_big_to_be_an_id_is_tolerated(self):
        self.db.set_setting(ti.ACCOUNTS_SETTING, '{"A": 1e999}')
        self.assertEqual(ti.saved_accounts(self.db), {})

    # Regression test (was a bug, fixed): the same, OverflowError
    def test_8_accounts_setting_with_infinity_is_tolerated(self):
        self.db.set_setting(ti.ACCOUNTS_SETTING, '{"A": Infinity}')
        self.assertEqual(ti.saved_accounts(self.db), {})

    def test_8_the_account_of_a_file_with_no_account_column_is_not_remembered(self):
        # remember_accounts keeps a choice per account NAME in the file; a file without an Account column has no
        # name to remember it under, so the next import starts on the journal's usual account again.
        ti.remember_accounts(self.db, {"": self.j.acc_apex, A1: self.j.acc25})
        self.assertEqual(ti.saved_accounts(self.db), {A1: self.j.acc25})

    def test_8_remembering_does_not_touch_trades(self):
        before = trade_rows(self.db.conn, self.j.old_ids)
        ti.remember_mapping(self.db, self.table, copy.deepcopy(GENERIC_TRADES_MAPPING))
        ti.remember_accounts(self.db, {A1: self.j.acc25})
        self.assertEqual(trade_rows(self.db.conn, self.j.old_ids), before)
        self.assertEqual(self.j.count(), 5)
        self.assertEqual(self.j.imported_tags(), [])

    def test_8_same_columns_in_other_capitals_are_remembered_under_this_files_own_names(self):
        # After the fix: the remembered columns come back spelled the way THIS file spells them, so every box of
        # the columns page is filled and the file gives the same nine trades.
        ti.remember_mapping(self.db, self.table, copy.deepcopy(GENERIC_TRADES_MAPPING))
        text = (SAMPLE_DIR / "generic_trades.csv").read_bytes().decode("utf-8-sig")
        head, _, rest = text.partition("\r\n")
        shouting = ti.read_table(head.upper() + "\r\n" + rest)
        found = ti.saved_mapping(self.db, shouting)
        self.assertIsNotNone(found, "the same columns in capitals aren't recognised any more")
        self.assertEqual(found["cols"], {k: v.upper() for k, v in GENERIC_TRADES_MAPPING["cols"].items()})
        self.assertTrue(set(found["cols"].values()) <= set(shouting.headers))
        self.assertEqual((found["kind"], found["day_first"], found["zone"]), ("trades", True, "Australia/Sydney"))
        self.assertEqual(ti.missing_fields(found), [])
        pv = ti.preview(shouting, "generic", self.db, mapping=found, pc_offset=PC_OFFSET)
        self.assertEqual({candidate_key(c) for c in pv.new}, ALL_KEYS)
        usual = ti.preview(self.table, "generic", self.db, mapping=copy.deepcopy(GENERIC_TRADES_MAPPING),
                           pc_offset=PC_OFFSET)
        self.assertEqual([(p.line, p.reason) for p in pv.parsed.problems],
                         [(p.line, p.reason) for p in usual.parsed.problems])   # the sample's own bad rows, no more

    def test_8_remembering_over_a_corrupt_mappings_setting_works(self):
        for junk in ("{not json", "[1, 2]", '"text"', "7", "null", '{"x": 5}'):
            with self.subTest(setting=junk):
                self.db.set_setting(ti.MAPPINGS_SETTING, junk)
                self.assertIsNone(ti.saved_mapping(self.db, self.table))
                ti.remember_mapping(self.db, self.table, copy.deepcopy(GENERIC_TRADES_MAPPING))
                self.assertEqual(ti.saved_mapping(self.db, self.table), GENERIC_TRADES_MAPPING)

    def test_8_one_unreadable_layout_does_not_hide_the_others(self):
        ti.remember_mapping(self.db, self.other, copy.deepcopy(GENERIC_FILLS_MAPPING))
        saved = json.loads(self.db.setting(ti.MAPPINGS_SETTING))
        saved[self.table.signature] = {"kind": "trades", "cols": "Instrument", "zone": ["x"], "day_first": "yes"}
        self.db.set_setting(ti.MAPPINGS_SETTING, json.dumps(saved))
        self.assertEqual(ti.saved_mapping(self.db, self.other), GENERIC_FILLS_MAPPING)
        broken = ti.saved_mapping(self.db, self.table)
        if broken is not None:   # kept as "a trades file", with nothing in it that can't be used
            self.assertEqual((broken["kind"], broken["cols"], broken["zone"], broken["day_first"]),
                             ("trades", {}, "", None))


# ---- (9) the safety copy --------------------------------------------------------------------------------

class _Clock(datetime):
    """datetime whose now() is set by the test (backup_before names its file after the time)."""
    at = datetime(2030, 1, 1, 12, 0, 0)

    @classmethod
    def now(cls, tz=None):
        return cls.at


class Backup(DbCase):
    def setUp(self):
        super().setUp()
        self.folder = self.data_dir / "backups"   # trade_import.DATA_DIR is this test's own folder (DbCase.run)

    def test_9_save_makes_a_copy_of_the_journal_as_it_was(self):
        before = snapshot(self.db.conn)
        _pv, saved = self.import_file()
        self.assertEqual(len(saved.trade_ids), 9)
        self.assertIsNotNone(saved.backup)
        copy_path = Path(saved.backup)
        self.assertTrue(copy_path.is_file())
        self.assertEqual(copy_path.parent, self.folder)
        self.assertRegex(copy_path.name, r"^before-import-\d{4}-\d{2}-\d{2}-\d{6}\.db$")
        con = sqlite3.connect(copy_path)
        try:
            self.assertEqual(con.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(changed_tables(before, snapshot(con)), [],
                             "the safety copy isn't the journal as it was before the import")
            self.assertEqual(con.execute("SELECT COUNT(*) FROM trades").fetchone()[0], 5)
        finally:
            con.close()

    def test_9_the_copy_can_be_opened_as_a_journal_again(self):
        _pv, saved = self.import_file()
        restored = self.j.folder / "restored.db"
        shutil.copy2(saved.backup, restored)
        old = dbm.Database(restored)
        self.addCleanup(old.close)
        self.assertEqual(sorted(t.id for t in old.trades()), sorted(self.j.old_ids))
        self.assertAlmostEqual(sum(t.pnl for t in old.trades()), SEEDED_PNL, places=6)
        self.assertEqual(len(old.trade_fills(self.j.shot_trade)), 2)
        self.assertIsNone(ti.import_tag_id(old))

    def test_9_keeps_at_most_five(self):
        self.folder.mkdir()
        old = [self.folder / f"before-import-2000-01-{d:02d}-000000.db" for d in range(1, 8)]
        for p in old:
            p.write_bytes(b"old copy")
        daily = self.folder / "journal-2000-01-01.db"
        daily.write_bytes(b"daily backup")
        other = self.folder / "before-import-notes.txt"
        other.write_bytes(b"mine")
        new = ti.backup_before(self.db)
        self.assertIsNotNone(new)
        left = sorted(p.name for p in self.folder.glob("before-import-*.db"))
        self.assertEqual(len(left), 5)
        self.assertEqual(left, sorted([p.name for p in old[3:]] + [Path(new).name]))
        self.assertTrue(daily.is_file(), "a daily backup was deleted")
        self.assertTrue(other.is_file(), "a file that isn't a safety copy was deleted")

    def test_9_an_old_copy_that_cant_be_deleted_doesnt_unmake_the_new_one(self):
        """Was a bug: the copy was written, then an old one held open by another program couldn't be deleted, and
        backup_before() answered None: "No safety copy of your journal could be made", with the copy on disk."""
        self.folder.mkdir()
        old = [self.folder / f"before-import-2000-01-{d:02d}-000000.db" for d in range(1, 8)]
        for p in old:
            p.write_bytes(b"old copy")
        real = Path.unlink

        def unlink(path, *args, **kw):
            if path == old[0]:
                raise PermissionError(13, "The process cannot access the file because it is being used by another "
                                          "process")
            return real(path, *args, **kw)

        with mock.patch.object(Path, "unlink", unlink):
            new = ti.backup_before(self.db)
        self.assertIsNotNone(new, "the copy was made: it must not be reported as missing")
        con = sqlite3.connect(new)
        try:
            self.assertEqual(con.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(con.execute("SELECT COUNT(*) FROM trades").fetchone()[0], 5)
        finally:
            con.close()
        # the one that is held stays; the others that were due are tidied all the same
        self.assertEqual(sorted(p.name for p in self.folder.glob("before-import-*.db")),
                         sorted([old[0].name] + [p.name for p in old[3:]] + [Path(new).name]))

    def test_9_a_folder_that_cant_be_listed_doesnt_unmake_the_new_one_either(self):
        def glob(_path, _pattern):
            raise PermissionError(13, "Access is denied")

        with mock.patch.object(Path, "glob", glob):
            new = ti.backup_before(self.db)
        self.assertIsNotNone(new)
        self.assertTrue(Path(new).is_file())

    def test_9_a_copy_that_cant_be_written_is_still_none(self):
        def backup_to(_target):
            raise OSError(28, "No space left on device")

        with mock.patch.object(self.db, "backup_to", backup_to):
            self.assertIsNone(ti.backup_before(self.db))
        self.assertEqual(self.safety_copies(), [])

    def test_9_many_imports_in_a_row(self):
        made = []
        with mock.patch.object(ti, "datetime", _Clock):
            for i in range(8):
                _Clock.at = datetime(2030, 1, 1, 12, 0, i)
                made.append(Path(ti.backup_before(self.db)))
        self.assertEqual(len(set(made)), 8)
        left = sorted(self.folder.glob("before-import-*.db"))
        self.assertEqual(left, sorted(made[-5:]))
        for p in left:
            con = sqlite3.connect(p)
            try:
                self.assertEqual(con.execute("SELECT COUNT(*) FROM trades").fetchone()[0], 5)
            finally:
                con.close()

    def test_9_two_imports_within_the_same_second(self):
        with mock.patch.object(ti, "datetime", _Clock):
            _Clock.at = datetime(2030, 1, 1, 12, 0, 0)
            first = ti.backup_before(self.db)
            _pv, saved = self.import_file("tradovate_fills_first_two_days.csv")   # its own copy, the same second
        self.assertIsNotNone(first)
        self.assertIsNotNone(saved.backup)
        self.assertEqual(len(saved.trade_ids), 4)
        con = sqlite3.connect(saved.backup)
        try:
            self.assertEqual(con.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(con.execute("SELECT COUNT(*) FROM trades").fetchone()[0], 5)
        finally:
            con.close()

    def test_9_no_copy_when_asked_not_to_or_when_nothing_is_imported(self):
        _pv, saved = self.import_file("tradovate_fills_first_two_days.csv", backup=False)
        self.assertEqual(len(saved.trade_ids), 4)
        self.assertIsNone(saved.backup)
        self.assertFalse(self.folder.exists() and list(self.folder.glob("before-import-*.db")))
        again = make_preview(self.db, "tradovate_fills_first_two_days.csv")   # all duplicates now
        result = ti.save(self.db, again.candidates, self.j.account_ids)
        self.assertIsNone(result.backup)
        self.assertFalse(self.folder.exists() and list(self.folder.glob("before-import-*.db")))

    def test_9_a_failed_copy_does_not_stop_the_import(self):
        with mock.patch.object(self.db, "backup_to", side_effect=sqlite3.OperationalError("disk full")):
            _pv, saved = self.import_file()
        self.assertIsNone(saved.backup)
        self.assertEqual((len(saved.trade_ids), saved.failed), (9, []))
        self.assertEqual(self.j.count(), 5 + 9)


# ---- (10) everything that reads the journal afterwards -----------------------------------------------------

class Downstream(DbCase):
    def setUp(self):
        super().setUp()
        self.pv, self.saved = self.import_file()
        self.trades = self.by_key(self.saved.trade_ids)
        self.tag_id = ti.import_tag_id(self.db)

    def test_10_stats_run_and_totals_add_up(self):
        ts, tags = self.db.trades(), self.db.tags_by_id()
        self.assertEqual(len(ts), 14)
        for label, fn in stats.STATS:
            with self.subTest(stat=label):
                self.assertIsInstance(fn(ts, tags), stats.StatResult)
        total = SEEDED_PNL + IMPORTED_PNL
        self.assertAlmostEqual(stats.summarize(ts)["net"], total, places=6)
        self.assertAlmostEqual(stats.report_numbers(ts)["net"], total, places=6)
        self.assertEqual(stats.stat_net(ts, tags).value, config.money(total))
        self.assertEqual(stats.stat_trades(ts, tags).value, "14")
        # 5 seeded (2 wins, 2 losses, 1 breakeven) + 9 imported (6 wins, 2 losses, 1 breakeven)
        self.assertEqual(stats.stat_trades(ts, tags).sub, "8 wins · 4 losses · 2 breakeven")
        self.assertAlmostEqual(stats.summarize(ts)["win_rate"], 8 / 12)
        for fn in (stats.account_breakdown, stats.symbol_breakdown, stats.strategy_breakdown,
                   stats.session_breakdown,
                   stats.risk_size_breakdown, stats.hour_breakdown, stats.rating_groups, stats.sharpe,
                   stats.partials_summary, stats.report_numbers):
            with self.subTest(function=fn.__name__):
                fn(ts)
        for fn in (stats.tag_breakdown, stats.mistake_costs, stats.rules_split, stats.stat_sharpe,
                   stats.stat_sharpe_rules, stats.stat_partials):
            with self.subTest(function=fn.__name__):
                fn(ts, tags)
        for kind in ("week", "month", "all"):
            stats.focus_sentence(ts, tags, kind)
            stats.periods_spanned(ts, kind, date(2026, 12, 10))
        # Average R only counts trades that have a risk: the imported ones have none and must not drag it.
        with_risk = [t for t in ts if t.risk_amount]
        self.assertEqual(sorted(t.id for t in with_risk), sorted(i for i in self.j.old_ids if i != self.j.old_ids[2]))
        self.assertAlmostEqual(stats.summarize(ts)["avg_r"], (240 / 120 - 100 / 100 - 55.5 / 100 + 310.4 / 150) / 4)

    def test_10_breakdowns_by_hand(self):
        ts, tags = self.db.trades(), self.db.tags_by_id()
        by_symbol = {key: s for _label, key, s in stats.symbol_breakdown(ts)}
        # gold: seeded -100 + 0, imported -126 + 260 - 15;  MNQ: seeded 240 - 55.5, imported 122 + 8 + 69.5 + 0 + 40 + 60
        self.assertAlmostEqual(by_symbol[GOLD_NAME]["net"], 19.0, places=6)
        self.assertAlmostEqual(by_symbol[MNQ_NAME]["net"], 484.0, places=6)
        self.assertAlmostEqual(by_symbol["BTC"]["net"], 310.4, places=6)
        self.assertEqual(set(by_symbol), {GOLD_NAME, MNQ_NAME, "BTC"}, "the import made a new symbol group")
        self.assertEqual((by_symbol[GOLD_NAME]["trades"], by_symbol[MNQ_NAME]["trades"]), (2 + 3, 2 + 6))
        by_account = {key: s for _label, key, s in stats.account_breakdown(ts)}
        self.assertAlmostEqual(by_account[self.j.acc25]["net"], 240 + 0 + 310.4 + 410.5, places=6)
        self.assertAlmostEqual(by_account[self.j.acc50]["net"], -100.0, places=6)
        self.assertAlmostEqual(by_account[self.j.acc_apex]["net"], -55.5 + 8.0, places=6)
        by_tag = {tid: s for _tag, tid, s in stats.tag_breakdown(ts, tags)}
        self.assertEqual(by_tag[self.tag_id]["trades"], 9)
        self.assertAlmostEqual(by_tag[self.tag_id]["net"], IMPORTED_PNL, places=6)
        by_strategy = {key: s for _label, key, s in stats.strategy_breakdown(ts)}
        self.assertEqual(by_strategy[stats.NO_STRATEGY]["trades"], 9)
        december = stats.in_period(ts, "month", date(2026, 12, 1))
        self.assertEqual(sorted(t.id for t in december), sorted(self.saved.trade_ids))

    def test_10_filter_trades(self):
        ts = self.db.trades()
        imported = stats.filter_trades(ts, tag_ids=[self.tag_id])
        self.assertEqual(sorted(t.id for t in imported), sorted(self.saved.trade_ids))
        self.assertAlmostEqual(sum(t.pnl for t in imported), IMPORTED_PNL, places=6)
        self.assertEqual(len(stats.filter_trades(ts, tag_ids=[self.tag_id], match_all=False)), 9)
        self.assertEqual(len(stats.filter_trades(ts, year=2026)), 14)
        self.assertEqual(len(stats.filter_trades(ts, year=2025)), 0)
        self.assertEqual(len(stats.filter_trades(ts, symbols=[GOLD_NAME])), 5)
        self.assertEqual(len(stats.filter_trades(ts, symbols=[MNQ_NAME], tag_ids=[self.tag_id])), 6)
        self.assertEqual(len(stats.filter_trades(ts, accounts=[self.j.acc_apex])), 2)
        self.assertEqual(len(stats.filter_trades(ts, strategies=[stats.NO_STRATEGY])), 9)
        self.assertEqual(len(stats.filter_trades(ts, needs_review=True)), 1)
        self.assertEqual(stats.filter_trades(ts, min_rr=1.0, tag_ids=[self.tag_id]), [])
        # entries between 01:00 and 02:00 Sydney: T1 01:35, T9 01:36, T3 01:31, T7 01:30, T8 01:40
        early = stats.filter_trades(ts, time_range=(60, 120))
        self.assertEqual({key_of({MNQ_NAME: "MNQ", GOLD_NAME: "MGC"}[t.symbol], t.trade_date, t.trade_time)
                          for t in early}, {"T1", "T9", "T3", "T7", "T8"})
        for name in [*config.SESSIONS, config.OUTSIDE_SESSIONS]:
            stats.filter_trades(ts, sessions=[name])
        for t in imported:
            self.assertTrue(t.sessions, f"imported trade at {t.trade_time} has no session")

    def test_10_view_on_chart_opens_the_exact_contract(self):
        for key, t in self.trades.items():
            with self.subTest(trade=key):
                want = TV_CONTRACT[EXPECTED[key]["symbol"]]
                tv, note = contracts.chart_symbol(t.symbol, t.contract)
                self.assertEqual((tv, note), (want, ""))
                self.assertEqual(chart_link.chart_problem(t.symbol), "")
                url = chart_link.chart_url(t.symbol, (), tv)
                self.assertIsNotNone(url)
                self.assertIn("symbol=" + want.replace(":", "%3A") + "&", url)
                self.assertNotIn("1%21", url, "the link opens the continuous chart")
        changes = self.db.conn.total_changes
        for key, t in self.trades.items():
            self.assertEqual(self.db.ensure_contract(self.db.trade(t.id)), STORED_CONTRACT[EXPECTED[key]["symbol"]])
        self.assertEqual(self.db.conn.total_changes, changes, "the contract had to be worked out again")

    def test_10_export_csv(self):
        target = self.j.folder / "export.csv"
        self.db.export_csv(str(target))
        with target.open(newline="", encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), 14)
        imported = [r for r in rows if r["Source"] == "Imported"]
        self.assertEqual(len(imported), 9)
        self.assertAlmostEqual(sum(float(r["pnl"]) for r in imported), IMPORTED_PNL, places=2)
        self.assertAlmostEqual(sum(float(r["pnl"]) for r in rows), SEEDED_PNL + IMPORTED_PNL, places=2)
        for r in imported:
            self.assertEqual((r["strategy"], r["risk"], r["stop loss"], r["take profit"], r["rr"], r["r multiple"],
                              r["notes"], r["screenshot"], r["all screenshots"], r["needs review"]), ("",) * 10)
            self.assertIn(r["symbol"], (MNQ_NAME, GOLD_NAME))
            self.assertTrue(r["entry time"] and r["exit time"] and r["contracts"])
        t6 = next(r for r in imported if r["date"] == "2026-12-02" and r["symbol"] == GOLD_NAME
                  and float(r["contracts"]) == 1)
        self.assertEqual(t6["duration"], "30m")   # 23:50 to 00:20 the next day

    def test_10_the_screenshot_import_still_works_with_imported_trades_present(self):
        # What the screenshot import would read from TradingView for the first account: the same executions, TradingView's
        # contract names and its own keys (they never start with "csv:").
        shown = []
        for i, (_tag, account, contract, side, qty, price, at) in enumerate(FILLS):
            if account != A1:
                continue
            symbol = STORED_CONTRACT[contract]
            when = at + SYDNEY_AHEAD
            stable = "|".join((symbol[:3], side, config.fmt_num(qty), config.fmt_num(price),
                               "order:" + order_number(i)))
            shown.append(fill_review.Fill(symbol, symbol[:3], side, float(qty), float(price), when, order_number(i),
                                        when.strftime("%Y-%m-%d %H:%M:%S"), stable + "#1"))
        trips = fill_review.round_trips(shown)
        self.assertEqual(len(trips), 9)   # T1-T8 on this account, plus the gold position still open
        before = snapshot(self.db.conn)
        proposals = fill_review.propose(trips, self.db.trades(), self.db.stored_fill_keys())
        self.assertSameDatabase(before, self.db.conn, "fill_review.propose")
        self.assertEqual(len(proposals), 9)
        imported = set(self.saved.trade_ids)
        roots = {MNQ_NAME: "MNQ", GOLD_NAME: "MGC"}
        for p in proposals:
            where = f"{p.trip.root} {p.trip.entry_at}"
            self.assertFalse(p.status == fill_review.CLEAR and p.trade_id in imported,
                             f"{where}: applied to imported trade #{p.trade_id} without asking")
            self.assertNotEqual(p.status, fill_review.IN_JOURNAL, f"{where}: csv fills were taken for fills from a screenshot")
            if not p.trip.complete:
                continue
            # the imported trade for these very fills is offered, so it can be picked instead of making a second one
            key = key_of(p.trip.root, p.trip.entry_at.date().isoformat(), p.trip.entry_at.strftime("%H:%M"))
            self.assertIn(self.trades[key].id, p.candidates, where)
            self.assertEqual(p.status, fill_review.CONFIRM, where)
            self.assertTrue(p.reasons, where)
            for tid in p.candidates:
                self.assertEqual(roots.get(self.db.trade(tid).symbol), p.trip.root, where)

    def test_10_the_screenshot_import_can_still_be_applied_to_an_imported_trade(self):
        t2 = self.trades["T2"]
        when_in, when_out = FILLS[4][6] + SYDNEY_AHEAD, FILLS[5][6] + SYDNEY_AHEAD
        shown = [fill_review.Fill("MGCG2027", "MGC", "sell", 3.0, 3650.0, when_in, order_number(4), "",
                                "MGC|sell|3|3650|order:" + order_number(4) + "#1"),
                 fill_review.Fill("MGCG2027", "MGC", "buy", 3.0, 3654.2, when_out, order_number(5), "",
                                "MGC|buy|3|3654.2|order:" + order_number(5) + "#1")]
        trip = fill_review.round_trips(shown)[0]
        others = trade_rows(self.db.conn, [i for i in self.saved.trade_ids if i != t2.id] + self.j.old_ids)
        fill_review.apply(self.db, t2.id, trip, {"trade_time", "exit_time", "entry_price", "exit_price", "contracts"})
        after = self.db.trade(t2.id)
        self.assertEqual((after.trade_date, after.trade_time, after.exit_time, after.entry_price, after.exit_price,
                          after.contracts, after.contract, after.tag_ids, after.outcome, after.amount),
                         ("2026-12-01", "10:05", "10:20", 3650.0, 3654.2, 3.0, "MGCG2027", {self.tag_id}, "loss",
                          126.0))
        self.assertEqual(trade_rows(self.db.conn, [i for i in self.saved.trade_ids if i != t2.id] + self.j.old_ids),
                         others)
        self.assertEqual(ti.unfinished_count(self.db), 9)
        # ...and the file is still recognised afterwards
        again = make_preview(self.db, "tradovate_fills.csv")
        self.assertEqual(again.new, [])
        self.assertEqual({c.duplicate_of for c in again.duplicates}, set(self.saved.trade_ids))

    def test_10_reopening_the_journal_leaves_imported_trades_as_they_are(self):
        # Every start runs the migrations, the tag / symbol seeding and the contract back-fill again.
        before = snapshot(self.db.conn)
        again = dbm.Database(self.j.path)
        self.addCleanup(again.close)
        # (sqlite_sequence is SQLite's own id counter; the seeding on every start moves it, import or no import)
        changed = [t for t in changed_tables(before, snapshot(again.conn)) if t != "sqlite_sequence"]
        self.assertEqual(changed, [], "opening the journal again changed these tables")
        self.assertEqual(ti.unfinished_count(again), 9)
        self.assertEqual(ti.import_tag_id(again), self.tag_id)
        pv = make_preview(again, "tradovate_fills.csv")
        self.assertEqual(pv.new, [])

    def test_10_a_trade_made_by_a_screenshot_is_recognised_in_every_tradovate_report(self):
        # the screenshot import first (TradingView shows Tradovate's order numbers), the CSV afterwards.
        j = self.journal()
        when_in, when_out = FILLS[4][6] + SYDNEY_AHEAD, FILLS[5][6] + SYDNEY_AHEAD
        shown = [fill_review.Fill("MGCG2027", "MGC", "sell", 3.0, 3650.0, when_in, order_number(4), "",
                                "MGC|sell|3|3650|order:" + order_number(4) + "#1"),
                 fill_review.Fill("MGCG2027", "MGC", "buy", 3.0, 3654.2, when_out, order_number(5), "",
                                "MGC|buy|3|3654.2|order:" + order_number(5) + "#1")]
        trip = fill_review.round_trips(shown)[0]
        shot_id, _notes = fill_review.create(j.db, trip)
        row = trade_rows(j.db.conn, [shot_id])
        for name in SAMPLES:
            with self.subTest(file=name):
                pv = make_preview(j.db, name)
                flagged = {candidate_key(c): c for c in pv.duplicates}
                self.assertEqual(set(flagged), {"T2"}, {k: c.reason for k, c in flagged.items()})
                c = flagged["T2"]
                self.assertEqual((c.include, c.duplicate_of, c.certain), (False, shot_id, True), c.reason)
                self.assertEqual({candidate_key(c) for c in pv.new}, SAMPLES[name][2] - {"T2"})
        _pv, saved = self.import_file("tradovate_fills.csv", j)
        self.assertEqual(set(self.by_key(saved.trade_ids, j)), ALL_KEYS - {"T2"})
        self.assertEqual(trade_rows(j.db.conn, [shot_id]), row, "the screenshot trade was changed by the import")


# ---- (11) one candidate that fails -------------------------------------------------------------------------

class Failures(DbCase):
    def test_11_an_account_that_no_longer_exists(self):
        # T9's account was mapped to an account id that isn't there (foreign key): that one fails, the rest go in.
        pv = make_preview(self.db, "tradovate_fills.csv")
        accounts = dict(self.j.account_ids)
        accounts[A2] = 987654
        before_old = trade_rows(self.db.conn, self.j.old_ids)
        saved = ti.save(self.db, pv.candidates, accounts)
        self.assertEqual(set(self.by_key(saved.trade_ids)), ALL_KEYS - {"T9"})
        self.assertEqual(len(saved.failed), 1)
        failed, reason = saved.failed[0]
        self.assertEqual(candidate_key(failed), "T9")
        self.assertTrue(reason)
        self.assertEqual(self.j.count(), 5 + 8)
        self.assertEqual(self.db.conn.execute("SELECT COUNT(*) FROM trades WHERE account_id = 987654").fetchone()[0], 0)
        self.assertFalse(self.db.conn.in_transaction)
        self.assertEqual(trade_rows(self.db.conn, self.j.old_ids), before_old)
        # nothing of the failed one is left behind, so it can simply be imported again
        orphans = self.db.conn.execute(
            "SELECT COUNT(*) FROM trade_fills WHERE trade_id NOT IN (SELECT id FROM trades)").fetchone()[0]
        self.assertEqual(orphans, 0)
        again = make_preview(self.db, "tradovate_fills.csv")
        self.assertEqual([candidate_key(c) for c in again.new], ["T9"])
        result = ti.save(self.db, again.candidates, self.j.account_ids)
        self.assertEqual(set(self.by_key(result.trade_ids)), {"T9"})
        self.assertEqual(self.j.count(), 5 + 9)

    def test_11_one_save_that_raises_does_not_stop_the_others(self):
        pv = make_preview(self.db, "tradovate_fills.csv")
        real = self.db.save_trade

        def flaky(t):
            if (t.trade_date, t.trade_time) == ("2026-12-02", "02:00"):   # T4
                raise sqlite3.OperationalError("database is locked")
            return real(t)

        with mock.patch.object(self.db, "save_trade", side_effect=flaky):
            saved = ti.save(self.db, pv.candidates, self.j.account_ids)
        self.assertEqual(set(self.by_key(saved.trade_ids)), ALL_KEYS - {"T4"})
        self.assertEqual([(candidate_key(c), why) for c, why in saved.failed], [("T4", "database is locked")])
        self.assertEqual(self.j.count(), 5 + 8)
        for tid in saved.trade_ids:
            self.assertTrue(self.db.trade_fills(tid))
            self.assertEqual(self.db.trade(tid).tag_ids, {ti.import_tag_id(self.db)})

    def test_11_the_first_and_the_last_failing(self):
        pv = make_preview(self.db, "tradovate_fills.csv")
        real = self.db.save_trade

        def flaky(t):
            if (t.trade_date, t.trade_time) in (("2026-12-01", "01:35"), ("2026-12-04", "01:40")):   # T1 and T8
                raise ValueError("")
            return real(t)

        with mock.patch.object(self.db, "save_trade", side_effect=flaky):
            saved = ti.save(self.db, pv.candidates, self.j.account_ids)
        self.assertEqual(set(self.by_key(saved.trade_ids)), ALL_KEYS - {"T1", "T8"})
        self.assertEqual({candidate_key(c) for c, _why in saved.failed}, {"T1", "T8"})
        self.assertTrue(all(why for _c, why in saved.failed), "a failure with no reason to show")

    # Regression test (was a bug, fixed): reported as failed, yet the trade is in the journal (without its fills)
    def test_11_a_trade_whose_fills_could_not_be_linked_is_not_left_half_saved(self):
        # save_trade worked, add_trade_fills raised: the candidate is reported as failed, so the journal must not
        # hold that trade (otherwise "failed" is shown for a trade that is in fact there, without its fills).
        pv = make_preview(self.db, "tradovate_fills.csv")
        real = self.db.add_trade_fills
        calls = []

        def flaky(trade_id, fills):
            calls.append(trade_id)
            if len(calls) == 3:
                raise sqlite3.OperationalError("database is locked")
            return real(trade_id, fills)

        with mock.patch.object(self.db, "add_trade_fills", side_effect=flaky):
            saved = ti.save(self.db, pv.candidates, self.j.account_ids)
        self.assertEqual(len(saved.trade_ids), 8, "the other trades were stopped by one failure")
        self.assertEqual(len(saved.failed), 1)
        self.assertEqual(self.j.count(), 5 + 8, "a trade reported as failed is in the journal all the same")


# ---- (12) after the review: helpers for hand-written files ------------------------------------------------------

# One fill per row, times already in Sydney time, with the account and Tradovate-style order numbers.
HAND_FILLS_MAPPING = {
    "kind": "fills",
    "cols": {"account": "Account", "symbol": "Symbol", "side": "Side", "qty": "Qty", "price": "Price",
             "date": "Time", "order_id": "Order"},
    "day_first": False, "zone": "Australia/Sydney",
}
HAND_FILLS_HEAD = "Account,Symbol,Side,Qty,Price,Time,Order\n"
# One finished trade per row.
HAND_TRADES_MAPPING = {
    "kind": "trades",
    "cols": {"account": "Account", "symbol": "Symbol", "side": "Side", "qty": "Qty", "entry_price": "Entry",
             "exit_price": "Exit", "date": "Opened", "exit_date": "Closed"},
    "day_first": False, "zone": "Australia/Sydney",
}
HAND_TRADES_HEAD = "Account,Symbol,Side,Qty,Entry,Exit,Opened,Closed\n"

REVERSAL = [i for i, f in enumerate(FILLS) if f[0] == "T7+T8"][0]       # the sell of 4 that closes T7 and opens T8
T8_CLOSE = [i for i, f in enumerate(FILLS) if f[0] == "T8"][0]          # the buy of 2 that closes T8
T7_OPEN = [i for i, f in enumerate(FILLS) if f[0] == "T7"][0]


def hand_fills(db, rows: str, account_ids=None):
    table = ti.read_table(HAND_FILLS_HEAD + rows, name="fills.csv")
    return ti.preview(table, "generic", db, zone=SYDNEY, mapping=copy.deepcopy(HAND_FILLS_MAPPING),
                      pc_offset=PC_OFFSET, account_ids=account_ids)


def hand_trades(db, rows: str, account_ids=None):
    table = ti.read_table(HAND_TRADES_HEAD + rows, name="trades.csv")
    return ti.preview(table, "generic", db, zone=SYDNEY, mapping=copy.deepcopy(HAND_TRADES_MAPPING),
                      pc_offset=PC_OFFSET, account_ids=account_ids)


def flags(pv) -> list[tuple]:
    """(direction, entry minute, status, ticked) of every trade in a preview, oldest first."""
    return [(c.direction, c.trade_time, c.status, c.include) for c in pv.candidates]


def sample_without(name: str, fill_index: int) -> str:
    """A sample file's text without the row of FILLS[fill_index] (found by its order number)."""
    text = (SAMPLE_DIR / name).read_bytes().decode("utf-8-sig")
    lines = text.splitlines(keepends=True)
    kept = [ln for ln in lines if order_number(fill_index) not in ln]
    assert len(kept) == len(lines) - 1, (name, fill_index, len(lines) - len(kept))
    return "".join(kept)


# ---- (12) the two halves of a reversal ---------------------------------------------------------------------------

class ReversalHalves(DbCase):
    """One sell of 4 closes the long of 2 (T7, 4 Dec 01:30) and opens a short of 2 (T8, 4 Dec 01:40). Both halves
    carry the same order number, so that number alone must never make one half a duplicate of the other."""

    def test_12_delete_one_half_then_import_the_file_again(self):
        for name, (_fmt, _extra, keys) in SAMPLES.items():
            for gone, kept in (("T8", "T7"), ("T7", "T8")):
                with self.subTest(file=name, deleted=gone):
                    j = self.journal()
                    _pv, saved = self.import_file(name, j)
                    trades = self.by_key(saved.trade_ids, j)
                    j.db.delete_trade(trades[gone].id)
                    again = make_preview(j.db, name)
                    by = {candidate_key(c): c for c in again.candidates if c.status != ti.OPEN}
                    self.assertEqual((by[gone].status, by[gone].include, by[gone].duplicate_of),
                                     (ti.NEW, True, None),
                                     f"the deleted half isn't offered again: {by[gone].reason}")
                    self.assertEqual((by[kept].status, by[kept].certain, by[kept].include, by[kept].duplicate_of),
                                     (ti.DUPLICATE, True, False, trades[kept].id), by[kept].reason)
                    self.assertEqual([candidate_key(c) for c in again.new], [gone])
                    result = ti.save(j.db, again.candidates, j.account_ids)
                    back = self.by_key(result.trade_ids, j)
                    self.assertEqual(set(back), {gone})
                    self.assertEqual(j.count(), 5 + len(keys))
                    e = EXPECTED[gone]
                    self.assertEqual((back[gone].contracts, back[gone].entry_price, back[gone].exit_price),
                                     (e["contracts"], e["entry"], e["exit"]))
                    self.assertEqual(make_preview(j.db, name).new, [])

    def test_12_a_later_download_that_now_holds_the_closing_fill(self):
        # First download: taken while the reversed short was still open (no closing buy yet): T7 goes in, T8 is
        # "still open". Second download: the whole file. Only T8 is new.
        for name, fmt in (("tradovate_fills.csv", "tradovate_fills"), ("tradovate_orders.csv", "tradovate_orders")):
            with self.subTest(file=name):
                j = self.journal()
                early = ti.preview(ti.read_table(sample_without(name, T8_CLOSE), name=name), fmt, j.db,
                                   pc_offset=PC_OFFSET)
                still_open = [(c.symbol, c.direction, c.trade_date, c.trade_time) for c in early.still_open]
                self.assertIn(("MNQZ6", "short", "2026-12-04", "01:40"), still_open)
                saved = ti.save(j.db, early.candidates, j.account_ids)
                trades = self.by_key(saved.trade_ids, j)
                self.assertEqual(set(trades), ALL_KEYS - {"T8"})
                full = make_preview(j.db, name)
                by = {candidate_key(c): c for c in full.candidates if c.status != ti.OPEN}
                self.assertEqual((by["T8"].status, by["T8"].include, by["T8"].duplicate_of), (ti.NEW, True, None),
                                 f"the second half of the reversal: {by['T8'].reason}")
                for key in ALL_KEYS - {"T8"}:
                    self.assertEqual((by[key].status, by[key].certain, by[key].include, by[key].duplicate_of),
                                     (ti.DUPLICATE, True, False, trades[key].id), f"{key}: {by[key].reason}")
                self.assertIn("1 new", full.summary())
                result = ti.save(j.db, full.candidates, j.account_ids)
                self.assertEqual(set(self.by_key(result.trade_ids, j)), {"T8"})
                self.assertEqual(j.count(), 5 + 9)

    FIRST = ("A,MNQZ6,Buy,2,25900,2026-12-08 10:00:00,9001\n"
             "A,MNQZ6,Sell,4,25910,2026-12-08 10:10:00,9002\n")
    SECOND = FIRST + "A,MNQZ6,Buy,2,25890,2026-12-08 10:25:00,9003\n"

    def test_12_a_hand_written_file_with_order_numbers(self):
        # The review's own case: Buy 2 (order 9001), Sell 4 (9002); later the file also has Buy 2 (9003).
        accounts = {"A": self.j.acc25}
        first = hand_fills(self.db, self.FIRST, accounts)
        self.assertEqual(flags(first), [("long", "10:00", ti.NEW, True), ("short", "10:10", ti.OPEN, False)])
        saved = ti.save(self.db, first.candidates, accounts)
        self.assertEqual(len(saved.trade_ids), 1)
        long_id = saved.trade_ids[0]
        second = hand_fills(self.db, self.SECOND, accounts)
        self.assertEqual(flags(second), [("long", "10:00", ti.DUPLICATE, False), ("short", "10:10", ti.NEW, True)],
                         [c.reason for c in second.candidates])
        self.assertEqual((second.candidates[0].duplicate_of, second.candidates[0].certain), (long_id, True))
        self.assertIsNone(second.candidates[1].duplicate_of)
        result = ti.save(self.db, second.candidates, accounts)
        self.assertEqual(len(result.trade_ids), 1)
        short = self.db.trade(result.trade_ids[0])
        # short 2 from 25910 to 25890: 20 points x 2 contracts x $2 = $80
        self.assertEqual((short.trade_time, short.exit_time, short.contracts, short.entry_price, short.exit_price,
                          short.outcome, short.amount), ("10:10", "10:25", 2, 25910.0, 25890.0, "win", 80.0))
        self.assertEqual(flags(hand_fills(self.db, self.SECOND, accounts)),
                         [("long", "10:00", ti.DUPLICATE, False), ("short", "10:10", ti.DUPLICATE, False)])

    def test_12_the_second_half_first_then_the_whole_file(self):
        # Only the short was ticked the first time: the long (the "/close" half of the same order) is still new.
        accounts = {"A": self.j.acc25}
        pv = hand_fills(self.db, self.SECOND, accounts)
        pv.candidates[0].include = False
        saved = ti.save(self.db, pv.candidates, accounts)
        self.assertEqual(len(saved.trade_ids), 1)
        again = hand_fills(self.db, self.SECOND, accounts)
        self.assertEqual(flags(again), [("long", "10:00", ti.NEW, True), ("short", "10:10", ti.DUPLICATE, False)],
                         [c.reason for c in again.candidates])
        self.assertEqual((again.candidates[1].duplicate_of, again.candidates[1].certain), (saved.trade_ids[0], True))

    # The two parts carry the same order number, side and market a second apart and neither key has /open or
    # /close: the part that opens the short must not be taken for the part already stored on the long.
    def test_12_one_order_filled_in_two_parts_the_first_closes_the_second_opens(self):
        # No split fill here: order 9002 (sell 4) was filled as 2 + 2 a second apart. The first part flattens the
        # long, the second opens the short. The short is not a duplicate of the long.
        accounts = {"A": self.j.acc25}
        first = ("A,MNQZ6,Buy,2,25900,2026-12-08 10:00:00,9001\n"
                 "A,MNQZ6,Sell,2,25910,2026-12-08 10:10:00,9002\n"
                 "A,MNQZ6,Sell,2,25910.25,2026-12-08 10:10:01,9002\n")
        pv = hand_fills(self.db, first, accounts)
        self.assertEqual(flags(pv), [("long", "10:00", ti.NEW, True), ("short", "10:10", ti.OPEN, False)])
        long_id = ti.save(self.db, pv.candidates, accounts).trade_ids[0]
        later = hand_fills(self.db, first + "A,MNQZ6,Buy,2,25890,2026-12-08 10:25:00,9003\n", accounts)
        self.assertEqual(flags(later), [("long", "10:00", ti.DUPLICATE, False), ("short", "10:10", ti.NEW, True)],
                         [c.reason for c in later.candidates])
        self.assertEqual(later.candidates[0].duplicate_of, long_id)

    def shot_trips(self):
        """T7 and T8 as the screenshot import sees them on TradingView (Tradovate's order numbers, 'order:' keys)."""
        shown = []
        for i in (T7_OPEN, REVERSAL, T8_CLOSE):
            _tag, _acc, _contract, side, qty, price, at = FILLS[i]
            shown.append(fill_review.Fill("MNQZ2026", "MNQ", side, float(qty), float(price), at + SYDNEY_AHEAD,
                                        order_number(i), "",
                                        f"MNQ|{side}|{qty}|{config.fmt_num(price)}|order:{order_number(i)}#1"))
        trips = fill_review.round_trips(shown)
        self.assertEqual([(t.direction, t.complete) for t in trips], [("long", True), ("short", True)])
        return trips

    def test_12_one_half_made_by_a_screenshot(self):
        for made, other in ((0, "T8"), (1, "T7")):
            with self.subTest(shot_made="T7" if made == 0 else "T8"):
                j = self.journal()
                shot_id, _notes = fill_review.create(j.db, self.shot_trips()[made])
                for name in ("tradovate_fills.csv", "tradovate_orders.csv", "generic_fills_semicolon.csv"):
                    pv = make_preview(j.db, name)
                    by = {candidate_key(c): c for c in pv.candidates if c.status != ti.OPEN}
                    mine = "T7" if made == 0 else "T8"
                    self.assertEqual((by[mine].status, by[mine].certain, by[mine].include, by[mine].duplicate_of),
                                     (ti.DUPLICATE, True, False, shot_id), f"{name}: {by[mine].reason}")
                    self.assertEqual((by[other].status, by[other].include, by[other].duplicate_of),
                                     (ti.NEW, True, None), f"{name}: {by[other].reason}")
                    self.assertEqual(len(pv.new), 8, name)

    def test_12_both_halves_made_by_a_screenshot(self):
        j = self.journal()
        ids = [fill_review.create(j.db, trip)[0] for trip in self.shot_trips()]
        pv = make_preview(j.db, "tradovate_fills.csv")
        by = {candidate_key(c): c for c in pv.candidates if c.status != ti.OPEN}
        self.assertEqual([(by[k].status, by[k].certain, by[k].duplicate_of) for k in ("T7", "T8")],
                         [(ti.DUPLICATE, True, ids[0]), (ti.DUPLICATE, True, ids[1])],
                         [by[k].reason for k in ("T7", "T8")])
        self.assertEqual(len(pv.new), 7)


# ---- (13) order numbers: what journal_links hands over, and when a number counts ----------------------------------

class OrderLinks(DbCase):
    def test_13_links_lists_every_stored_fill_under_its_order_number(self):
        _pv, saved = self.import_file()
        trades = self.by_key(saved.trade_ids)
        fill_links, order_links = ti.journal_links(self.db)
        self.assertEqual(len(fill_links), self.j.count("trade_fills"))
        # the seeded screenshot trade: its two orders
        self.assertEqual(order_links["2231455001"],
                         [ti.Linked(self.j.shot_trade, "MGC|buy|2|4105.3|order:2231455001#1", "MGC", "buy",
                                    datetime(2026, 11, 12, 21, 5, 12), 2.0, 4105.3)])
        for i, (tag, _acc, contract, side, _qty, _price, at) in enumerate(FILLS):
            if tag == "OPEN":
                self.assertNotIn(order_number(i), order_links, "a fill of the open position was stored")
                continue
            stored = order_links[order_number(i)]
            self.assertTrue(all(isinstance(x, ti.Linked) for x in stored))
            self.assertEqual(sorted((x.trade_id, x.root, x.side, x.at) for x in stored),
                             sorted((trades[k].id, contract[:3], side, at + SYDNEY_AHEAD) for k in tag.split("+")),
                             f"order {order_number(i)} ({tag})")
            for x in stored:
                self.assertEqual(fill_links[x.key], x.trade_id)
        halves = {x.trade_id: x.key for x in order_links[order_number(REVERSAL)]}
        self.assertTrue(halves[trades["T7"].id].endswith("/close"), halves)
        self.assertTrue(halves[trades["T8"].id].endswith("/open"), halves)
        self.assertEqual(len(order_links), 2 + len(FILLS) - 1)

    def test_13_links_writes_nothing_and_leaves_out_fills_without_an_order_number(self):
        self.import_file("deepcharts.csv")       # DeepCharts has no order numbers
        before, changes = snapshot(self.db.conn), self.db.conn.total_changes
        fill_links, order_links = ti.journal_links(self.db)
        self.assertEqual(set(order_links), {"2231455001", "2231455017"})
        self.assertNotIn("", order_links)
        self.assertEqual(len(fill_links), self.j.count("trade_fills"))
        self.assertSameDatabase(before, self.db.conn, "journal_links")
        self.assertEqual(self.db.conn.total_changes, changes)

    ROWS = ("A,MNQZ6,Buy,1,25600,2026-12-08 10:00:00,5001\n"
            "A,MNQZ6,Sell,1,25610,2026-12-08 10:20:00,5002\n")
    BUY_AT, SELL_AT = datetime(2026, 12, 8, 10, 0, 0), datetime(2026, 12, 8, 10, 20, 0)

    def marked(self, buy, sell):
        """The one trade of ROWS, checked against nothing but these stored fills for its two order numbers."""
        pv = hand_fills(None, self.ROWS)
        self.assertEqual(flags(pv), [("long", "10:00", ti.NEW, True)])
        ti.mark_duplicates(pv.candidates, [], {}, {"5001": buy, "5002": sell})
        return pv.candidates[0]

    def linked(self, side, at, root="MNQ", key="", trade_id=41):
        return [ti.Linked(trade_id, key or f"MNQ|{side}|1|x|order:1#1", root, side, at)]

    def test_13_a_bare_trade_id_is_trusted(self):
        c = self.marked(41, 41)
        self.assertEqual((c.status, c.certain, c.include, c.duplicate_of), (ti.DUPLICATE, True, False, 41))

    def test_13_the_same_order_in_the_same_market_side_and_minutes_counts(self):
        c = self.marked(self.linked("buy", self.BUY_AT), self.linked("sell", self.SELL_AT))
        self.assertEqual((c.status, c.certain, c.include, c.duplicate_of), (ti.DUPLICATE, True, False, 41))
        # stored under TradingView's clock a few minutes off, and under the long contract name: still the order
        c = self.marked(self.linked("buy", self.BUY_AT + timedelta(minutes=10)),
                        self.linked("sell", self.SELL_AT - timedelta(minutes=10)))
        self.assertEqual((c.status, c.certain, c.duplicate_of), (ti.DUPLICATE, True, 41), "exactly 10 minutes apart")

    def test_13_more_than_ten_minutes_apart_is_another_order(self):
        c = self.marked(self.linked("buy", self.BUY_AT + timedelta(minutes=10, seconds=1)),
                        self.linked("sell", self.SELL_AT - timedelta(minutes=10, seconds=1)))
        self.assertEqual((c.status, c.include, c.duplicate_of), (ti.NEW, True, None), c.reason)

    def test_13_one_fill_of_two_recognised_is_a_look_alike_not_a_certain_duplicate(self):
        c = self.marked(self.linked("buy", self.BUY_AT), self.linked("sell", self.SELL_AT + timedelta(hours=1)))
        self.assertEqual((c.status, c.certain, c.include, c.duplicate_of), (ti.DUPLICATE, False, False, 41))
        self.assertIn("some of these fills are already on the trade", c.reason)

    def test_13_the_other_side_is_another_order(self):
        c = self.marked(self.linked("sell", self.BUY_AT), self.linked("buy", self.SELL_AT))
        self.assertEqual((c.status, c.include, c.duplicate_of), (ti.NEW, True, None), c.reason)

    def test_13_another_market_is_another_order(self):
        c = self.marked(self.linked("buy", self.BUY_AT, root="MGC"), self.linked("sell", self.SELL_AT, root="MGC"))
        self.assertEqual((c.status, c.include, c.duplicate_of), (ti.NEW, True, None), c.reason)

    def test_13_a_stored_half_of_a_reversal_is_not_a_whole_fill(self):
        for suffix in ("/open", "/close"):
            with self.subTest(stored=suffix):
                c = self.marked(self.linked("buy", self.BUY_AT, key="MNQ|buy|2|25600|order:5001#1" + suffix),
                                self.linked("sell", self.SELL_AT, key="MNQ|sell|2|25610|order:5002#1" + suffix))
                self.assertEqual((c.status, c.include, c.duplicate_of), (ti.NEW, True, None), c.reason)

    def test_13_several_fills_under_one_number_the_matching_one_is_found(self):
        buy = self.linked("sell", self.BUY_AT, trade_id=7) + self.linked("buy", self.BUY_AT, root="MGC", trade_id=8) \
            + self.linked("buy", self.BUY_AT, trade_id=41)
        c = self.marked(buy, self.linked("sell", self.SELL_AT))
        self.assertEqual((c.status, c.certain, c.duplicate_of), (ti.DUPLICATE, True, 41), c.reason)

    def numbered(self, rows: str):
        table = ti.read_table("Symbol,Side,Qty,Price,Time,ID\n" + rows, name="export.csv")
        mapping = ti.guess_mapping(table)
        self.assertEqual((mapping["kind"], mapping["cols"].get("order_id")), ("fills", "ID"))
        return ti.preview(table, "generic", self.db, zone=SYDNEY, mapping=mapping, pc_offset=PC_OFFSET)

    def test_13_numbers_starting_at_1_again_in_the_same_market(self):
        # The same market and side, the numbering starts at 1 in every file: an hour later, a day later, a week
        # later. None of these is the trade already in the journal.
        monday = "MNQZ6,Buy,1,25600,2026-12-01 01:35:10,1\nMNQZ6,Sell,1,25610,2026-12-01 01:45:10,2\n"
        saved = ti.save(self.db, self.numbered(monday).candidates, self.j.account_ids)
        self.assertEqual(len(saved.trade_ids), 1)
        for what, day, hour in (("an hour later", "2026-12-01", "02"), ("the next day", "2026-12-02", "01"),
                                ("a week later", "2026-12-08", "01")):
            with self.subTest(what):
                pv = self.numbered(f"MNQZ6,Buy,1,25600,{day} {hour}:35:10,1\n"
                                   f"MNQZ6,Sell,1,25610,{day} {hour}:45:10,2\n")
                self.assertEqual([(c.status, c.include, c.duplicate_of) for c in pv.candidates],
                                 [(ti.NEW, True, None)], pv.candidates[0].reason)
        again = self.numbered(monday)
        self.assertEqual([(c.status, c.certain, c.duplicate_of) for c in again.candidates],
                         [(ti.DUPLICATE, True, saved.trade_ids[0])])

    def test_13_a_file_re_saved_in_a_spreadsheet_stores_no_rounded_order_numbers(self):
        # Excel turned every 12-digit number into 7E+11. Stored as an order number, that one text would make every
        # later trade "the same order". The trades still go in, and nothing but real numbers is stored.
        text = (SAMPLE_DIR / "tradovate_fills.csv").read_bytes().decode("utf-8-sig")
        mangled, n = re.subn(r"\b70000000\d{4}\b", "7E+11", text)
        self.assertGreaterEqual(n, 4 * len(FILLS))   # _id, _orderId, Fill ID and Order ID of every row
        self.assertNotRegex(mangled, r"\d{12}")
        table = ti.read_table(mangled, name="tradovate_fills.csv")
        pv = ti.preview(table, "tradovate_fills", self.db, pc_offset=PC_OFFSET)
        self.assertTrue(any("saved again in a spreadsheet" in n for n in pv.parsed.notes), pv.parsed.notes)
        self.assertEqual({candidate_key(c) for c in pv.new}, ALL_KEYS)
        first = [c for c in pv.candidates if candidate_key(c) in FIRST_TWO_DAYS_KEYS]
        saved = ti.save(self.db, first, self.j.account_ids)
        trades = self.by_key(saved.trade_ids)
        self.assertEqual(set(trades), FIRST_TWO_DAYS_KEYS)
        stored = [r[0] for r in self.db.conn.execute(
            "SELECT order_id FROM trade_fills WHERE fill_key LIKE 'csv:%'")]
        self.assertEqual(len(stored), 9)      # T1 2 fills, T9 2, T2 2, T3 3
        self.assertEqual(set(stored), {""}, "a rounded order number was stored")
        again = ti.preview(table, "tradovate_fills", self.db, pc_offset=PC_OFFSET)
        by = {candidate_key(c): c for c in again.candidates if c.status != ti.OPEN}
        for key in FIRST_TWO_DAYS_KEYS:
            self.assertEqual((by[key].status, by[key].certain, by[key].duplicate_of),
                             (ti.DUPLICATE, True, trades[key].id), f"{key}: {by[key].reason}")
        for key in ALL_KEYS - FIRST_TWO_DAYS_KEYS:
            self.assertEqual((by[key].status, by[key].include, by[key].duplicate_of), (ti.NEW, True, None),
                             f"{key}: {by[key].reason}")
        # ...and the untouched download afterwards finds the same four (by time, size and price)
        clean = make_preview(self.db, "tradovate_fills.csv")
        self.assertEqual({candidate_key(c) for c in clean.duplicates}, FIRST_TWO_DAYS_KEYS)
        self.assertEqual({candidate_key(c) for c in clean.new}, ALL_KEYS - FIRST_TWO_DAYS_KEYS)
        self.assertEqual({c.duplicate_of for c in clean.duplicates}, {t.id for t in trades.values()})


# ---- (14) re-saved Tradovate Performance / Position History ------------------------------------------------------

class ResavedPairs(DbCase):
    def test_14_rounded_fill_numbers_are_refused_and_nothing_is_written(self):
        for name, (fmt, _extra, _keys) in SAMPLES.items():
            if fmt not in ("tradovate_performance", "tradovate_positions"):
                continue
            with self.subTest(file=name):
                text = (SAMPLE_DIR / name).read_bytes().decode("utf-8-sig")
                mangled, n = re.subn(r"\b70000000\d{4}\b", "7E+11", text)
                self.assertGreater(n, 0)
                self.assertNotRegex(mangled, r"\d{12}")
                before, changes = snapshot(self.db.conn), self.db.conn.total_changes
                with self.assertRaises(ti.CsvError) as caught:
                    ti.preview(ti.read_table(mangled, name=name), fmt, self.db, pc_offset=PC_OFFSET)
                self.assertIn("saved again in a spreadsheet", str(caught.exception))
                self.assertSameDatabase(before, self.db.conn, "a refused file")
                self.assertEqual(self.db.conn.total_changes, changes)

    def test_14_seconds_lost_but_numbers_intact_is_still_recognised_by_its_fills(self):
        self.import_file("tradovate_fills.csv")
        for name, (fmt, _extra, keys) in SAMPLES.items():
            if fmt not in ("tradovate_performance", "tradovate_positions"):
                continue
            with self.subTest(file=name):
                text = (SAMPLE_DIR / name).read_bytes().decode("utf-8-sig")
                no_seconds, n = re.subn(r"(\d\d/\d\d/\d{4} \d\d:\d\d):\d\d", r"\1", text)
                self.assertGreater(n, 0)
                pv = ti.preview(ti.read_table(no_seconds, name=name), fmt, self.db, pc_offset=PC_OFFSET)
                self.assertTrue(any("saved again in a spreadsheet" in note for note in pv.parsed.notes))
                closed = [c for c in pv.candidates if c.status != ti.OPEN]
                self.assertEqual({candidate_key(c) for c in closed}, keys)
                for c in closed:
                    self.assertEqual((c.status, c.certain, c.include), (ti.DUPLICATE, True, False),
                                     f"{candidate_key(c)}: {c.reason or 'offered as new'}")
                    self.assertIn("has these exact fills", c.reason)

    def test_14_seconds_lost_saved_on_its_own_gives_the_same_trades(self):
        name, fmt = "tradovate_performance.csv", "tradovate_performance"
        text = (SAMPLE_DIR / name).read_bytes().decode("utf-8-sig")
        no_seconds = re.sub(r"(\d\d/\d\d/\d{4} \d\d:\d\d):\d\d", r"\1", text)
        pv = ti.preview(ti.read_table(no_seconds, name=name), fmt, self.db, pc_offset=PC_OFFSET)
        saved = ti.save(self.db, pv.candidates, self.j.account_ids)
        trades = self.by_key(saved.trade_ids)
        self.assertEqual(set(trades), A1_KEYS)
        for key, t in trades.items():
            e = EXPECTED[key]
            self.assertEqual((t.contracts, t.exit_time, t.outcome, round(t.pnl, 2)),
                             (e["contracts"], e["exit_time"],
                              "breakeven" if e["pnl"] == 0 else "win" if e["pnl"] > 0 else "loss", e["pnl"]), key)
        # the untouched Fills report afterwards: only T9 (the other account, not in a Performance report) is new
        fills = make_preview(self.db, "tradovate_fills.csv")
        self.assertEqual({candidate_key(c) for c in fills.new}, {"T9"})
        self.assertEqual({c.duplicate_of for c in fills.duplicates}, {t.id for t in trades.values()})
        self.assertTrue(all(c.certain for c in fills.duplicates))


# ---- (15) accounts --------------------------------------------------------------------------------------------

class Accounts(DbCase):
    """A trade copier puts the same trade on two accounts at the same second and price. Each account's file is
    saved to its own journal account, so the twin on the other account is a trade of its own."""
    MINE = "DEMO-25K-01,MNQZ6,Buy,1,25600,2026-12-08 10:00:05,3001\nDEMO-25K-01,MNQZ6,Sell,1,25610,2026-12-08 10:05:00,3002\n"
    COPY = "DEMO-50K-02,MNQZ6,Buy,1,25600,2026-12-08 10:00:05,8801\nDEMO-50K-02,MNQZ6,Sell,1,25610,2026-12-08 10:05:00,8802\n"

    def test_15_the_same_trade_copied_to_a_second_account_is_new(self):
        accounts = self.j.account_ids                       # A1 -> 25K, A2 -> Apex 50K PA
        first = hand_fills(self.db, self.MINE, accounts)
        mine = ti.save(self.db, first.candidates, accounts).trade_ids[0]
        self.assertEqual(self.db.trade(mine).account_id, self.j.acc25)
        copy_pv = hand_fills(self.db, self.COPY, accounts)
        self.assertEqual(copy_pv.accounts, [A2])
        c = copy_pv.candidates[0]
        self.assertEqual((c.status, c.include, c.duplicate_of, c.reason), (ti.NEW, True, None, ""))
        self.assertIn("1 new", copy_pv.summary())
        twin = ti.save(self.db, copy_pv.candidates, accounts).trade_ids[0]
        self.assertEqual(self.db.trade(twin).account_id, self.j.acc_apex)
        self.assertEqual(self.j.count(), 5 + 2)
        # each file again: each is recognised by its own fills, on its own trade
        for rows, trade_id in ((self.MINE, mine), (self.COPY, twin)):
            again = hand_fills(self.db, rows, accounts).candidates[0]
            self.assertEqual((again.status, again.certain, again.duplicate_of), (ti.DUPLICATE, True, trade_id))
            self.assertIn("has these exact fills", again.reason)

    def test_15_saved_to_the_same_journal_account_it_is_a_duplicate(self):
        accounts = {A1: self.j.acc25, A2: self.j.acc25}     # both files' accounts go to the one journal account
        mine = ti.save(self.db, hand_fills(self.db, self.MINE, accounts).candidates, accounts).trade_ids[0]
        c = hand_fills(self.db, self.COPY, accounts).candidates[0]
        self.assertEqual((c.status, c.certain, c.include, c.duplicate_of), (ti.DUPLICATE, True, False, mine))
        self.assertEqual(c.reason, "already in your journal: the trade of 8 Dec 2026, 10:00 am has the same time, "
                                   "size and entry price")

    def test_15_changing_the_account_checks_again(self):
        # What the window does when an account box is changed: Preview.mark with the new choice.
        same = {A1: self.j.acc25, A2: self.j.acc25}
        apart = {A1: self.j.acc25, A2: self.j.acc_apex}
        mine = ti.save(self.db, hand_fills(self.db, self.MINE, same).candidates, same).trade_ids[0]
        pv = hand_fills(self.db, self.COPY, same)
        c = pv.candidates[0]
        self.assertEqual((c.status, c.duplicate_of), (ti.DUPLICATE, mine))
        before, changes = snapshot(self.db.conn), self.db.conn.total_changes
        pv.mark(self.db, apart)
        self.assertEqual((c.status, c.include, c.duplicate_of, c.certain, c.reason), (ti.NEW, True, None, False, ""))
        self.assertEqual(pv.new, [c])
        pv.mark(self.db, same)
        self.assertEqual((c.status, c.include, c.duplicate_of, c.certain), (ti.DUPLICATE, False, mine, True))
        pv.mark(self.db, apart)
        self.assertEqual((c.status, c.include), (ti.NEW, True))
        self.assertSameDatabase(before, self.db.conn, "Preview.mark")
        self.assertEqual(self.db.conn.total_changes, changes)

    def test_15_exact_fills_are_found_whatever_the_account(self):
        _pv, saved = self.import_file()
        trades = self.by_key(saved.trade_ids)
        elsewhere = {A1: self.j.acc50, A2: self.j.acc50, "": self.j.acc50}
        for name in ("tradovate_fills.csv", "tradovate_orders.csv", "tradovate_position_history.csv",
                     "generic_fills_semicolon.csv"):
            with self.subTest(file=name):
                fmt, extra, keys = SAMPLES[name]
                pv = ti.preview(ti.read_table(SAMPLE_DIR / name), fmt, self.db, pc_offset=PC_OFFSET,
                                account_ids=elsewhere, **copy.deepcopy(extra))
                closed = {candidate_key(c): c for c in pv.candidates if c.status != ti.OPEN}
                self.assertEqual(set(closed), keys)
                for key, c in closed.items():
                    self.assertEqual((c.status, c.certain, c.include, c.duplicate_of),
                                     (ti.DUPLICATE, True, False, trades[key].id), f"{key}: {c.reason}")
                    self.assertIn("has these exact fills", c.reason)

    def hand_trade(self, account_id: int) -> int:
        return self.db.save_trade(Trade(account_id=account_id, trade_date="2026-12-01", trade_time="01:33",
                                        symbol=MNQ_NAME, strategy="Pullback", outcome="win", amount=120.0,
                                        entry_price=25598.75, contracts=2.0))

    def preview_with(self, accounts):
        return ti.preview(ti.read_table(SAMPLE_DIR / "tradovate_fills.csv"), "tradovate_fills", self.db,
                          pc_offset=PC_OFFSET, account_ids=accounts)

    def test_15_a_hand_typed_look_alike_on_another_account_is_not_flagged(self):
        # MNQ at 01:33 on the 50K account. T1 (01:35) goes to 25K and T9 (01:36) to Apex: neither is that trade.
        self.hand_trade(self.j.acc50)
        pv = self.preview_with(self.j.account_ids)
        self.assertEqual(pv.duplicates, [], [c.reason for c in pv.duplicates])
        self.assertEqual({candidate_key(c) for c in pv.new}, ALL_KEYS)
        self.assertTrue(all(c.include for c in pv.new))

    def test_15_a_hand_typed_look_alike_is_matched_to_the_trade_of_its_own_account(self):
        # The same hand-typed trade on the Apex account: T9 (01:36, saved to Apex) is its look-alike, not T1
        # (01:35, saved to 25K), although T1 is the nearer one in time and price.
        mine = self.hand_trade(self.j.acc_apex)
        pv = self.preview_with(self.j.account_ids)
        flagged = {candidate_key(c): c for c in pv.duplicates}
        self.assertEqual(set(flagged), {"T9"}, {k: c.reason for k, c in flagged.items()})
        self.assertEqual((flagged["T9"].certain, flagged["T9"].include, flagged["T9"].duplicate_of),
                         (False, False, mine))
        self.assertEqual(flagged["T9"].reason, "looks like the trade of 1 Dec 2026, 1:33 am already in your "
                                               "journal (same market, about the same time)")
        # move the file's first account onto Apex as well and check again: now T1 is the better twin
        pv.mark(self.db, {A1: self.j.acc_apex, A2: self.j.acc_apex})
        self.assertEqual({candidate_key(c) for c in pv.duplicates}, {"T1"})
        self.assertEqual({candidate_key(c) for c in pv.new}, ALL_KEYS - {"T1"})
        self.assertTrue(all(c.include for c in pv.new))

    def test_15_mark_sees_what_was_added_to_the_journal_since_the_preview(self):
        # The preview was made, then T1 arrived another way (here: a second import). Checking again finds it.
        pv = make_preview(self.db, "tradovate_fills.csv")
        self.assertEqual(len(pv.new), 9)
        other = make_preview(self.db, "tradovate_fills.csv")
        only_t1 = [c for c in other.candidates if candidate_key(c) == "T1"]
        t1_id = ti.save(self.db, only_t1, self.j.account_ids).trade_ids[0]
        pv.mark(self.db, self.j.account_ids)
        by = {candidate_key(c): c for c in pv.candidates if c.status != ti.OPEN}
        self.assertEqual((by["T1"].status, by["T1"].certain, by["T1"].include, by["T1"].duplicate_of),
                         (ti.DUPLICATE, True, False, t1_id))
        self.assertEqual({candidate_key(c) for c in pv.new}, ALL_KEYS - {"T1"})
        self.assertEqual([c.status for c in pv.still_open], [ti.OPEN])
        self.assertFalse(pv.still_open[0].include)
        saved = ti.save(self.db, pv.candidates, self.j.account_ids)
        self.assertEqual(set(self.by_key(saved.trade_ids)), ALL_KEYS - {"T1"})
        self.assertEqual(self.j.count(), 5 + 9)
        # ...and what was taken out of the journal since
        self.db.delete_trade(t1_id)
        fresh = make_preview(self.db, "tradovate_fills.csv")
        self.assertEqual([candidate_key(c) for c in fresh.new], ["T1"])
        self.db.delete_trade(self.by_key(saved.trade_ids)["T4"].id)
        fresh.mark(self.db, self.j.account_ids)
        self.assertEqual({candidate_key(c) for c in fresh.new}, {"T1", "T4"})
        self.assertTrue(all(c.include for c in fresh.new))


# ---- (16) look-alikes: which one, and how sure -------------------------------------------------------------------

class LookAlikes(DbCase):
    def hand_trade(self, **kw) -> int:
        base = dict(account_id=self.j.acc25, trade_date="2026-12-08", trade_time="10:05", symbol=MNQ_NAME,
                    strategy="Pullback", outcome="win", amount=4.0, entry_price=25604.0, contracts=1.0)
        base.update(kw)
        return self.db.save_trade(Trade(**base))

    SCALPS = ("A,MNQZ6,Buy,1,25601,2026-12-08 10:02:10,1\nA,MNQZ6,Sell,1,25603,2026-12-08 10:03:00,2\n"
              "A,MNQZ6,Buy,1,25604,2026-12-08 10:09:00,3\nA,MNQZ6,Sell,1,25606,2026-12-08 10:10:00,4\n")

    def test_16_of_two_scalps_the_one_at_the_journal_trades_price_is_the_twin(self):
        # Journal: MNQ 10:05 at 25604. File: 10:02 at 25601 (nearer in time) and 10:09 at 25604 (the same price).
        mine = self.hand_trade()
        pv = hand_fills(self.db, self.SCALPS)
        self.assertEqual(flags(pv), [("long", "10:02", ti.NEW, True), ("long", "10:09", ti.DUPLICATE, False)],
                         [c.reason for c in pv.candidates])
        twin = pv.candidates[1]
        self.assertEqual((twin.duplicate_of, twin.certain), (mine, False))
        self.assertEqual(twin.reason, "looks like the trade of 8 Dec 2026, 10:05 am already in your journal "
                                      "(same market, about the same time)")

    def test_16_with_equal_prices_the_nearer_in_time_is_the_twin(self):
        mine = self.hand_trade(entry_price=25602.5)   # 1.5 points from each scalp; 10:02 is 3 minutes away, 10:09 four
        pv = hand_fills(self.db, self.SCALPS)
        self.assertEqual(flags(pv), [("long", "10:02", ti.DUPLICATE, False), ("long", "10:09", ti.NEW, True)],
                         [c.reason for c in pv.candidates])
        self.assertEqual(pv.candidates[0].duplicate_of, mine)

    def test_16_two_journal_trades_two_scalps_each_gets_its_own(self):
        at_02 = self.hand_trade(trade_time="10:02", entry_price=25601.0)
        at_09 = self.hand_trade(trade_time="10:09", entry_price=25604.0)
        pv = hand_fills(self.db, self.SCALPS)
        self.assertEqual([(c.status, c.certain, c.duplicate_of) for c in pv.candidates],
                         [(ti.DUPLICATE, True, at_02), (ti.DUPLICATE, True, at_09)])

    def test_16_certain_by_time_needs_the_same_minute(self):
        # T1: long 2 MNQ, 01:35:10, 25600. The same size and price typed in at 01:34 or 01:36 is only a look-alike;
        # typed in at 01:35 it is that trade.
        for typed, certain in (("01:34", False), ("01:36", False), ("01:35", True)):
            with self.subTest(typed=typed):
                j = self.journal()
                mine = j.db.save_trade(Trade(account_id=j.acc25, trade_date="2026-12-01", trade_time=typed,
                                             symbol=MNQ_NAME, strategy="Pullback", outcome="win", amount=122.0,
                                             entry_price=25600.0, contracts=2.0))
                pv = ti.preview(ti.read_table(SAMPLE_DIR / "tradovate_fills.csv"), "tradovate_fills", j.db,
                                pc_offset=PC_OFFSET, account_ids={A1: j.acc25, A2: j.acc_apex})
                flagged = {candidate_key(c): c for c in pv.duplicates}
                self.assertEqual(set(flagged), {"T1"})
                c = flagged["T1"]
                self.assertEqual((c.certain, c.include, c.duplicate_of), (certain, False, mine), c.reason)
                label = f"1 Dec 2026, 1:{typed[3:]} am"
                self.assertEqual(c.reason,
                                 f"already in your journal: the trade of {label} has the same time, size and "
                                 "entry price" if certain else
                                 f"looks like the trade of {label} already in your journal (same market, about "
                                 "the same time)")
                self.assertIn("1 already in your journal" if certain else "1 look like duplicates", pv.summary())

    def test_16_same_minute_but_another_size_or_price_is_only_a_look_alike(self):
        for what, kw in (("size", dict(contracts=1.0)), ("price", dict(entry_price=25600.25))):
            with self.subTest(what):
                j = self.journal()
                base = dict(account_id=j.acc25, trade_date="2026-12-01", trade_time="01:35", symbol=MNQ_NAME,
                            strategy="Pullback", outcome="win", amount=122.0, entry_price=25600.0, contracts=2.0)
                base.update(kw)
                mine = j.db.save_trade(Trade(**base))
                pv = make_preview(j.db, "tradovate_fills.csv")
                flagged = {candidate_key(c): c for c in pv.duplicates}
                self.assertEqual(set(flagged), {"T1"})
                self.assertEqual((flagged["T1"].certain, flagged["T1"].duplicate_of), (False, mine))

    def test_16_no_flag_names_a_trade_by_its_number(self):
        self.hand_trade(trade_date="2026-12-01", trade_time="01:33", entry_price=25598.75, contracts=2.0)
        first = [c for c in make_preview(self.db, "tradovate_fills.csv").candidates if candidate_key(c) == "T2"]
        ti.save(self.db, first, self.j.account_ids)
        # T7 in, T8 not: a hand file that shares one of two fills with a journal trade
        for name in SAMPLES:
            with self.subTest(file=name):
                pv = make_preview(self.db, name)
                self.assertTrue(pv.duplicates)
                for c in pv.duplicates:
                    self.assertNotRegex(c.reason, r"#\s*\d|\btrade \d", c.reason)
                    self.assertRegex(c.reason, r"the trade of 1 Dec 2026, (1:33|10:05) am")


# ---- (17) a trade that may be wrong (DOUBT) --------------------------------------------------------------------

class Doubtful(DbCase):
    """MNQ: a clean trade, then a row that can't be read, then fills that no longer add up (the file ends with a
    position open). The trade after the unreadable row is DOUBT: unticked, but yours to tick."""
    ROWS = ("A,MNQZ6,Buy,1,25600,2026-12-08 10:00:00,1\n"
            "A,MNQZ6,Sell,1,25610,2026-12-08 10:05:00,2\n"
            "A,MNQZ6,Hold,1,25620,2026-12-08 11:00:00,3\n"       # the side can't be read
            "A,MNQZ6,Sell,1,25630,2026-12-08 11:10:00,4\n"
            "A,MNQZ6,Buy,1,25625,2026-12-08 11:20:00,5\n"
            "A,MNQZ6,Sell,1,25640,2026-12-08 11:30:00,6\n")
    ACCOUNTS = None

    def setUp(self):
        super().setUp()
        self.accounts = {"A": self.j.acc25}

    def preview_it(self, accounts=None):
        pv = hand_fills(self.db, self.ROWS, accounts or self.accounts)
        self.assertEqual(len(pv.parsed.problems), 1)
        return pv

    def test_17_the_fixture(self):
        pv = self.preview_it()
        self.assertEqual(flags(pv), [("long", "10:00", ti.NEW, True), ("short", "11:10", ti.DOUBT, False),
                                     ("short", "11:30", ti.OPEN, False)])
        self.assertEqual(pv.doubtful, [pv.candidates[1]])
        self.assertIn("1 to check", pv.summary())
        self.assertIn("1 new", pv.summary())

    def test_17_left_unticked_it_is_not_saved(self):
        pv = self.preview_it()
        saved = ti.save(self.db, pv.candidates, self.accounts)
        self.assertEqual(len(saved.trade_ids), 1)
        self.assertEqual(self.db.trade(saved.trade_ids[0]).trade_time, "10:00")
        self.assertEqual(self.j.count(), 5 + 1)
        self.assertIsNone(pv.candidates[1].saved_id)

    def test_17_ticked_by_hand_it_is_saved_and_then_recognised(self):
        pv = self.preview_it()
        pv.candidates[1].include = True
        saved = ti.save(self.db, pv.candidates, self.accounts)
        self.assertEqual((len(saved.trade_ids), saved.failed), (2, []))
        t = self.db.trade(saved.trade_ids[1])
        # short 1 from 25630 to 25625: 5 points x $2 = $10
        self.assertEqual((t.trade_time, t.exit_time, t.contracts, t.entry_price, t.exit_price, t.outcome, t.amount),
                         ("11:10", "11:20", 1, 25630.0, 25625.0, "win", 10.0))
        self.assertEqual(t.tag_ids, {ti.import_tag_id(self.db)})
        self.assertEqual(len(self.db.trade_fills(t.id)), 2)
        again = self.preview_it()
        self.assertEqual(flags(again), [("long", "10:00", ti.DUPLICATE, False), ("short", "11:10", ti.DUPLICATE, False),
                                        ("short", "11:30", ti.OPEN, False)])
        self.assertEqual(again.candidates[1].duplicate_of, t.id)
        self.assertEqual(again.doubtful, [])
        self.assertEqual(ti.save(self.db, again.candidates, self.accounts).trade_ids, [])

    def test_17_a_look_alike_in_the_journal_is_flagged(self):
        mine = self.db.save_trade(Trade(account_id=self.j.acc25, trade_date="2026-12-08", trade_time="11:08",
                                        symbol=MNQ_NAME, strategy="Pullback", outcome="win", amount=10.0,
                                        entry_price=25630.0, contracts=1.0))
        pv = self.preview_it()
        c = pv.candidates[1]
        self.assertEqual((c.status, c.certain, c.include, c.duplicate_of), (ti.DUPLICATE, False, False, mine))

    def test_17_checking_again_does_not_turn_a_doubtful_trade_into_a_ticked_new_one(self):
        # The doubtful trade looked like a journal trade on the 25K account. Then the file's account is switched to
        # 50K: it is no longer a duplicate, but it is still a trade that may be wrong, so it must come back as
        # DOUBT and unticked, not as a ticked new trade.
        self.db.save_trade(Trade(account_id=self.j.acc25, trade_date="2026-12-08", trade_time="11:08",
                                 symbol=MNQ_NAME, strategy="Pullback", outcome="win", amount=10.0,
                                 entry_price=25630.0, contracts=1.0))
        pv = self.preview_it()
        c = pv.candidates[1]
        self.assertEqual(c.status, ti.DUPLICATE)
        pv.mark(self.db, {"A": self.j.acc50})
        self.assertEqual((c.status, c.include, c.duplicate_of), (ti.DOUBT, False, None),
                         "after the re-check the doubtful trade is offered as an ordinary new trade")
        self.assertIn("couldn’t be read", c.reason)
        fresh = self.preview_it({"A": self.j.acc50})
        self.assertEqual(flags(pv), flags(fresh), "a re-check and a fresh preview disagree")

    def test_17_a_doubtful_trade_without_a_twin_stays_doubtful_through_a_re_check(self):
        pv = self.preview_it()
        pv.mark(self.db, {"A": self.j.acc50})
        pv.mark(self.db, self.accounts)
        self.assertEqual(flags(pv), [("long", "10:00", ti.NEW, True), ("short", "11:10", ti.DOUBT, False),
                                     ("short", "11:30", ti.OPEN, False)])
        self.assertIn("couldn’t be read", pv.candidates[1].reason)


# ---- (18) save: never twice, nothing half-saved ----------------------------------------------------------------

class SaveOnce(DbCase):
    def test_18_saved_id_is_the_journal_trade(self):
        pv = make_preview(self.db, "tradovate_fills.csv")
        self.assertTrue(all(c.saved_id is None for c in pv.candidates))
        saved = ti.save(self.db, pv.candidates, self.j.account_ids)
        trades = self.by_key(saved.trade_ids)
        for c in pv.candidates:
            if c.status == ti.OPEN:
                self.assertIsNone(c.saved_id)
            else:
                self.assertEqual(c.saved_id, trades[candidate_key(c)].id, candidate_key(c))

    def test_18_saving_the_same_preview_twice_adds_nothing(self):
        pv = make_preview(self.db, "tradovate_fills.csv")
        first = ti.save(self.db, pv.candidates, self.j.account_ids)
        self.assertEqual(len(first.trade_ids), 9)
        before, changes = snapshot(self.db.conn), self.db.conn.total_changes
        copies = self.safety_copies()
        second = ti.save(self.db, pv.candidates, self.j.account_ids)
        self.assertEqual((second.trade_ids, second.failed, second.backup), ([], [], None))
        self.assertSameDatabase(before, self.db.conn, "the second save of the same preview")
        self.assertEqual(self.db.conn.total_changes, changes)
        self.assertEqual(self.safety_copies(), copies, "a safety copy was made for an import of nothing")
        self.assertEqual(self.j.count(), 5 + 9)

    def test_18_a_second_save_only_takes_what_was_ticked_since(self):
        pv = make_preview(self.db, "tradovate_fills.csv")
        for c in pv.candidates:
            c.include = c.include and candidate_key(c) in FIRST_TWO_DAYS_KEYS
        first = ti.save(self.db, pv.candidates, self.j.account_ids)
        self.assertEqual(set(self.by_key(first.trade_ids)), FIRST_TWO_DAYS_KEYS)
        for c in pv.candidates:
            c.include = c.status != ti.OPEN
        second = ti.save(self.db, pv.candidates, self.j.account_ids)
        self.assertEqual(set(self.by_key(second.trade_ids)), ALL_KEYS - FIRST_TWO_DAYS_KEYS)
        self.assertEqual(self.j.count(), 5 + 9)
        self.assertEqual(self.j.count("trade_fills"), 2 + len(FILLS))   # 21 fills + the reversal's second half - OPEN

    def test_18_progress_is_reported_after_every_trade(self):
        pv = make_preview(self.db, "tradovate_fills.csv")
        seen = []
        counts = []

        def progress(done, total):
            seen.append((done, total))
            counts.append(self.j.count())

        saved = ti.save(self.db, pv.candidates, self.j.account_ids, progress=progress)
        self.assertEqual(len(saved.trade_ids), 9)
        self.assertEqual(seen, [(n, 9) for n in range(1, 10)])
        self.assertEqual(counts, [5 + n for n in range(1, 10)], "progress ran before the trade was in the journal")

    def test_18_progress_counts_only_ticked_trades_and_failed_ones_too(self):
        pv = make_preview(self.db, "tradovate_fills.csv")
        for c in pv.candidates:
            if candidate_key(c) in ("T5", "T6"):
                c.include = False
        real = self.db.save_trade

        def flaky(t):
            if (t.trade_date, t.trade_time) == ("2026-12-02", "02:00"):   # T4
                raise sqlite3.OperationalError("database is locked")
            return real(t)

        seen = []
        with mock.patch.object(self.db, "save_trade", side_effect=flaky):
            saved = ti.save(self.db, pv.candidates, self.j.account_ids, progress=lambda d, t: seen.append((d, t)))
        self.assertEqual((len(saved.trade_ids), len(saved.failed)), (6, 1))
        self.assertEqual(seen, [(n, 7) for n in range(1, 8)])

    def test_18_no_progress_call_when_there_is_nothing_to_save(self):
        self.import_file()
        again = make_preview(self.db, "tradovate_fills.csv")
        seen = []
        ti.save(self.db, again.candidates, self.j.account_ids, progress=lambda d, t: seen.append((d, t)))
        self.assertEqual(seen, [])

    def failing_links(self, nth: int):
        real = self.db.add_trade_fills
        calls = []

        def flaky(trade_id, fills):
            calls.append(trade_id)
            if len(calls) == nth:
                raise sqlite3.OperationalError("database is locked")
            return real(trade_id, fills)

        return mock.patch.object(self.db, "add_trade_fills", side_effect=flaky), calls

    def test_18_a_trade_whose_fills_could_not_be_linked_leaves_nothing_behind(self):
        # Trades are saved oldest first: the third is T2 (1 Dec 10:05).
        pv = make_preview(self.db, "tradovate_fills.csv")
        old = trade_rows(self.db.conn, self.j.old_ids)
        patch, calls = self.failing_links(3)
        with patch:
            saved = ti.save(self.db, pv.candidates, self.j.account_ids)
        self.assertEqual(len(calls), 9)
        trades = self.by_key(saved.trade_ids)
        self.assertEqual(set(trades), ALL_KEYS - {"T2"})
        self.assertEqual([(candidate_key(c), why) for c, why in saved.failed], [("T2", "database is locked")])
        self.assertEqual(self.j.count(), 5 + 8)     # (the number the failed one had is the next one's)
        self.assertEqual({r[0] for r in self.db.conn.execute("SELECT DISTINCT trade_id FROM trade_fills")}
                         - set(self.j.old_ids), set(saved.trade_ids))
        for child in CHILDREN:
            orphans = self.db.conn.execute(
                f"SELECT COUNT(*) FROM {child} WHERE trade_id NOT IN (SELECT id FROM trades)").fetchone()[0]
            self.assertEqual(orphans, 0, child)
        self.assertEqual(trade_rows(self.db.conn, self.j.old_ids), old)
        self.assertFalse(self.db.conn.in_transaction)
        failed = saved.failed[0][0]
        self.assertIsNone(failed.saved_id)
        self.assertEqual((failed.status, failed.include), (ti.NEW, True))
        for tid in saved.trade_ids:
            self.assertTrue(self.db.trade_fills(tid))
        # stats don't count it
        self.assertAlmostEqual(sum(t.pnl for t in self.db.trades()), SEEDED_PNL + IMPORTED_PNL - EXPECTED["T2"]["pnl"],
                               places=6)

    def test_18_pressing_import_again_after_a_failure_saves_only_the_failed_one(self):
        pv = make_preview(self.db, "tradovate_fills.csv")
        patch, _calls = self.failing_links(3)
        with patch:
            first = ti.save(self.db, pv.candidates, self.j.account_ids)
        self.assertEqual(len(first.trade_ids), 8)
        second = ti.save(self.db, pv.candidates, self.j.account_ids)
        self.assertEqual((set(self.by_key(second.trade_ids)), second.failed), ({"T2"}, []))
        self.assertEqual(self.j.count(), 5 + 9)
        t2 = self.db.trade(second.trade_ids[0])
        self.assertEqual([(f["side"], f["qty"], f["price"]) for f in self.db.trade_fills(t2.id)],
                         [("sell", 3.0, 3650.0), ("buy", 3.0, 3654.2)])
        self.assertEqual(make_preview(self.db, "tradovate_fills.csv").new, [])
        self.assertEqual(ti.save(self.db, pv.candidates, self.j.account_ids).trade_ids, [])

    def test_18_a_fresh_preview_after_a_failure_offers_only_the_failed_one(self):
        pv = make_preview(self.db, "tradovate_fills.csv")
        patch, _calls = self.failing_links(9)        # the last one: T8
        with patch:
            saved = ti.save(self.db, pv.candidates, self.j.account_ids)
        self.assertEqual({candidate_key(c) for c, _why in saved.failed}, {"T8"})
        again = make_preview(self.db, "tradovate_fills.csv")
        self.assertEqual([candidate_key(c) for c in again.new], ["T8"])
        self.assertEqual(len(again.duplicates), 8)
        self.assertTrue(all(c.certain for c in again.duplicates))

    def test_18_every_save_failing_leaves_the_journal_as_it_was_but_for_the_tag(self):
        pv = make_preview(self.db, "tradovate_fills.csv")
        before = snapshot(self.db.conn)
        for step in ("add_trade_fills", "save_track"):
            with mock.patch.object(self.db, step, side_effect=sqlite3.OperationalError("disk I/O error")):
                saved = ti.save(self.db, pv.candidates, self.j.account_ids)
            self.assertEqual((saved.trade_ids, len(saved.failed)), ([], 9))
            self.assertTrue(all(why == "disk I/O error" for _c, why in saved.failed))
            after = snapshot(self.db.conn)
            for table in ("trades",) + CHILDREN:
                self.assertEqual(before[table], after[table], (step, table))
        self.assertEqual(self.j.count(), 5)
        self.assertEqual(ti.unfinished_count(self.db), 0)


# ---- (19) how other platforms write a contract ------------------------------------------------------------------

class Spellings(DbCase):
    def one_trade(self, symbol: str, entry="25600", exit_="25610", side="Long", when="2026-12-08 10:00:00",
                  until="2026-12-08 10:30:00"):
        pv = hand_trades(self.db, f"A,{symbol},{side},1,{entry},{exit_},{when},{until}\n", {"A": self.j.acc25})
        self.assertEqual(pv.parsed.problems, [])
        self.assertEqual(len(pv.candidates), 1)
        return pv

    def test_19_contracts_as_other_platforms_write_them(self):
        # All of these are the December 2026 Micro Nasdaq; the gold one is December 2026 Micro Gold.
        for written, name, contract, chart in (
                ("/MNQZ26", MNQ_NAME, "MNQZ2026", "CME_MINI:MNQZ2026"),
                ("MNQ 12-26", MNQ_NAME, "MNQZ2026", "CME_MINI:MNQZ2026"),
                ("MNQ DEC26", MNQ_NAME, "MNQZ2026", "CME_MINI:MNQZ2026"),
                ("MNQZ6.CME", MNQ_NAME, "MNQZ2026", "CME_MINI:MNQZ2026"),
                ("MNQZ6", MNQ_NAME, "MNQZ2026", "CME_MINI:MNQZ2026"),
                ("F.US.MGCZ26", GOLD_NAME, "MGCZ2026", "COMEX_MINI:MGCZ2026")):
            with self.subTest(written=written):
                j = self.journal()
                gold = name == GOLD_NAME
                table = ti.read_table(HAND_TRADES_HEAD + f"A,{written},Long,1,{'3650' if gold else '25600'},"
                                      f"{'3655' if gold else '25610'},2026-12-08 10:00:00,2026-12-08 10:30:00\n")
                pv = ti.preview(table, "generic", j.db, zone=SYDNEY, mapping=copy.deepcopy(HAND_TRADES_MAPPING),
                                pc_offset=PC_OFFSET)
                self.assertEqual(pv.parsed.problems, [])
                saved = ti.save(j.db, pv.candidates, {"A": j.acc25})
                self.assertEqual((len(saved.trade_ids), saved.failed), (1, []))
                t = j.db.trade(saved.trade_ids[0])
                self.assertEqual((t.symbol, t.contract), (name, contract))
                # MNQ: 10 points x $2 = $20; MGC: 5 points x $10 = $50
                self.assertEqual((t.outcome, t.amount), ("win", 50.0 if gold else 20.0))
                self.assertEqual(contracts.chart_symbol(t.symbol, t.contract), (chart, ""))
                self.assertEqual(sorted(j.db.symbols(active_only=False)), sorted(config.DEFAULT_SYMBOLS))

    def test_19_the_same_trade_under_another_spelling_is_a_duplicate(self):
        first = self.one_trade("MNQZ6")
        mine = ti.save(self.db, first.candidates, {"A": self.j.acc25}).trade_ids[0]
        for written in ("/MNQZ26", "MNQ 12-26", "MNQ DEC26", "MNQZ6.CME", "CME_MINI:MNQZ2026"):
            with self.subTest(written=written):
                c = self.one_trade(written).candidates[0]
                self.assertEqual((c.status, c.certain, c.include, c.duplicate_of), (ti.DUPLICATE, True, False, mine),
                                 c.reason)

    def test_19_tickers_that_only_look_like_a_contract_are_kept_whole(self):
        # HK50 is not "H, K 2050" and SQ3 is not "S, Q 2023": the journal has no dollar value for them, so the
        # trade is saved under the ticker as written, with no contract, as a win or loss by the price move.
        for ticker in ("HK50", "EU50", "SQ3"):
            with self.subTest(ticker=ticker):
                j = self.journal()
                table = ti.read_table(HAND_TRADES_HEAD +
                                      f"A,{ticker},Long,1,100,101.5,2026-12-08 10:00:00,2026-12-08 10:30:00\n")
                pv = ti.preview(table, "generic", j.db, zone=SYDNEY, mapping=copy.deepcopy(HAND_TRADES_MAPPING),
                                pc_offset=PC_OFFSET)
                saved = ti.save(j.db, pv.candidates, {"A": j.acc25})
                self.assertEqual((len(saved.trade_ids), saved.failed), (1, []))
                t = j.db.trade(saved.trade_ids[0])
                self.assertEqual((t.symbol, t.outcome, t.amount), (ticker, "win", 0.0))
                self.assertEqual([f["symbol"] for f in j.db.trade_fills(t.id)], [ticker, ticker])
                self.assertEqual(contracts.chart_symbol(t.symbol, t.contract), (ticker, ""))
                again = ti.preview(table, "generic", j.db, zone=SYDNEY, mapping=copy.deepcopy(HAND_TRADES_MAPPING),
                                   pc_offset=PC_OFFSET)
                self.assertEqual([(c.status, c.certain, c.duplicate_of) for c in again.candidates],
                                 [(ti.DUPLICATE, True, t.id)])

    # FIXED BUG: the symbol was kept whole, but the trade's contract column still got an invented contract
    # ("HK2050", "EU2050", "SQ2023"): Database.add_trade_fills -> _contract_from_fills -> contracts.from_fills
    # read the fills' symbol with the unguarded rule. It now believes only what split_contract believes.
    def test_19_tickers_that_only_look_like_a_contract_get_no_invented_contract(self):
        table = ti.read_table(HAND_TRADES_HEAD + "A,HK50,Long,1,100,101.5,2026-12-08 10:00:00,2026-12-08 10:30:00\n"
                              "A,EU50,Long,1,100,101.5,2026-12-08 11:00:00,2026-12-08 11:30:00\n"
                              "A,SQ3,Long,1,100,101.5,2026-12-08 12:00:00,2026-12-08 12:30:00\n")
        pv = ti.preview(table, "generic", self.db, zone=SYDNEY, mapping=copy.deepcopy(HAND_TRADES_MAPPING),
                        pc_offset=PC_OFFSET)
        saved = ti.save(self.db, pv.candidates, {"A": self.j.acc25})
        self.assertEqual(len(saved.trade_ids), 3)
        self.assertEqual([(t.symbol, t.contract) for t in (self.db.trade(i) for i in saved.trade_ids)],
                         [("HK50", ""), ("EU50", ""), ("SQ3", "")])
        for symbol in ("HK50", "EU50", "SQ3", "UK100", "BINANCE:BTCUSDT", "", None):
            with self.subTest(symbol=symbol):
                self.assertEqual(contracts.from_fills([{"symbol": symbol, "filled_at": "2026-12-08 10:00:00"}], 2026), "")
        # a real contract on a trade's fills is still found: the entry fill's, in the stored form
        for symbol, stored in (("MGCZ6", "MGCZ2026"), ("MNQZ26", "MNQZ2026"), ("COMEX_MINI:MGCG2027", "MGCG2027"),
                               ("ZBH7", "ZBH2027"), ("mgcz2026", "MGCZ2026")):
            with self.subTest(symbol=symbol):
                fills = [{"symbol": "HK50", "filled_at": "2026-12-08 09:00:00"},
                         {"symbol": symbol, "filled_at": "2026-12-08 10:00:00"},
                         {"symbol": "MGCG7", "filled_at": "2026-12-08 11:00:00"}]
                self.assertEqual(contracts.from_fills(fills, 2026), stored)

    def test_19_small_price_moves_without_a_dollar_value_are_wins_and_losses(self):
        # EURUSD 1.0850 -> 1.0853 is three pips: a win for a long, a loss for a short. Not "breakeven".
        for side, entry, exit_, outcome in (("Long", "1.0850", "1.0853", "win"), ("Short", "1.0850", "1.0853", "loss"),
                                            ("Long", "0.15", "0.154", "win"), ("Short", "0.154", "0.15", "win"),
                                            ("Long", "1.0850", "1.0850", "breakeven")):
            with self.subTest(side=side, entry=entry, exit=exit_):
                j = self.journal()
                table = ti.read_table(HAND_TRADES_HEAD +
                                      f"A,EURUSD,{side},1,{entry},{exit_},2026-12-08 10:00:00,2026-12-08 10:30:00\n")
                pv = ti.preview(table, "generic", j.db, zone=SYDNEY, mapping=copy.deepcopy(HAND_TRADES_MAPPING),
                                pc_offset=PC_OFFSET)
                saved = ti.save(j.db, pv.candidates, {"A": j.acc25})
                t = j.db.trade(saved.trade_ids[0])
                self.assertEqual((t.symbol, t.outcome, t.amount, t.pnl), ("EURUSD", outcome, 0.0, 0.0))
                self.assertEqual((t.entry_price, t.exit_price), (float(entry), float(exit_)))
                # a $0 win or loss must not upset the stats: the seeded trades' total is unchanged
                self.assertAlmostEqual(stats.summarize(j.db.trades())["net"], SEEDED_PNL, places=6)


# ---- (20) a file with dates but no times ------------------------------------------------------------------------

class DatesOnly(DbCase):
    ROWS = ("A,MNQZ6,Long,1,25600,25610,2026-12-08,2026-12-08\n"
            "A,MGCG7,Short,2,3650,3655,2026-12-08,2026-12-09\n")

    def test_20_no_time_is_invented(self):
        accounts = {"A": self.j.acc25}
        pv = hand_trades(self.db, self.ROWS, accounts)
        self.assertEqual(pv.parsed.problems, [])
        saved = ti.save(self.db, pv.candidates, accounts)
        self.assertEqual((len(saved.trade_ids), saved.failed), (2, []))
        by_symbol = {t.symbol: t for t in (self.db.trade(i) for i in saved.trade_ids)}
        mnq, gold = by_symbol[MNQ_NAME], by_symbol[GOLD_NAME]
        self.assertEqual((mnq.trade_date, mnq.trade_time, mnq.exit_time), ("2026-12-08", "", ""))
        self.assertEqual((gold.trade_date, gold.trade_time, gold.exit_time), ("2026-12-08", "", ""))
        self.assertEqual((mnq.outcome, mnq.amount), ("win", 20.0))            # 10 points x $2
        self.assertEqual((gold.outcome, gold.amount), ("loss", 100.0))        # short 2, 5 points against, x $10
        self.assertEqual((mnq.contract, gold.contract), ("MNQZ2026", "MGCG2027"))
        # the same file again; and typed in by hand without a time, it is a look-alike
        again = hand_trades(self.db, self.ROWS, accounts)
        self.assertEqual([(c.status, c.certain) for c in again.candidates], [(ti.DUPLICATE, True)] * 2)
        self.assertEqual({c.duplicate_of for c in again.candidates}, set(saved.trade_ids))
        self.assertAlmostEqual(stats.summarize(self.db.trades())["net"], SEEDED_PNL + 20.0 - 100.0, places=6)
        self.assertEqual(ti.unfinished_count(self.db), 2)

    def test_20_next_to_a_hand_typed_trade_of_that_day(self):
        accounts = {"A": self.j.acc25}
        mine = self.db.save_trade(Trade(account_id=self.j.acc25, trade_date="2026-12-08", trade_time="10:15",
                                        symbol=MNQ_NAME, strategy="Pullback", outcome="win", amount=20.0,
                                        entry_price=25600.0, contracts=1.0))
        pv = hand_trades(self.db, self.ROWS, accounts)
        by = {c.root: c for c in pv.candidates}
        self.assertEqual((by["MNQ"].status, by["MNQ"].certain, by["MNQ"].include, by["MNQ"].duplicate_of),
                         (ti.DUPLICATE, False, False, mine))
        self.assertEqual((by["MGC"].status, by["MGC"].include), (ti.NEW, True))


# ---- (21) more ways a preview must write nothing ---------------------------------------------------------------

class StillWritesNothing(DbCase):
    def test_21_preview_with_accounts_and_re_checks_write_nothing(self):
        self.import_file("tradovate_fills_first_two_days.csv")
        before, changes = snapshot(self.db.conn), self.db.conn.total_changes
        digest, copies = file_hash(self.j.path), self.safety_copies()
        for name, (fmt, extra, _keys) in SAMPLES.items():
            pv = ti.preview(ti.read_table(SAMPLE_DIR / name), fmt, self.db, pc_offset=PC_OFFSET,
                            account_ids=self.j.account_ids, **copy.deepcopy(extra))
            pv.mark(self.db, {A1: self.j.acc50, A2: self.j.acc50, "": self.j.acc50})
            pv.mark(self.db)
            pv.summary()
        self.assertSameDatabase(before, self.db.conn, "previews and re-checks")
        self.assertEqual(self.db.conn.total_changes, changes)
        self.assertEqual(file_hash(self.j.path), digest)
        self.assertEqual(self.safety_copies(), copies)

    def test_21_a_refused_or_unreadable_file_writes_nothing(self):
        before, changes = snapshot(self.db.conn), self.db.conn.total_changes
        for text in ("", "just one line\n", "Symbol,Side\n", 'a,b\n"unclosed,1\n'):
            try:
                table = ti.read_table(text, name="x.csv")
                ti.preview(table, ti.detect_format(table) or "generic", self.db, pc_offset=PC_OFFSET)
            except ti.CsvError:
                pass
        self.assertSameDatabase(before, self.db.conn, "files that can't be imported")
        self.assertEqual(self.db.conn.total_changes, changes)

    def test_21_a_candidate_is_never_saved_from_a_preview_that_was_only_looked_at(self):
        pv = make_preview(self.db, "tradovate_fills.csv")
        del pv
        self.assertEqual(self.j.count(), 5)
        self.assertEqual(self.j.imported_tags(), [])
        self.assertIsNone(self.db.setting(ti.TAG_SETTING) or None)


# ---- (22) the same trades read on another clock ----------------------------------------------------------------

class OtherClock(DbCase):
    """Tradovate's Orders report has no time zone: it is read on the PC's clock, which can be an hour out (daylight
    saving) or simply the wrong zone. The order numbers still say which trades they are."""

    def orders(self, minutes_out: int):
        return ti.preview(ti.read_table(SAMPLE_DIR / "tradovate_orders.csv"), "tradovate_orders", self.db,
                          pc_offset=PC_OFFSET + minutes_out, account_ids=self.j.account_ids)

    def test_22_the_orders_report_an_hour_out_after_the_fills_report(self):
        _pv, saved = self.import_file()
        for minutes, words in ((60, "about 1 hour"), (-60, "about 1 hour"), (-330, "about 5.5 hours")):
            with self.subTest(minutes_out=minutes):
                pv = self.orders(minutes)
                closed = [c for c in pv.candidates if c.status != ti.OPEN]
                self.assertEqual(len(closed), 9)
                self.assertEqual(pv.new, [], [(c.trade_time, c.symbol) for c in pv.new])
                for c in closed:
                    self.assertEqual((c.status, c.certain, c.include), (ti.DUPLICATE, False, False), c.reason)
                    self.assertIn("the order number matches the trade of", c.reason)
                    self.assertIn(f"but the time differs by {words}: check the “Times in the file” box", c.reason)
                self.assertEqual({c.duplicate_of for c in closed}, set(saved.trade_ids))
                self.assertIn("9 look like duplicates", pv.summary())
                self.assertEqual(ti.save(self.db, pv.candidates, self.j.account_ids).trade_ids, [])
        self.assertEqual(self.j.count(), 5 + 9)

    def test_22_on_the_right_clock_they_are_the_very_same_fills_as_before(self):
        _pv, saved = self.import_file()
        pv = self.orders(0)
        closed = [c for c in pv.candidates if c.status != ti.OPEN]
        self.assertTrue(all(c.status == ti.DUPLICATE and c.certain for c in closed), [c.reason for c in closed])
        self.assertTrue(all("has these exact fills" in c.reason for c in closed))

    def test_22_the_fills_report_after_an_orders_report_that_was_read_an_hour_out(self):
        pv = self.orders(60)
        saved = ti.save(self.db, pv.candidates, self.j.account_ids)
        self.assertEqual(len(saved.trade_ids), 9)
        fills = make_preview(self.db, "tradovate_fills.csv")   # states its own zone: there is no box to change
        self.assertEqual(fills.new, [], [(c.trade_time, c.symbol) for c in fills.new])
        closed = [c for c in fills.candidates if c.status != ti.OPEN]
        for c in closed:
            self.assertEqual((c.status, c.certain, c.include), (ti.DUPLICATE, False, False), c.reason)
            self.assertIn("but the time differs by about 1 hour: that trade may have been imported with the wrong "
                          "time zone", c.reason)
        self.assertEqual({c.duplicate_of for c in closed}, set(saved.trade_ids))

    def test_22_checking_writes_nothing(self):
        self.import_file()
        before, changes = snapshot(self.db.conn), self.db.conn.total_changes
        self.orders(60)
        self.assertSameDatabase(before, self.db.conn, "a preview on another clock")
        self.assertEqual(self.db.conn.total_changes, changes)


# ---- (23) a file without an account column, once for each copied account -----------------------------------------

class CopiedAccountFile(DbCase):
    """DeepCharts names no account. The same file imported for a second journal account is that account's own
    trades (a trade copier), with their own fills."""

    def deep(self, account_id: int):
        return ti.preview(ti.read_table(SAMPLE_DIR / "deepcharts.csv"), "deepcharts", self.db, zone=SYDNEY,
                          account_ids={"": account_id})

    def closed(self, pv):
        return [c for c in pv.candidates if c.status != ti.OPEN]

    def copy_to(self, account_id: int):
        """The file again for another account: every trade ticked by hand, as the preview asks, then saved."""
        pv = self.deep(account_id)
        for c in self.closed(pv):
            c.include = True
        return ti.save(self.db, pv.candidates, {"": account_id})

    def test_23_the_same_file_for_another_account_is_flagged_and_unticked(self):
        """Was a bug: it came back "8 new", all ticked, so the file opened again with the account box on another
        account (the box starts on the account last used in the Journal) doubled the trades with one click."""
        first = ti.save(self.db, self.deep(self.j.acc25).candidates, {"": self.j.acc25})
        pv = self.deep(self.j.acc50)
        closed = self.closed(pv)
        self.assertEqual([(c.status, c.certain, c.include, c.duplicate_of) for c in closed],
                         [(ti.DUPLICATE, False, False, trade_id) for trade_id in first.trade_ids])
        for c in closed:
            self.assertTrue(c.reason.startswith("these exact fills are already on the trade of "), c.reason)
            self.assertTrue(c.reason.endswith(", on another account: tick this one only if it is that trade copied "
                                              "to the account chosen here"), c.reason)
        self.assertIn("0 new", pv.summary())
        self.assertIn("8 look like duplicates", pv.summary())
        self.assertEqual(ti.save(self.db, pv.candidates, {"": self.j.acc50}).trade_ids, [])
        self.assertEqual(self.j.count(), 5 + 8)

    def test_23_the_second_account_gets_its_own_trades_with_their_fills(self):
        first = ti.save(self.db, self.deep(self.j.acc25).candidates, {"": self.j.acc25})
        self.assertEqual((len(first.trade_ids), first.failed), (8, []))
        second = self.copy_to(self.j.acc50)
        self.assertEqual((len(second.trade_ids), second.failed), (8, []))
        self.assertEqual(self.j.count(), 5 + 16)
        for mine, twin in zip(first.trade_ids, second.trade_ids):
            a, b = self.db.trade(mine), self.db.trade(twin)
            self.assertEqual((a.account_id, b.account_id), (self.j.acc25, self.j.acc50))
            self.assertEqual((b.trade_date, b.trade_time, b.symbol, b.contracts, b.entry_price, b.exit_price, b.pnl),
                             (a.trade_date, a.trade_time, a.symbol, a.contracts, a.entry_price, a.exit_price, a.pnl))
            mine_fills, twin_fills = self.db.trade_fills(mine), self.db.trade_fills(twin)
            self.assertTrue(twin_fills, "the copied account's trade was saved without its fills")
            self.assertEqual([(f["side"], f["qty"], f["price"], f["filled_at"]) for f in twin_fills],
                             [(f["side"], f["qty"], f["price"], f["filled_at"]) for f in mine_fills])
            self.assertEqual([ti._plain_key(f["fill_key"]) for f in twin_fills], [f["fill_key"] for f in mine_fills])
            self.assertTrue(all(f"@account:{self.j.acc50}" in f["fill_key"] for f in twin_fills))
            self.assertTrue(all("@account:" not in f["fill_key"] for f in mine_fills))

    def test_23_each_account_then_recognises_its_own(self):
        first = ti.save(self.db, self.deep(self.j.acc25).candidates, {"": self.j.acc25})
        second = self.copy_to(self.j.acc50)
        self.assertEqual((len(second.trade_ids), second.failed), (8, []))
        for account_id, saved in ((self.j.acc25, first), (self.j.acc50, second)):
            pv = self.deep(account_id)
            closed = self.closed(pv)
            self.assertTrue(all((c.status, c.certain, c.include) == (ti.DUPLICATE, True, False) for c in closed),
                            [c.reason for c in closed])
            self.assertEqual([c.duplicate_of for c in closed], saved.trade_ids)
            self.assertTrue(all("has these exact fills" in c.reason for c in closed))
            self.assertEqual(ti.save(self.db, pv.candidates, {"": account_id}).trade_ids, [])
        third = self.closed(self.deep(self.j.acc_apex))   # a third account: flagged again, yours to tick
        self.assertTrue(all((c.status, c.certain, c.include) == (ti.DUPLICATE, False, False) for c in third))
        self.assertEqual(self.j.count(), 5 + 16)

    def test_23_the_copied_account_is_still_recognised_once_the_first_is_gone(self):
        first = ti.save(self.db, self.deep(self.j.acc25).candidates, {"": self.j.acc25})
        second = self.copy_to(self.j.acc50)
        for trade_id in first.trade_ids:
            self.db.delete_trade(trade_id)
        closed = self.closed(self.deep(self.j.acc50))
        self.assertEqual([(c.status, c.certain, c.duplicate_of) for c in closed],
                         [(ti.DUPLICATE, True, trade_id) for trade_id in second.trade_ids])
        again = self.deep(self.j.acc25)
        self.assertTrue(all(c.status == ti.NEW and c.include for c in self.closed(again)))
        back = ti.save(self.db, again.candidates, {"": self.j.acc25})
        self.assertEqual((len(back.trade_ids), back.failed), (8, []))
        self.assertTrue(all("@account:" not in f["fill_key"] for t in back.trade_ids for f in self.db.trade_fills(t)))

    def test_23_changing_the_account_box_checks_again(self):
        first = ti.save(self.db, self.deep(self.j.acc25).candidates, {"": self.j.acc25})
        pv = self.deep(self.j.acc25)
        self.assertEqual([c.duplicate_of for c in self.closed(pv)], first.trade_ids)
        pv.mark(self.db, {"": self.j.acc50})
        self.assertEqual([(c.status, c.certain, c.include, c.duplicate_of) for c in self.closed(pv)],
                         [(ti.DUPLICATE, False, False, trade_id) for trade_id in first.trade_ids])
        self.assertTrue(all("on another account" in c.reason for c in self.closed(pv)))
        pv.mark(self.db, {"": self.j.acc25})
        self.assertEqual([(c.status, c.certain, c.duplicate_of) for c in self.closed(pv)],
                         [(ti.DUPLICATE, True, trade_id) for trade_id in first.trade_ids])

    def test_23_a_trade_whose_fills_went_to_another_trade_meanwhile_is_not_saved_without_them(self):
        # looked at, then the same file was imported from somewhere else, then Import was pressed here
        pv = self.deep(self.j.acc25)
        self.assertTrue(all(c.status == ti.NEW for c in self.closed(pv)))
        first = ti.save(self.db, self.deep(self.j.acc25).candidates, {"": self.j.acc25})
        fills = self.j.count("trade_fills")
        late = ti.save(self.db, pv.candidates, {"": self.j.acc25})
        self.assertEqual(late.trade_ids, [])
        self.assertEqual([c for c, _why in late.failed], sorted(self.closed(pv), key=lambda c: c.entry_at))
        self.assertEqual({why for _c, why in late.failed},
                         {"some of its fills are already on another trade in your journal, so it was left out: open "
                          "the file again to see which trade that is"})
        self.assertTrue(all(c.saved_id is None for c in pv.candidates))
        self.assertEqual(self.j.count(), 5 + 8)
        self.assertEqual(self.j.count("trade_fills"), fills)
        self.assertEqual(sorted(t.id for t in self.db.trades() if t.id not in self.j.old_ids), first.trade_ids)

    def test_23_a_duplicate_ticked_on_purpose_is_still_saved(self):
        ti.save(self.db, self.deep(self.j.acc25).candidates, {"": self.j.acc25})
        pv = self.deep(self.j.acc25)
        c = self.closed(pv)[0]
        self.assertEqual((c.status, c.certain), (ti.DUPLICATE, True))
        c.include = True   # "import it anyway? You'd have it twice": yes
        saved = ti.save(self.db, pv.candidates, {"": self.j.acc25})
        self.assertEqual((len(saved.trade_ids), saved.failed), (1, []))
        self.assertEqual(self.db.trade_fills(saved.trade_ids[0]), [], "its fills stay on the trade that has them")
        self.assertEqual(self.j.count(), 5 + 9)


class NumberedFillsOnAnotherAccount(DbCase):
    """Tradovate's Performance report names no account either, but its rows carry Tradovate's own fill numbers,
    which belong to one real account: they are the same fills whatever the account box says."""

    def performance(self, account_id: int):
        return ti.preview(ti.read_table(SAMPLE_DIR / "tradovate_performance.csv"), "tradovate_performance", self.db,
                          pc_offset=PC_OFFSET, account_ids={"": account_id})

    def assertAllThere(self, pv, trade_ids=None):
        closed = [c for c in pv.candidates if c.status != ti.OPEN]
        self.assertEqual(len(closed), 8)
        self.assertEqual([(c.status, c.certain, c.include) for c in closed], [(ti.DUPLICATE, True, False)] * 8)
        self.assertTrue(all("has these exact fills" in c.reason for c in closed), [c.reason for c in closed])
        if trade_ids is not None:
            self.assertEqual([c.duplicate_of for c in closed], trade_ids)
        self.assertIn("0 new  ·  8 already in your journal", pv.summary())

    def test_23_the_performance_report_again_with_the_box_on_another_account(self):
        """Was a bug: "8 new", all ticked, and Import saved them a second time under "@account" keys."""
        first = ti.save(self.db, self.performance(self.j.acc25).candidates, {"": self.j.acc25})
        self.assertEqual((len(first.trade_ids), first.failed), (8, []))
        pv = self.performance(self.j.acc50)
        self.assertAllThere(pv, first.trade_ids)
        self.assertEqual(ti.save(self.db, pv.candidates, {"": self.j.acc50}).trade_ids, [])
        self.assertEqual(self.j.count(), 5 + 8)

    def test_23_the_performance_report_after_the_fills_report_with_the_box_on_another_account(self):
        self.import_file("tradovate_fills.csv")
        before = self.j.count()
        for account_id in (self.j.acc25, self.j.acc50):
            pv = self.performance(account_id)
            self.assertAllThere(pv)
            self.assertEqual(ti.save(self.db, pv.candidates, {"": account_id}).trade_ids, [])
        self.assertEqual(self.j.count(), before)

    def test_23_one_ticked_all_the_same_keeps_tradovates_own_keys(self):
        first = ti.save(self.db, self.performance(self.j.acc25).candidates, {"": self.j.acc25})
        fills = self.j.count("trade_fills")
        pv = self.performance(self.j.acc50)
        pv.candidates[0].include = True   # "import it anyway? You'd have it twice": yes
        saved = ti.save(self.db, pv.candidates, {"": self.j.acc50})
        self.assertEqual((len(saved.trade_ids), saved.failed), (1, []))
        self.assertEqual(self.j.count("trade_fills"), fills, "the fills stay on the trade that has them")
        keys = [f["fill_key"] for t in first.trade_ids for f in self.db.trade_fills(t)]
        self.assertTrue(keys and all("@account:" not in k for k in keys))
        self.assertEqual(self.db.conn.execute("SELECT COUNT(*) FROM trade_fills WHERE fill_key LIKE '%@account:%'")
                         .fetchone()[0], 0)


# ---- (24) the file's time zone is only assumed ------------------------------------------------------------------

class GuessedZone(DbCase):
    """A generic file that doesn't say which clock it is on, holding a trade the journal already has: written in
    New York time (18:00 on 2 Dec) it is the journal's trade of 10:00 on 3 Dec, Sydney time."""
    ROW = "A,MNQZ6,Long,1,25600,25610,2026-12-02 18:00:00,2026-12-02 18:20:00\n"

    def setUp(self):
        super().setUp()
        self.mine = self.db.save_trade(Trade(account_id=self.j.acc25, trade_date="2026-12-03", trade_time="10:00",
                                             symbol=MNQ_NAME, strategy="Pullback", outcome="win", amount=20.0,
                                             entry_price=25600.0, contracts=1.0))

    def file(self, zone=None, account_id=None, row=None):
        mapping = copy.deepcopy(HAND_TRADES_MAPPING)
        mapping["zone"] = ""
        table = ti.read_table(HAND_TRADES_HEAD + (row or self.ROW), name="trades.csv")
        return ti.preview(table, "generic", self.db, zone=zone, mapping=mapping, pc_offset=PC_OFFSET,
                          account_ids={"A": account_id or self.j.acc25})

    def test_24_sixteen_hours_from_a_journal_trade_is_flagged(self):
        pv = self.file()
        self.assertTrue(pv.parsed.zone.assumed)
        c = pv.candidates[0]
        self.assertEqual((c.status, c.certain, c.include, c.duplicate_of), (ti.DUPLICATE, False, False, self.mine))
        self.assertEqual(c.reason, "looks like the trade of 3 Dec 2026, 10:00 am already in your journal, but about 16 "
                                   "hours apart: check the “Times in the file” box")
        self.assertIn("1 look like duplicates", pv.summary())
        self.assertEqual(ti.save(self.db, pv.candidates, {"A": self.j.acc25}).trade_ids, [])

    def test_24_with_the_right_zone_chosen_it_is_the_very_trade(self):
        c = self.file(zone=ti.Zone("America/New_York")).candidates[0]
        self.assertEqual((c.trade_date, c.trade_time), ("2026-12-03", "10:00"))
        self.assertEqual((c.status, c.certain, c.duplicate_of), (ti.DUPLICATE, True, self.mine))
        self.assertIn("the same time, size and entry price", c.reason)

    def test_24_a_zone_that_was_chosen_is_not_second_guessed(self):
        c = self.file(zone=ti.Zone("Europe/London")).candidates[0]   # 5:00 am on 3 Dec in Sydney: five hours away
        self.assertEqual((c.status, c.include, c.duplicate_of), (ti.NEW, True, None), c.reason)

    def test_24_another_account_size_or_price_is_another_trade(self):
        for what, pv in (("account", self.file(account_id=self.j.acc50)),
                         ("size", self.file(row=self.ROW.replace("Long,1,", "Long,2,"))),
                         ("price", self.file(row=self.ROW.replace("25600,", "25600.25,"))),
                         ("a quarter of an hour", self.file(row=self.ROW.replace("18:00:00", "18:15:00")))):
            with self.subTest(different=what):
                c = pv.candidates[0]
                self.assertEqual((c.status, c.include, c.duplicate_of), (ti.NEW, True, None), c.reason)

    def test_24_the_deepcharts_file_on_its_assumed_clock_flags_none_of_its_own_trades_wrongly(self):
        # the Tradovate fills are in the journal; DeepCharts' eight trades are those trades, minute for minute
        self.import_file()
        pv = ti.preview(ti.read_table(SAMPLE_DIR / "deepcharts.csv"), "deepcharts", self.db,
                        account_ids=self.j.account_ids)
        self.assertTrue(pv.parsed.zone.assumed)
        closed = [c for c in pv.candidates if c.status != ti.OPEN]
        self.assertEqual(len(closed), 8)
        self.assertTrue(all(c.status == ti.DUPLICATE for c in closed), [c.reason for c in closed])
        self.assertFalse([c.reason for c in closed if "apart" in c.reason])


if __name__ == "__main__":
    unittest.main()
