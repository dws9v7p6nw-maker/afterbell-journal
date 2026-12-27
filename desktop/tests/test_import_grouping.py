"""CSV import, the pure logic: fills -> trades (build), P/L, "already in the journal?" (mark_duplicates), summary.

Everything here is made by hand (Fill / Parsed / Pair / db.Trade objects): no CSV file is read and no database is
opened. Expected values come from the spec and from arithmetic written out beside each test, not from what the
code returns.

    .venv\\Scripts\\python.exe -I -B -X utf8 -m unittest discover -s tests -p "test_import_grouping.py" -v
"""
from __future__ import annotations

import atexit
import inspect
import os
import random
import re
import shutil
import sys
import tempfile
import unittest
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

CODE = Path(__file__).resolve().parents[1]
TESTS = Path(__file__).resolve().parent

# ---- never the live journal: a throw-away data folder, set before any app module is imported -----------------
TMP = Path(tempfile.mkdtemp(prefix="tj-import-grouping-")).resolve()
atexit.register(shutil.rmtree, TMP, ignore_errors=True)
_CONFIG_WAS_LOADED = "config" in sys.modules      # another test file in the same run got there first
if not _CONFIG_WAS_LOADED:
    os.environ["AFTERBELL_JOURNAL_DIR"] = str(TMP)
for _p in (str(TESTS), str(CODE)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import config  # noqa: E402
import trader  # noqa: E402, F401

_DATA = Path(config.DATA_DIR).resolve()
_SYSTEM_TEMP = Path(tempfile.gettempdir()).resolve()
if _CONFIG_WAS_LOADED:   # config is only imported once per run: then it must already point at a temp folder
    assert _DATA.is_relative_to(_SYSTEM_TEMP), f"config.DATA_DIR is not a temp folder: {_DATA}"
else:
    assert _DATA == TMP or _DATA.is_relative_to(TMP), f"config.DATA_DIR is not inside {TMP}: {_DATA}"
assert "TradingJournal" not in _DATA.parts, f"refusing to run against {_DATA}"

import db  # noqa: E402
import trade_import as ti  # noqa: E402
from fill_review import symbol_root  # noqa: E402
from make_samples import A1, A2, EXPECTED, FILLS, PC_OFFSET, POINT, fifo_pairs  # noqa: E402

NEW, DUPLICATE, OPEN, DOUBT = ti.NEW, ti.DUPLICATE, ti.OPEN, ti.DOUBT


# ---- helpers ---------------------------------------------------------------------------------------------------

def T(text: str) -> datetime:
    """'10:05:00' -> that time on 1 Dec 2026; a full 'YYYY-MM-DD HH:MM:SS' is taken as written."""
    return datetime.fromisoformat(text if len(text) > 8 else f"2026-12-01 {text}")


_n = 0


def F(symbol: str, side: str, qty: float, price: float, when, *, seq: float | None = None, key: str | None = None,
      order_id: str = "", account: str = "", has_time: bool = True, line: int | None = None) -> ti.Fill:
    """One fill, the way the parsers make them (root from the contract; seq = the order they were written in)."""
    global _n
    _n += 1
    at = T(when) if isinstance(when, str) else when
    return ti.Fill(symbol=symbol, root=symbol_root(symbol), side=side, qty=qty, price=price, at=at,
                   key=key if key is not None else f"k{_n}", order_id=order_id, account=account,
                   line=_n if line is None else line, seq=float(_n if seq is None else seq), has_time=has_time)


def parsed(fills, pairs=(), rows: int | None = None, problems=()) -> ti.Parsed:
    fills = list(fills)
    return ti.Parsed("generic", fills=fills, pairs=list(pairs), problems=list(problems),
                     rows=len(fills) if rows is None else rows)


def B(*fills, pairs=()) -> list[ti.Candidate]:
    return ti.build(parsed(fills, pairs))


def R(opening: ti.Fill, closing: ti.Fill, pnl: float | None, qty: float | None = None, line: int = 0) -> ti.Pair:
    """One row of a paired report: this opening fill matched with this closing fill (the whole of the smaller one
    unless `qty` says less). It names its two fills by their keys, as every parser's rows do."""
    return ti.Pair(opening.account, opening.symbol, min(opening.qty, closing.qty) if qty is None else qty,
                   pnl, (opening.key, closing.key), line)


def round_trip(symbol: str, side: str, qty: float, entry: float, exit_: float, opened: str, closed: str,
               **kw) -> list[ti.Fill]:
    """The two fills of a trade opened with `side` and closed in one go."""
    other = "sell" if side == "buy" else "buy"
    return [F(symbol, side, qty, entry, opened, **kw), F(symbol, other, qty, exit_, closed, **kw)]


def J(trade_id: int, day: str, time: str, symbol: str, entry: float | None = None,
      contracts: float | None = None, account_id: int | None = None) -> db.Trade:
    """A trade already in the journal."""
    return db.Trade(id=trade_id, trade_date=day, trade_time=time, symbol=symbol, entry_price=entry,
                    contracts=contracts, account_id=account_id)


def brief(c: ti.Candidate) -> tuple:
    return (c.account, c.symbol, c.direction, c.contracts, c.entry_price, c.exit_price, c.status,
            [(f.key, f.qty, f.price) for f in c.entries], [(f.key, f.qty, f.price) for f in c.exits])


class Case(unittest.TestCase):
    def one(self, cands: list[ti.Candidate]) -> ti.Candidate:
        self.assertEqual(len(cands), 1, [brief(c) for c in cands])
        return cands[0]

    def assertMoney(self, got, want):
        self.assertIsNotNone(got)
        self.assertAlmostEqual(got, want, places=6)
        self.assertEqual(round(got, 2), got, "a P/L must be rounded to cents")


# ---- the environment itself ------------------------------------------------------------------------------------

class TestSafety(Case):
    def test_data_folder_is_a_temp_folder(self):
        self.assertTrue(Path(config.DATA_DIR).resolve().is_relative_to(_SYSTEM_TEMP))
        self.assertNotIn("TradingJournal", Path(config.DATA_DIR).resolve().parts)

    def test_point_values_are_the_exchange_ones(self):
        # dollars for a 1.00 move of one contract: micro gold 10 oz, gold 100 oz, MNQ $2, NQ $20, MES $5, ES $50
        want = {"MGC": 10, "GC": 100, "MNQ": 2, "NQ": 20, "MES": 5, "ES": 50}
        for root, value in want.items():
            self.assertAlmostEqual(config.FILL_POINT_VALUES[root], value, places=6, msg=root)
        for root, value in POINT.items():   # and the ones the sample files were written with
            self.assertAlmostEqual(config.FILL_POINT_VALUES[root], value, places=6, msg=root)


# ---- build(): the plain cases ------------------------------------------------------------------------------------

class TestBuildBasics(Case):
    def test_no_fills_no_trades(self):
        self.assertEqual(ti.build(parsed([])), [])

    def test_one_fill_in_one_out_long(self):
        c = self.one(B(F("MNQZ6", "buy", 2, 25600.00, "01:35:10", line=2),
                       F("MNQZ6", "sell", 2, 25630.50, "01:52:40", line=5)))
        self.assertEqual((c.account, c.symbol, c.root, c.direction), ("", "MNQZ6", "MNQ", "long"))
        self.assertEqual(c.contracts, 2)
        self.assertEqual(c.traded, 2)
        self.assertEqual(c.entry_price, 25600.0)
        self.assertEqual(c.exit_price, 25630.5)
        self.assertEqual((c.status, c.include, c.duplicate_of, c.certain), (NEW, True, None, False))
        self.assertEqual((c.trade_date, c.trade_time, c.exit_time, c.days_later), ("2026-12-01", "01:35", "01:52", 0))
        self.assertEqual((len(c.entries), len(c.exits)), (1, 1))
        self.assertEqual(c.entries[0].side, "buy")
        self.assertEqual(c.exits[0].side, "sell")
        self.assertEqual(c.lines, [2, 5])
        self.assertMoney(c.price_pnl, 122.0)     # 30.5 points x 2 contracts x $2
        self.assertEqual(c.result, "win")

    def test_one_fill_in_one_out_short(self):
        c = self.one(B(F("MGCG7", "sell", 3, 3650.0, "10:05:00"), F("MGCG7", "buy", 3, 3654.2, "10:20:30")))
        self.assertEqual((c.symbol, c.root, c.direction, c.contracts), ("MGCG7", "MGC", "short", 3))
        self.assertEqual(c.entries[0].side, "sell")
        self.assertEqual(c.exits[0].side, "buy")
        self.assertEqual(c.entry_price, 3650.0)
        self.assertEqual(c.exit_price, 3654.2)
        self.assertMoney(c.price_pnl, -126.0)    # short, 4.2 against x 3 x $10
        self.assertEqual(c.result, "loss")

    def test_entry_filled_in_two_parts(self):
        c = self.one(B(F("MNQZ6", "buy", 1, 25700.25, "01:31:02"), F("MNQZ6", "buy", 2, 25700.50, "01:31:03"),
                       F("MNQZ6", "sell", 3, 25712.00, "01:40:00")))
        self.assertEqual(c.contracts, 3)
        self.assertEqual(c.traded, 3)
        self.assertEqual((len(c.entries), len(c.exits)), (2, 1))
        self.assertAlmostEqual(c.entry_price, (25700.25 + 2 * 25700.50) / 3, delta=0.00006)   # 25700.41666...
        self.assertEqual(c.exit_price, 25712.0)
        self.assertMoney(c.price_pnl, 69.5)      # (3 x 25712 - 25700.25 - 2 x 25700.50) x $2 = 34.75 x 2
        self.assertEqual((c.trade_time, c.exit_time), ("01:31", "01:40"))

    def test_exit_filled_in_two_parts(self):
        c = self.one(B(F("MESZ6", "buy", 3, 6000.00, "10:00:00"), F("MESZ6", "sell", 1, 6002.00, "10:05:00"),
                       F("MESZ6", "sell", 2, 6001.25, "10:09:00")))
        self.assertEqual((c.direction, c.contracts, c.traded), ("long", 3, 3))
        self.assertEqual(c.entry_price, 6000.0)
        self.assertAlmostEqual(c.exit_price, 6001.5, places=6)   # (6002 + 2 x 6001.25) / 3
        self.assertMoney(c.price_pnl, 22.5)      # (18004.5 - 18000) x $5
        self.assertEqual((c.trade_time, c.exit_time), ("10:00", "10:09"))

    def test_scaling_in_and_out_long(self):
        # position: 2, 4, 2, 3, 0 -> the biggest was 4, although 5 were bought
        fills = [F("MGCG7", "buy", 2, 3660.0, "02:00:00"), F("MGCG7", "buy", 2, 3657.0, "02:05:00"),
                 F("MGCG7", "sell", 2, 3662.0, "02:10:00"), F("MGCG7", "buy", 1, 3659.0, "02:12:00"),
                 F("MGCG7", "sell", 3, 3665.0, "02:30:00")]
        c = self.one(B(*fills))
        self.assertEqual(c.direction, "long")
        self.assertEqual(c.contracts, 4, "contracts must be the biggest position, not everything bought")
        self.assertEqual(c.traded, 5)
        self.assertEqual((len(c.entries), len(c.exits)), (3, 2))
        self.assertAlmostEqual(c.entry_price, 3658.6, places=6)   # (7320 + 7314 + 3659) / 5 = 18293 / 5
        self.assertAlmostEqual(c.exit_price, 3663.8, places=6)    # (7324 + 10995) / 5 = 18319 / 5
        self.assertMoney(c.price_pnl, 260.0)     # (18319 - 18293) x $10, NOT (3663.8 - 3658.6) x 4 x 10 = 208
        self.assertEqual((c.trade_time, c.exit_time), ("02:00", "02:30"))
        self.assertEqual(c.status, NEW)

    def test_scaling_in_and_out_short(self):
        # position: -1, -3, -2, -3, 0 -> the biggest was 3, although 4 were sold to open
        c = self.one(B(F("MNQZ6", "sell", 1, 25800.0, "10:00:00"), F("MNQZ6", "sell", 2, 25810.0, "10:01:00"),
                       F("MNQZ6", "buy", 1, 25790.0, "10:02:00"), F("MNQZ6", "sell", 1, 25820.0, "10:03:00"),
                       F("MNQZ6", "buy", 3, 25780.0, "10:04:00")))
        self.assertEqual((c.direction, c.contracts, c.traded), ("short", 3, 4))
        self.assertAlmostEqual(c.entry_price, 25810.0, places=6)   # (25800 + 51620 + 25820) / 4 = 103240 / 4
        self.assertAlmostEqual(c.exit_price, 25782.5, places=6)    # (25790 + 77340) / 4 = 103130 / 4
        self.assertMoney(c.price_pnl, 220.0)     # (103240 - 103130) x $2, NOT 27.5 x 3 x 2 = 165
        self.assertEqual(c.result, "win")

    def test_biggest_position_can_come_after_a_scale_out(self):
        # position: 3, 1, 5, 0
        c = self.one(B(F("MNQZ6", "buy", 3, 25000.0, "10:00:00"), F("MNQZ6", "sell", 2, 25001.0, "10:01:00"),
                       F("MNQZ6", "buy", 4, 25002.0, "10:02:00"), F("MNQZ6", "sell", 5, 25003.0, "10:03:00")))
        self.assertEqual((c.contracts, c.traded), (5, 7))
        # sold 2 x 25001 + 5 x 25003 = 175017; bought 3 x 25000 + 4 x 25002 = 175008; 9 points x $2
        self.assertMoney(c.price_pnl, 18.0)

    def test_the_order_of_the_rows_in_the_file_does_not_matter(self):
        def fills():
            return [F("MGCG7", "buy", 2, 3660.0, "02:00:00", seq=1, key="a"),
                    F("MGCG7", "buy", 2, 3657.0, "02:05:00", seq=2, key="b"),
                    F("MGCG7", "sell", 2, 3662.0, "02:10:00", seq=3, key="c"),
                    F("MGCG7", "buy", 1, 3659.0, "02:12:00", seq=4, key="d"),
                    F("MGCG7", "sell", 3, 3665.0, "02:30:00", seq=5, key="e")]
        forward = [brief(c) for c in B(*fills())]
        backward = [brief(c) for c in B(*reversed(fills()))]
        jumbled = fills()
        random.Random(3).shuffle(jumbled)
        self.assertEqual(forward, backward)
        self.assertEqual(forward, [brief(c) for c in B(*jumbled)])
        self.assertEqual(len(forward), 1)

    def test_building_twice_gives_the_same_and_changes_no_fill(self):
        fills = [F("MNQZ6", "buy", 2, 25900.0, "01:30:00", key="a"), F("MNQZ6", "sell", 4, 25910.0, "01:40:00", key="b"),
                 F("MNQZ6", "buy", 2, 25895.0, "01:55:00", key="c")]
        p = parsed(fills)
        first = [brief(c) for c in ti.build(p)]
        second = [brief(c) for c in ti.build(p)]
        self.assertEqual(first, second)
        self.assertEqual([(f.key, f.qty) for f in fills], [("a", 2), ("b", 4), ("c", 2)])


# ---- build(): a fill that closes one position and opens the next ----------------------------------------------------

class TestReversal(Case):
    def test_reversal_is_split_into_two_trades(self):
        cands = B(F("MNQZ6", "buy", 2, 25900.0, "01:30:00", key="in"),
                  F("MNQZ6", "sell", 4, 25910.0, "01:40:00", key="flip", order_id="77", line=9),
                  F("MNQZ6", "buy", 2, 25895.0, "01:55:00", key="out"))
        self.assertEqual(len(cands), 2, [brief(c) for c in cands])
        first, second = cands
        self.assertEqual((first.direction, first.contracts, first.status), ("long", 2, NEW))
        self.assertEqual((second.direction, second.contracts, second.status), ("short", 2, NEW))
        self.assertEqual([(f.key, f.qty, f.price) for f in first.entries], [("in", 2, 25900.0)])
        self.assertEqual([(f.key, f.qty, f.price) for f in first.exits], [("flip/close", 2, 25910.0)])
        self.assertEqual([(f.key, f.qty, f.price) for f in second.entries], [("flip/open", 2, 25910.0)])
        self.assertEqual([(f.key, f.qty, f.price) for f in second.exits], [("out", 2, 25895.0)])
        for part in (first.exits[0], second.entries[0]):   # both halves are still that one sell
            self.assertEqual((part.side, part.order_id, part.line, part.at), ("sell", "77", 9, T("01:40:00")))
        self.assertEqual((first.entry_price, first.exit_price), (25900.0, 25910.0))
        self.assertEqual((second.entry_price, second.exit_price), (25910.0, 25895.0))
        self.assertMoney(first.price_pnl, 40.0)    # 10 points x 2 x $2
        self.assertMoney(second.price_pnl, 60.0)   # 15 points x 2 x $2
        self.assertEqual((first.trade_time, first.exit_time), ("01:30", "01:40"))
        self.assertEqual((second.trade_time, second.exit_time), ("01:40", "01:55"))

    def test_uneven_reversal(self):
        first, second = B(F("MNQZ6", "buy", 3, 25000.0, "10:00:00", key="a"),
                          F("MNQZ6", "sell", 5, 25004.0, "10:05:00", key="b"),
                          F("MNQZ6", "buy", 2, 25001.0, "10:09:00", key="c"))
        self.assertEqual((first.direction, first.contracts), ("long", 3))
        self.assertEqual((second.direction, second.contracts), ("short", 2))
        self.assertEqual([(f.key, f.qty) for f in first.exits], [("b/close", 3)])
        self.assertEqual([(f.key, f.qty) for f in second.entries], [("b/open", 2)])
        self.assertMoney(first.price_pnl, 24.0)    # 4 x 3 x $2
        self.assertMoney(second.price_pnl, 12.0)   # 3 x 2 x $2
        self.assertEqual((first.status, second.status), (NEW, NEW))

    def test_reversal_whose_second_half_is_never_closed(self):
        first, second = B(F("MNQZ6", "buy", 1, 25000.0, "10:00:00", key="a"),
                          F("MNQZ6", "sell", 3, 25004.0, "10:05:00", key="b"))
        self.assertEqual((first.status, first.include, first.contracts), (NEW, True, 1))
        self.assertEqual((second.status, second.include, second.direction, second.contracts), (OPEN, False, "short", 2))
        self.assertEqual([(f.key, f.qty) for f in second.entries], [("b/open", 2)])
        self.assertEqual(second.exits, [])

    def test_reversing_again_and_again(self):
        cands = B(F("MNQZ6", "buy", 1, 25100.0, "10:00:00", key="A"), F("MNQZ6", "sell", 2, 25101.0, "10:01:00", key="B"),
                  F("MNQZ6", "buy", 2, 25099.0, "10:02:00", key="C"), F("MNQZ6", "sell", 2, 25102.0, "10:03:00", key="D"),
                  F("MNQZ6", "buy", 1, 25100.0, "10:04:00", key="E"))
        self.assertEqual([c.direction for c in cands], ["long", "short", "long", "short"])
        self.assertEqual([c.contracts for c in cands], [1, 1, 1, 1])
        self.assertEqual([[f.key for f in c.entries] + [f.key for f in c.exits] for c in cands],
                         [["A", "B/close"], ["B/open", "C/close"], ["C/open", "D/close"], ["D/open", "E"]])
        # +1, +2, +3, +2 points, one contract each, $2 a point
        self.assertEqual([c.price_pnl for c in cands], [2.0, 4.0, 6.0, 4.0])
        self.assertTrue(all(c.status == NEW for c in cands))

    def test_an_exact_close_is_not_a_reversal(self):
        c = self.one(B(F("MNQZ6", "buy", 2, 25000.0, "10:00:00", key="a"), F("MNQZ6", "sell", 2, 25001.0, "10:01:00", key="b")))
        self.assertEqual([f.key for f in c.exits], ["b"])

    def test_reversal_out_of_a_scaled_position(self):
        first, second = B(F("MNQZ6", "buy", 1, 25100.0, "10:00:00", key="a"), F("MNQZ6", "buy", 1, 25102.0, "10:01:00", key="b"),
                          F("MNQZ6", "sell", 3, 25104.0, "10:02:00", key="c"))
        self.assertEqual((first.direction, first.contracts, first.status), ("long", 2, NEW))
        self.assertAlmostEqual(first.entry_price, 25101.0, places=6)
        self.assertEqual(first.exit_price, 25104.0)
        self.assertMoney(first.price_pnl, 12.0)   # (2 x 25104 - 25100 - 25102) x $2
        self.assertEqual((second.direction, second.contracts, second.status), ("short", 1, OPEN))


# ---- build(): what is kept apart ----------------------------------------------------------------------------------

class TestKeptApart(Case):
    def test_several_symbols_interleaved(self):
        cands = B(F("MNQZ6", "buy", 1, 25000.0, "10:00:00"), F("MGCG7", "sell", 2, 3650.0, "10:05:00"),
                  F("ESZ6", "buy", 1, 6000.0, "10:10:00"), F("MGCG7", "buy", 2, 3645.0, "10:15:00"),
                  F("MNQZ6", "sell", 1, 25010.0, "10:20:00"), F("ESZ6", "sell", 1, 5998.0, "10:30:00"))
        self.assertEqual([(c.symbol, c.direction, c.contracts, c.status) for c in cands],
                         [("MNQZ6", "long", 1, NEW), ("MGCG7", "short", 2, NEW), ("ESZ6", "long", 1, NEW)])
        self.assertEqual([c.price_pnl for c in cands], [20.0, 100.0, -100.0])
        self.assertEqual([(c.trade_time, c.exit_time) for c in cands],
                         [("10:00", "10:20"), ("10:05", "10:15"), ("10:10", "10:30")])

    def test_same_root_on_two_contract_months(self):
        cands = B(F("MGCZ6", "buy", 1, 3600.0, "10:00:00"), F("MGCG7", "buy", 1, 3630.0, "10:01:00"),
                  F("MGCZ6", "sell", 1, 3605.0, "10:10:00"), F("MGCG7", "sell", 1, 3628.0, "10:11:00"))
        self.assertEqual([(c.symbol, c.root, c.contracts, c.status) for c in cands],
                         [("MGCZ6", "MGC", 1, NEW), ("MGCG7", "MGC", 1, NEW)])
        self.assertEqual([(c.entry_price, c.exit_price) for c in cands], [(3600.0, 3605.0), (3630.0, 3628.0)])
        self.assertEqual([c.price_pnl for c in cands], [50.0, -20.0])

    def test_a_buy_in_one_month_does_not_close_a_short_in_another(self):
        cands = B(F("MGCZ6", "sell", 1, 3600.0, "10:00:00"), F("MGCG7", "buy", 1, 3630.0, "10:00:00"))
        self.assertEqual(sorted((c.symbol, c.direction, c.status) for c in cands),
                         [("MGCG7", "long", OPEN), ("MGCZ6", "short", OPEN)])

    def test_two_accounts(self):
        cands = B(F("MNQZ6", "buy", 1, 25600.0, "10:00:00", account="A"),
                  F("MNQZ6", "sell", 1, 25601.0, "10:01:00", account="B"),
                  F("MNQZ6", "sell", 1, 25610.0, "10:05:00", account="A"),
                  F("MNQZ6", "buy", 1, 25595.0, "10:06:00", account="B"))
        self.assertEqual([(c.account, c.direction, c.entry_price, c.exit_price, c.status) for c in cands],
                         [("A", "long", 25600.0, 25610.0, NEW), ("B", "short", 25601.0, 25595.0, NEW)])
        self.assertEqual([c.price_pnl for c in cands], [20.0, 12.0])

    def test_same_trade_on_two_accounts_at_the_same_second(self):
        cands = B(*round_trip("MNQZ6", "buy", 1, 25600.0, 25610.0, "10:00:00", "10:05:00", account="A"),
                  *round_trip("MNQZ6", "buy", 1, 25600.0, 25610.0, "10:00:00", "10:05:00", account="B"))
        self.assertEqual([(c.account, c.contracts, c.status) for c in cands], [("A", 1, NEW), ("B", 1, NEW)])


# ---- build(): order ---------------------------------------------------------------------------------------------

class TestOrdering(Case):
    def test_fills_in_the_same_second_go_by_seq(self):
        base = 700000000101.0   # fill ids, as Tradovate numbers them
        at = "10:00:00"
        fills = [F("MNQZ6", "sell", 1, 25110.0, at, seq=base + 21, key="s4"),
                 F("MNQZ6", "sell", 2, 25105.0, at, seq=base + 14, key="s3"),
                 F("MNQZ6", "buy", 1, 25108.0, at, seq=base + 28, key="s5"),
                 F("MNQZ6", "buy", 1, 25100.0, at, seq=base, key="s1"),
                 F("MNQZ6", "buy", 1, 25102.0, at, seq=base + 7, key="s2")]
        cands = B(*fills)
        self.assertEqual(len(cands), 2, [brief(c) for c in cands])
        long, short = cands
        self.assertEqual((long.direction, long.contracts, [f.key for f in long.entries], [f.key for f in long.exits]),
                         ("long", 2, ["s1", "s2"], ["s3"]))
        self.assertEqual((short.direction, short.contracts, [f.key for f in short.entries],
                          [f.key for f in short.exits]), ("short", 1, ["s4"], ["s5"]))
        self.assertMoney(long.price_pnl, 16.0)    # (2 x 25105 - 25100 - 25102) x $2
        self.assertMoney(short.price_pnl, 4.0)    # 2 points x $2

    def test_time_comes_before_seq(self):
        c = self.one(B(F("MNQZ6", "sell", 1, 25010.0, "10:05:00", seq=1), F("MNQZ6", "buy", 1, 25000.0, "10:00:00", seq=9)))
        self.assertEqual((c.direction, c.entry_price, c.exit_price), ("long", 25000.0, 25010.0))

    def test_trades_come_back_oldest_first(self):
        cands = B(*round_trip("MGCG7", "buy", 1, 3650.0, 3651.0, "12:00:00", "12:10:00"),
                  *round_trip("MNQZ6", "buy", 1, 25000.0, 25001.0, "09:00:00", "09:10:00", account="B"),
                  *round_trip("MNQZ6", "sell", 1, 25000.0, 25001.0, "11:00:00", "11:10:00"),
                  *round_trip("MNQZ6", "buy", 1, 25000.0, 25001.0, "10:00:00", "10:10:00"))
        self.assertEqual([c.trade_time for c in cands], ["09:00", "10:00", "11:00", "12:00"])

    def test_fills_of_a_trade_are_listed_in_the_order_they_happened(self):
        c = self.one(B(F("MGCG7", "sell", 3, 3665.0, "02:30:00", key="e"), F("MGCG7", "buy", 1, 3659.0, "02:12:00", key="d"),
                       F("MGCG7", "sell", 2, 3662.0, "02:10:00", key="c"), F("MGCG7", "buy", 2, 3657.0, "02:05:00", key="b"),
                       F("MGCG7", "buy", 2, 3660.0, "02:00:00", key="a")))
        self.assertEqual([f.key for f in c.fills], ["a", "b", "c", "d", "e"])
        self.assertEqual([f.key for f in c.entries], ["a", "b", "d"])
        self.assertEqual([f.key for f in c.exits], ["c", "e"])


# ---- build(): still open at the end ---------------------------------------------------------------------------------

class Untouchable:
    """Stands in for the database: anything that reaches for it fails the test."""

    def __getattr__(self, name):
        raise AssertionError(f"the database was used ({name})")


class TestStillOpen(Case):
    def test_a_buy_with_no_exit(self):
        c = self.one(B(F("MGCG7", "buy", 1, 3680.0, "12:00:00")))
        self.assertEqual((c.status, c.include, c.direction, c.contracts), (OPEN, False, "long", 1))
        self.assertTrue(c.reason)
        self.assertEqual(c.exits, [])
        self.assertIsNone(c.exit_at)
        self.assertIsNone(c.price_pnl)
        self.assertIsNone(c.pnl)
        self.assertEqual(c.exit_time, "")
        self.assertEqual(c.days_later, 0)
        self.assertEqual((c.trade_date, c.trade_time), ("2026-12-01", "12:00"))

    def test_partly_closed_is_still_open(self):
        c = self.one(B(F("MNQZ6", "buy", 2, 25000.0, "10:00:00"), F("MNQZ6", "sell", 1, 25010.0, "10:05:00")))
        self.assertEqual((c.status, c.include, c.contracts), (OPEN, False, 2))
        self.assertIsNone(c.price_pnl, "no P/L for a position that isn't closed")

    def test_closed_trades_before_it_are_fine(self):
        cands = B(*round_trip("MNQZ6", "buy", 1, 25000.0, 25010.0, "10:00:00", "10:05:00"),
                  *round_trip("MNQZ6", "sell", 1, 25020.0, 25010.0, "10:10:00", "10:15:00"),
                  F("MNQZ6", "buy", 1, 25030.0, "10:20:00"),
                  *round_trip("MGCG7", "buy", 1, 3650.0, 3651.0, "10:30:00", "10:40:00"))
        self.assertEqual([(c.symbol, c.status, c.include) for c in cands],
                         [("MNQZ6", NEW, True), ("MNQZ6", NEW, True), ("MNQZ6", OPEN, False), ("MGCG7", NEW, True)])

    def test_an_open_position_is_never_saved_even_if_ticked(self):
        c = self.one(B(F("MNQZ6", "buy", 2, 25000.0, "10:00:00"), F("MNQZ6", "sell", 1, 25010.0, "10:05:00")))
        c.include = True   # as if its box had been ticked
        saved = ti.save(Untouchable(), [c], backup=False)
        self.assertEqual((saved.trade_ids, saved.failed), ([], []))

    def test_nothing_ticked_nothing_saved(self):
        cands = B(*round_trip("MNQZ6", "buy", 1, 25000.0, 25010.0, "10:00:00", "10:05:00"))
        cands[0].include = False
        saved = ti.save(Untouchable(), cands, backup=False)
        self.assertEqual((saved.trade_ids, saved.failed, saved.backup), ([], [], None))


# ---- build(): sizes that aren't whole numbers ------------------------------------------------------------------------

class TestFractions(Case):
    def test_two_part_entry_closed_in_one(self):
        c = self.one(B(F("BTCUSDT", "buy", 0.1, 90000.0, "10:00:00"), F("BTCUSDT", "buy", 0.2, 90300.0, "10:01:00"),
                       F("BTCUSDT", "sell", 0.3, 90500.0, "10:02:00", key="x")))
        self.assertEqual((c.status, c.include, c.direction), (NEW, True, "long"))
        self.assertAlmostEqual(c.contracts, 0.3, places=9)
        self.assertEqual([f.key for f in c.exits], ["x"], "0.1 + 0.2 against 0.3 is a plain close, not a reversal")
        self.assertAlmostEqual(c.entry_price, 90200.0, places=4)   # (9000 + 18060) / 0.3
        self.assertEqual(c.exit_price, 90500.0)
        self.assertIsNone(c.price_pnl, "BTCUSDT has no dollars-per-point in the journal")
        self.assertEqual(c.result, "win")

    def test_one_entry_closed_in_two_parts(self):
        c = self.one(B(F("BTCUSDT", "buy", 0.3, 90000.0, "10:00:00"), F("BTCUSDT", "sell", 0.1, 90100.0, "10:01:00", key="x"),
                       F("BTCUSDT", "sell", 0.2, 90400.0, "10:02:00", key="y")))
        self.assertEqual((c.status, c.include), (NEW, True))
        self.assertAlmostEqual(c.contracts, 0.3, places=9)
        self.assertEqual([f.key for f in c.exits], ["x", "y"])
        self.assertAlmostEqual(c.exit_price, 90300.0, places=4)    # (9010 + 18080) / 0.3

    def test_ten_tenths_make_one(self):
        fills = [F("ETHUSDT", "buy", 0.1, 3000.0 + i, f"10:00:{i:02d}") for i in range(10)]
        c = self.one(B(*fills, F("ETHUSDT", "sell", 1.0, 3010.0, "10:05:00", key="x")))
        self.assertEqual(c.status, NEW)
        self.assertAlmostEqual(c.contracts, 1.0, places=9)
        self.assertEqual([f.key for f in c.exits], ["x"])
        self.assertAlmostEqual(c.entry_price, 3004.5, places=6)

    def test_fractional_weights(self):
        c = self.one(B(F("XYZ", "sell", 0.5, 100.0, "10:00:00"), F("XYZ", "sell", 1.5, 104.0, "10:01:00"),
                       F("XYZ", "buy", 2.0, 105.0, "10:02:00")))
        self.assertEqual((c.direction, c.status), ("short", NEW))
        self.assertAlmostEqual(c.contracts, 2.0, places=9)
        self.assertAlmostEqual(c.entry_price, 103.0, places=6)     # (50 + 156) / 2
        self.assertEqual(c.result, "loss")                         # short from 103, covered at 105

    def test_fractional_reversal(self):
        first, second = B(F("BTCUSDT", "buy", 0.5, 90000.0, "10:00:00", key="a"),
                          F("BTCUSDT", "sell", 1.25, 90100.0, "10:01:00", key="b"),
                          F("BTCUSDT", "buy", 0.75, 90050.0, "10:02:00", key="c"))
        self.assertEqual((first.direction, first.status), ("long", NEW))
        self.assertEqual((second.direction, second.status), ("short", NEW))
        self.assertAlmostEqual(first.contracts, 0.5, places=9)
        self.assertAlmostEqual(second.contracts, 0.75, places=9)
        self.assertEqual([f.key for f in first.exits], ["b/close"])
        self.assertEqual([f.key for f in second.entries], ["b/open"])
        self.assertAlmostEqual(first.exits[0].qty + second.entries[0].qty, 1.25, places=9)

    def test_fractional_size_on_a_known_contract(self):
        c = self.one(B(F("MGCG7", "buy", 0.5, 3650.0, "10:00:00"), F("MGCG7", "sell", 0.5, 3655.0, "10:05:00")))
        self.assertMoney(c.price_pnl, 25.0)   # 5 points x 0.5 x $10


# ---- build(): long files ---------------------------------------------------------------------------------------------

def reference(sequence):
    """A second, deliberately plain way to cut signed whole-number fills into flat-to-flat trades.
    sequence: (side, qty, price) oldest first -> (closed trades, the open one or None)."""
    done, cur = [], None
    for side, qty, price in sequence:
        left = qty if side == "buy" else -qty
        while left:
            if cur is None:
                cur = {"direction": "long" if left > 0 else "short", "pos": 0, "max": 0, "bought": 0.0, "sold": 0.0,
                       "opened": 0, "closed": 0}
            if cur["pos"] == 0 or (cur["pos"] > 0) == (left > 0):
                take = left
                cur["opened"] += abs(take)
            else:
                take = (1 if left > 0 else -1) * min(abs(left), abs(cur["pos"]))
                cur["closed"] += abs(take)
            cur["pos"] += take
            cur["max"] = max(cur["max"], abs(cur["pos"]))
            cur["bought" if take > 0 else "sold"] += abs(take) * price
            left -= take
            if cur["pos"] == 0:
                done.append(cur)
                cur = None
    return done, cur


class TestLongSequences(Case):
    def test_sixty_trades_one_after_another(self):
        fills = []
        start = T("10:00:00")
        for i in range(60):
            opened, closed = start + timedelta(minutes=2 * i), start + timedelta(minutes=2 * i + 1)
            if i % 2 == 0:   # long, +1 point
                fills += [F("MNQZ6", "buy", 1, 25000.0 + i, opened), F("MNQZ6", "sell", 1, 25001.0 + i, closed)]
            else:            # short, +0.5 point
                fills += [F("MNQZ6", "sell", 1, 25000.0 + i, opened), F("MNQZ6", "buy", 1, 24999.5 + i, closed)]
        cands = B(*fills)
        self.assertEqual(len(cands), 60)
        self.assertEqual([c.direction for c in cands], ["long", "short"] * 30)
        self.assertTrue(all(c.status == NEW and c.include and c.contracts == 1 for c in cands))
        self.assertEqual([c.price_pnl for c in cands], [2.0, 1.0] * 30)
        self.assertEqual([c.entry_at for c in cands], [start + timedelta(minutes=2 * i) for i in range(60)])

    def test_ladders_up_and_down_five_times(self):
        fills = []
        when = T("10:00:00")
        for cycle in range(5):
            base = 25000.0 + 100 * cycle
            for k in range(10):
                when += timedelta(seconds=7)
                fills.append(F("MNQZ6", "buy", 1, base + k, when))
            for k in range(10):
                when += timedelta(seconds=7)
                fills.append(F("MNQZ6", "sell", 1, base + k + 1, when))
        cands = B(*fills)
        self.assertEqual(len(cands), 5)
        for cycle, c in enumerate(cands):
            base = 25000.0 + 100 * cycle
            self.assertEqual((c.direction, c.contracts, c.traded, c.status), ("long", 10, 10, NEW))
            self.assertAlmostEqual(c.entry_price, base + 4.5, places=6)
            self.assertAlmostEqual(c.exit_price, base + 5.5, places=6)
            self.assertMoney(c.price_pnl, 20.0)   # every contract made 1 point; 10 x $2

    def test_a_random_walk_against_a_second_way_of_counting(self):
        # 600 fills that open, add, take some off, close and reverse at random (seeded, so always the same 600);
        # `held` only steers the dice so the position comes back to flat often. What must come out is counted
        # by reference() above, which shares nothing with build().
        rng = random.Random(20261202)
        sequence, fills = [], []
        when = T("2026-12-01 08:00:00")
        price, held, reversals, same_second = 25000.0, 0, 0, 0
        for i in range(600):
            pause = rng.choice([0, 0, 1, 5, 40, 300])
            same_second += pause == 0
            when += timedelta(seconds=pause)
            price += rng.choice([-2.0, -0.75, -0.25, 0.0, 0.25, 0.5, 1.5])
            dice = rng.random()
            if held == 0:
                side, qty = rng.choice(["buy", "sell"]), rng.choice([1, 1, 1, 2, 3, 5])
            elif dice < 0.35:    # add to it
                side, qty = ("buy" if held > 0 else "sell"), rng.choice([1, 1, 2, 3])
            elif dice < 0.60:    # take some (or all) of it off
                side, qty = ("sell" if held > 0 else "buy"), rng.randint(1, abs(held))
            elif dice < 0.85:    # close it
                side, qty = ("sell" if held > 0 else "buy"), abs(held)
            else:                # more than it holds: close and open the other way
                side, qty = ("sell" if held > 0 else "buy"), abs(held) + rng.choice([1, 2, 3])
                reversals += 1
            held += qty if side == "buy" else -qty
            sequence.append((side, qty, price))
            fills.append(F("MNQZ6", side, qty, price, when, seq=i))
        rng.shuffle(fills)   # the order in the file must not matter
        cands = B(*fills)
        done, still_open = reference(sequence)
        closed = [c for c in cands if c.status != OPEN]
        self.assertGreater(len(done), 100, "the made-up fills should return to flat many times")
        self.assertGreater(reversals, 20)
        self.assertGreater(same_second, 100)
        self.assertEqual(len(closed), len(done))
        self.assertEqual(len([c for c in cands if c.status == OPEN]), 0 if still_open is None else 1)
        for n, (c, want) in enumerate(zip(closed, done)):
            with self.subTest(trade=n):
                self.assertEqual(c.direction, want["direction"])
                self.assertEqual(c.contracts, want["max"])
                self.assertEqual(c.traded, want["opened"])
                self.assertEqual(sum(f.qty for f in c.exits), want["closed"])
                self.assertEqual(sum(f.qty for f in c.entries), sum(f.qty for f in c.exits))
                self.assertMoney(c.price_pnl, round((want["sold"] - want["bought"]) * 2.0, 2))
                paid, got = (("bought", "sold") if want["direction"] == "long" else ("sold", "bought"))
                # an average is kept to two more decimals than its fills' prices show (25000 and 25001 -> x.xx),
                # so it can be up to 0.005 away from the unrounded one
                self.assertAlmostEqual(c.entry_price, want[paid] / want["opened"], delta=0.00501)
                self.assertAlmostEqual(c.exit_price, want[got] / want["closed"], delta=0.00501)
                self.assertEqual((c.status, c.include), (NEW, True))
        if still_open is not None:
            last = [c for c in cands if c.status == OPEN][0]
            self.assertEqual((last.include, last.direction), (False, still_open["direction"]))
            self.assertEqual(last.contracts, still_open["max"])
            self.assertIs(last, cands[-1], "the open position is the newest thing in the file")
        # nothing lost, nothing counted twice
        self.assertEqual(sum(f.qty for c in cands for f in c.entries + c.exits), sum(q for _s, q, _p in sequence))


# ---- dates and times ---------------------------------------------------------------------------------------------------

class TestTimes(Case):
    def test_seconds_are_dropped_not_rounded(self):
        c = self.one(B(F("MNQZ6", "buy", 1, 25000.0, "01:35:59"), F("MNQZ6", "sell", 1, 25001.0, "01:52:59")))
        self.assertEqual((c.trade_time, c.exit_time), ("01:35", "01:52"))

    def test_first_entry_and_last_exit(self):
        c = self.one(B(F("MNQZ6", "buy", 1, 25000.0, "10:00:00"), F("MNQZ6", "buy", 1, 25001.0, "10:05:00"),
                       F("MNQZ6", "sell", 1, 25002.0, "10:10:00"), F("MNQZ6", "sell", 1, 25003.0, "10:30:00")))
        self.assertEqual((c.trade_date, c.trade_time, c.exit_time), ("2026-12-01", "10:00", "10:30"))
        self.assertEqual(c.entry_at, T("10:00:00"))
        self.assertEqual(c.exit_at, T("10:30:00"))

    def test_over_midnight(self):
        c = self.one(B(F("MGCG7", "buy", 1, 3670.0, "2026-12-02 23:50:00"),
                       F("MGCG7", "sell", 1, 3668.5, "2026-12-03 00:20:00")))
        self.assertEqual((c.trade_date, c.trade_time, c.exit_time, c.days_later), ("2026-12-02", "23:50", "00:20", 1))
        self.assertMoney(c.price_pnl, -15.0)

    def test_held_more_than_a_day(self):
        c = self.one(B(F("MGCG7", "buy", 1, 3670.0, "2026-12-01 10:00:00"),
                       F("MGCG7", "sell", 1, 3690.0, "2026-12-02 11:30:00")))    # 25.5 hours
        self.assertEqual((c.trade_date, c.trade_time, c.exit_time, c.days_later), ("2026-12-01", "10:00", "11:30", 1))
        c = self.one(B(F("MGCG7", "buy", 1, 3670.0, "2026-12-01 10:00:00"),
                       F("MGCG7", "sell", 1, 3690.0, "2026-12-03 09:15:00")))    # 47 hours, two dates later
        self.assertEqual((c.trade_date, c.trade_time, c.exit_time, c.days_later), ("2026-12-01", "10:00", "09:15", 2))
        self.assertEqual(c.status, NEW)

    def test_over_new_year(self):
        c = self.one(B(F("MGCG7", "sell", 1, 3670.0, "2026-12-31 23:59:30"),
                       F("MGCG7", "buy", 1, 3669.0, "2027-01-01 00:00:10")))
        self.assertEqual((c.trade_date, c.trade_time, c.exit_time, c.days_later), ("2026-12-31", "23:59", "00:00", 1))

    def test_scaled_trade_over_midnight_keeps_the_entry_date(self):
        c = self.one(B(F("MNQZ6", "buy", 1, 25000.0, "2026-12-02 23:58:00"),
                       F("MNQZ6", "buy", 1, 25002.0, "2026-12-03 00:01:00"),
                       F("MNQZ6", "sell", 2, 25004.0, "2026-12-03 00:03:00")))
        self.assertEqual((c.trade_date, c.trade_time, c.exit_time, c.days_later), ("2026-12-02", "23:58", "00:03", 1))

    def test_dates_without_times(self):
        c = self.one(B(F("MNQZ6", "buy", 2, 25600.0, "2026-12-01 00:00:00", has_time=False),
                       F("MNQZ6", "sell", 2, 25630.5, "2026-12-01 00:00:00", has_time=False)))
        self.assertEqual((c.status, c.include, c.direction, c.contracts), (NEW, True, "long", 2))
        self.assertEqual((c.trade_date, c.trade_time, c.exit_time, c.days_later), ("2026-12-01", "", "", 0))
        self.assertFalse(c.has_entry_time)
        self.assertMoney(c.price_pnl, 122.0)

    def test_dates_without_times_closed_another_day(self):
        c = self.one(B(F("MNQZ6", "sell", 1, 25600.0, "2026-12-01 00:00:00", has_time=False),
                       F("MNQZ6", "buy", 1, 25590.0, "2026-12-03 00:00:00", has_time=False)))
        self.assertEqual((c.trade_date, c.trade_time, c.exit_time, c.days_later), ("2026-12-01", "", "", 2))

    def test_two_dateless_trades_the_same_day_stay_two(self):
        cands = B(F("MNQZ6", "buy", 1, 25600.0, "2026-12-01 00:00:00", has_time=False, seq=0),
                  F("MNQZ6", "sell", 1, 25610.0, "2026-12-01 00:00:00", has_time=False, seq=1),
                  F("MNQZ6", "sell", 1, 25620.0, "2026-12-01 00:00:00", has_time=False, seq=2),
                  F("MNQZ6", "buy", 1, 25605.0, "2026-12-01 00:00:00", has_time=False, seq=3))
        self.assertEqual([(c.direction, c.entry_price, c.exit_price, c.trade_time) for c in cands],
                         [("long", 25600.0, 25610.0, ""), ("short", 25620.0, 25605.0, "")])

    def test_an_exit_without_a_time_has_no_exit_time(self):
        c = ti.Candidate("", "MNQZ6", "MNQ", "long",
                         [F("MNQZ6", "buy", 1, 25600.0, "2026-12-01 10:00:00")],
                         [F("MNQZ6", "sell", 1, 25610.0, "2026-12-02 00:00:00", has_time=False)], 1.0)
        self.assertEqual((c.trade_time, c.exit_time), ("10:00", ""))

    def test_an_entry_without_a_time_has_no_entry_time(self):
        c = ti.Candidate("", "MNQZ6", "MNQ", "long",
                         [F("MNQZ6", "buy", 1, 25600.0, "2026-12-01 00:00:00", has_time=False)],
                         [F("MNQZ6", "sell", 1, 25610.0, "2026-12-01 10:30:00")], 1.0)
        self.assertEqual(c.trade_time, "")
        self.assertEqual(c.trade_date, "2026-12-01")


# ---- P/L from the fills ---------------------------------------------------------------------------------------------------

class TestPricePnl(Case):
    def pnl(self, symbol, side, qty, entry, exit_):
        return self.one(B(*round_trip(symbol, side, qty, entry, exit_, "10:00:00", "10:30:00")))

    def test_mgc_is_ten_dollars_a_point(self):
        self.assertMoney(self.pnl("MGCG7", "buy", 1, 3670.0, 3668.5).price_pnl, -15.0)
        self.assertMoney(self.pnl("MGCG7", "buy", 3, 3650.0, 3654.2).price_pnl, 126.0)
        self.assertMoney(self.pnl("MGCG7", "sell", 3, 3650.0, 3654.2).price_pnl, -126.0)

    def test_mnq_is_two_dollars_a_point(self):
        self.assertMoney(self.pnl("MNQZ6", "buy", 2, 25600.0, 25630.5).price_pnl, 122.0)
        self.assertMoney(self.pnl("MNQZ6", "sell", 2, 25910.0, 25895.0).price_pnl, 60.0)
        self.assertMoney(self.pnl("MNQZ6", "buy", 1, 25600.0, 25600.25).price_pnl, 0.5)    # one tick

    def test_gc_is_a_hundred_dollars_a_point(self):
        self.assertMoney(self.pnl("GCG7", "buy", 1, 3650.0, 3651.5).price_pnl, 150.0)
        self.assertMoney(self.pnl("GCG7", "sell", 2, 3650.0, 3650.1).price_pnl, -20.0)     # one tick x 2

    def test_nq_is_twenty_dollars_a_point(self):
        self.assertMoney(self.pnl("NQZ6", "sell", 1, 25800.0, 25790.25).price_pnl, 195.0)
        self.assertMoney(self.pnl("NQZ6", "buy", 1, 25800.0, 25790.25).price_pnl, -195.0)

    def test_mes_is_five_dollars_a_point(self):
        self.assertMoney(self.pnl("MESZ6", "buy", 4, 6000.25, 5999.50).price_pnl, -15.0)
        self.assertMoney(self.pnl("ESZ6", "buy", 1, 6000.0, 6001.25).price_pnl, 62.5)      # the full-size one: $50

    def test_the_contract_can_be_written_other_ways(self):
        self.assertMoney(self.pnl("MNQ", "buy", 2, 25600.0, 25630.5).price_pnl, 122.0)         # DeepCharts: root only
        self.assertMoney(self.pnl("MGCZ2026", "buy", 1, 3650.0, 3651.0).price_pnl, 10.0)       # TradingView style

    def test_unknown_contract_has_no_dollars(self):
        c = self.pnl("XYZ", "buy", 2, 100.0, 105.0)
        self.assertIsNone(c.price_pnl)
        self.assertIsNone(c.pnl)
        self.assertEqual(c.result, "win")

    def test_breakeven(self):
        c = self.pnl("MNQZ6", "sell", 1, 25800.0, 25800.0)
        self.assertEqual(c.price_pnl, 0.0)
        self.assertEqual(c.result, "breakeven")

    def test_breakeven_with_awkward_decimals(self):
        # 3650.1 x 1 + 3650.1 x 2 isn't exactly 3650.1 x 3 in binary; the P/L must still be a clean zero
        c = self.one(B(F("MGCG7", "sell", 1, 3650.1, "10:00:00"), F("MGCG7", "sell", 2, 3650.1, "10:01:00"),
                       F("MGCG7", "buy", 3, 3650.1, "10:05:00")))
        self.assertEqual(c.price_pnl, 0.0)
        self.assertEqual(c.result, "breakeven")
        c = self.one(B(F("MGCG7", "buy", 3, 3654.2, "10:00:00"), F("MGCG7", "sell", 1, 3654.2, "10:01:00"),
                       F("MGCG7", "sell", 1, 3654.2, "10:02:00"), F("MGCG7", "sell", 1, 3654.2, "10:03:00")))
        self.assertEqual(c.price_pnl, 0.0)
        self.assertEqual(c.result, "breakeven")

    def test_rounded_to_cents(self):
        c = self.pnl("MGCG7", "buy", 7, 3650.1, 3650.4)   # 0.3 x 7 x 10 = 21, however the binary floats fall
        self.assertEqual(c.price_pnl, 21.0)
        c = self.pnl("MNQZ6", "sell", 3, 25700.75, 25689.5)   # 11.25 x 3 x 2
        self.assertEqual(c.price_pnl, 67.5)

    def test_a_scaled_trade_is_summed_fill_by_fill(self):
        # in 1 @ 100 and 3 @ 110, out 2 @ 120, in 1 @ 105, out 3 @ 108   (position 1, 4, 2, 3, 0)
        c = self.one(B(F("MGCG7", "buy", 1, 3100.0, "10:00:00"), F("MGCG7", "buy", 3, 3110.0, "10:01:00"),
                       F("MGCG7", "sell", 2, 3120.0, "10:02:00"), F("MGCG7", "buy", 1, 3105.0, "10:03:00"),
                       F("MGCG7", "sell", 3, 3108.0, "10:04:00")))
        self.assertEqual((c.contracts, c.traded), (4, 5))
        self.assertAlmostEqual(c.entry_price, 3107.0, places=6)    # (3100 + 9330 + 3105) / 5 = 15535 / 5
        self.assertAlmostEqual(c.exit_price, 3112.8, places=6)     # (6240 + 9324) / 5 = 15564 / 5
        self.assertMoney(c.price_pnl, 290.0)   # (15564 - 15535) x $10; average x contracts would say 5.8 x 4 x 10 = 232


# ---- P/L the file states ---------------------------------------------------------------------------------------------------

class TestFilePnl(Case):
    def test_used_when_the_rows_cover_the_trade(self):
        fills = round_trip("MNQZ6", "buy", 2, 25600.0, 25630.5, "10:00:00", "10:17:30")
        c = self.one(B(*fills, pairs=[R(*fills, 119.92)]))
        self.assertEqual(c.file_pnl, 119.92)
        self.assertEqual(c.pnl, 119.92)
        self.assertMoney(c.price_pnl, 122.0)
        self.assertEqual(c.result, "win")

    def test_no_pairs_means_the_price_pnl(self):
        c = self.one(B(*round_trip("MNQZ6", "buy", 2, 25600.0, 25630.5, "10:00:00", "10:17:30")))
        self.assertIsNone(c.file_pnl)
        self.assertMoney(c.pnl, 122.0)

    def test_a_row_without_a_pnl_switches_it_off(self):
        fills = [F("MNQZ6", "buy", 2, 25600.0, "10:00:00"), F("MNQZ6", "sell", 1, 25610.0, "10:05:00"),
                 F("MNQZ6", "sell", 1, 25620.0, "10:09:00")]
        pairs = [R(fills[0], fills[1], 19.0), R(fills[0], fills[2], None)]
        c = self.one(B(*fills, pairs=pairs))
        self.assertIsNone(c.file_pnl)
        self.assertMoney(c.pnl, 60.0)   # 10 x $2 + 20 x $2, from the prices

    def test_rows_covering_only_part_of_the_trade_switch_it_off(self):
        fills = [F("MNQZ6", "buy", 2, 25600.0, "10:00:00"), F("MNQZ6", "sell", 1, 25610.0, "10:05:00"),
                 F("MNQZ6", "sell", 1, 25620.0, "10:09:00")]
        c = self.one(B(*fills, pairs=[R(fills[0], fills[1], 19.0)]))
        self.assertIsNone(c.file_pnl)
        self.assertMoney(c.pnl, 60.0)

    def test_scaled_trade_sums_its_rows(self):
        fills = [F("MGCG7", "buy", 2, 3660.0, "02:00:00"), F("MGCG7", "buy", 2, 3657.0, "02:05:00"),
                 F("MGCG7", "sell", 2, 3662.0, "02:10:00"), F("MGCG7", "buy", 1, 3659.0, "02:12:00"),
                 F("MGCG7", "sell", 3, 3665.0, "02:30:00")]
        pairs = [R(fills[0], fills[2], 39.00),     # first in, first out
                 R(fills[1], fills[4], 158.50), R(fills[3], fills[4], 59.25)]
        self.assertEqual([p.qty for p in pairs], [2, 2, 1])
        c = self.one(B(*fills, pairs=pairs))
        self.assertEqual(c.file_pnl, 256.75)
        self.assertEqual(c.pnl, 256.75)
        self.assertMoney(c.price_pnl, 260.0)

    def test_back_to_back_trades_each_get_their_own_rows(self):
        # the second trade opens in the very second the first one closes
        fills = [F("MNQZ6", "buy", 1, 25600.0, "10:00:00", seq=1), F("MNQZ6", "sell", 1, 25610.0, "10:05:00", seq=2),
                 F("MNQZ6", "buy", 1, 25611.0, "10:05:00", seq=3), F("MNQZ6", "sell", 1, 25609.0, "10:10:00", seq=4)]
        pairs = [R(fills[2], fills[3], -5.04), R(fills[0], fills[1], 18.96)]   # listed newest first
        first, second = B(*fills, pairs=pairs)
        self.assertEqual((first.file_pnl, second.file_pnl), (18.96, -5.04))
        self.assertEqual((first.result, second.result), ("win", "loss"))

    def test_reversal_in_the_same_second(self):
        fills = [F("MNQZ6", "buy", 2, 25900.0, "01:30:00", seq=1), F("MNQZ6", "sell", 4, 25910.0, "01:40:00", seq=2),
                 F("MNQZ6", "buy", 2, 25895.0, "01:55:00", seq=3)]
        pairs = [R(fills[0], fills[1], 38.96), R(fills[1], fills[2], 58.96)]   # 2 of the 4 sold close, 2 open
        self.assertEqual([p.qty for p in pairs], [2, 2])
        first, second = B(*fills, pairs=pairs)
        self.assertEqual((first.direction, second.direction), ("long", "short"))
        self.assertEqual((first.file_pnl, second.file_pnl), (38.96, 58.96))

    def test_everything_in_one_minute_never_swaps_the_pnl(self):
        # a file re-saved by a spreadsheet has no seconds: both trades and both rows sit on 01:40
        fills = [F("MNQZ6", "buy", 2, 25900.0, "01:40:00", seq=1), F("MNQZ6", "sell", 4, 25910.0, "01:40:00", seq=2),
                 F("MNQZ6", "buy", 2, 25895.0, "01:40:00", seq=3)]
        pairs = [R(fills[0], fills[1], 40.0), R(fills[1], fills[2], 60.0)]
        first, second = B(*fills, pairs=pairs)
        self.assertEqual((first.direction, second.direction), ("long", "short"))
        self.assertMoney(first.pnl, 40.0)
        self.assertMoney(second.pnl, 60.0)

    def scalp_in_the_closing_second(self):
        # trade 1: 10:00:00 -> 10:05:00.  trade 2: opened and closed again within 10:05:00.
        # Every row names the two fills it was turned into (Pair.keys), as the parsers write them.
        fills = [F("MNQZ6", "buy", 1, 25600.0, "10:00:00", seq=1, line=2, key="r2:in"),
                 F("MNQZ6", "sell", 1, 25610.0, "10:05:00", seq=2, line=2, key="r2:out"),
                 F("MNQZ6", "buy", 1, 25611.0, "10:05:00", seq=3, line=3, key="r3:in"),
                 F("MNQZ6", "sell", 1, 25611.0, "10:05:00", seq=4, line=3, key="r3:out")]
        pairs = [ti.Pair("", "MNQZ6", 1, 18.96, ("r2:in", "r2:out"), 2),    # $20 less
                 ti.Pair("", "MNQZ6", 1, -1.04, ("r3:in", "r3:out"), 3)]    # $1.04 of fees
        return B(*fills, pairs=pairs)

    def test_a_scalp_inside_the_closing_second_never_gets_the_other_trades_pnl(self):
        first, second = self.scalp_in_the_closing_second()
        self.assertEqual((first.file_pnl, second.file_pnl), (18.96, -1.04))
        self.assertEqual(second.pnl, -1.04)

    def test_a_scalp_inside_the_closing_second_does_not_cost_the_first_trade_its_pnl(self):
        # was a bug: rows were placed by time, the scalp's row also fell inside trade 1's time window, and
        # trade 1 was given 20.00 (from the prices) instead of the 18.96 the file states for it
        first, second = self.scalp_in_the_closing_second()
        self.assertEqual((first.file_pnl, second.file_pnl), (18.96, -1.04))
        self.assertEqual(first.pnl, 18.96, "the rows cover trade 1 completely, so its P/L is the file's")
        self.assertMoney(first.price_pnl, 20.0)

    def dateless_day(self):
        symbol = "XYZ"   # no dollar value in the journal: the file is the only source of its P/L
        # a file of finished trades that has a date but no times: two trades in one contract on the same day.
        # The parsers put every fill and every row of such a file on 00:00:00 (has_time False), row by row.
        day = "2026-12-01 00:00:00"
        fills = [F(symbol, "buy", 1, 100.0, day, has_time=False, seq=0, line=2, key="r2:in"),
                 F(symbol, "sell", 1, 105.0, day, has_time=False, seq=1, line=2, key="r2:out"),
                 F(symbol, "buy", 1, 106.0, day, has_time=False, seq=2, line=3, key="r3:in"),
                 F(symbol, "sell", 1, 103.0, day, has_time=False, seq=3, line=3, key="r3:out")]
        pairs = [ti.Pair("", symbol, 1, 4.5, ("r2:in", "r2:out"), 2),
                 ti.Pair("", symbol, 1, -3.5, ("r3:in", "r3:out"), 3)]
        return B(*fills, pairs=pairs)

    def test_two_trades_on_a_day_without_times_never_get_each_others_pnl(self):
        first, second = self.dateless_day()
        self.assertEqual((first.entry_price, first.exit_price), (100.0, 105.0))
        self.assertEqual((second.entry_price, second.exit_price), (106.0, 103.0))
        self.assertEqual((first.file_pnl, second.file_pnl), (4.5, -3.5))
        self.assertEqual((first.result, second.result), ("win", "loss"))

    def test_two_trades_on_a_day_without_times_each_keep_the_pnl_of_their_own_row(self):
        # was a bug: both rows sat inside both trades' time window, so neither P/L was used (and for a contract
        # without a dollar value, as here, the trades ended up with no P/L at all)
        first, second = self.dateless_day()
        self.assertEqual((first.file_pnl, second.file_pnl), (4.5, -3.5))
        self.assertEqual((first.pnl, second.pnl), (4.5, -3.5), "each row states the P/L of exactly one trade")

    # -- rows that name their fills (Pair.keys) are placed by those fills, never by their times
    def two_trades(self):
        return [F("MNQZ6", "buy", 1, 25600.0, "10:00:00", key="a"), F("MNQZ6", "sell", 1, 25610.0, "10:05:00", key="b"),
                F("MNQZ6", "buy", 1, 25611.0, "11:00:00", key="c"), F("MNQZ6", "sell", 1, 25609.0, "11:05:00", key="d")]

    def test_keyed_rows_go_by_their_fills(self):
        pairs = [ti.Pair("", "MNQZ6", 1, 18.96, keys=("a", "b")),
                 ti.Pair("", "MNQZ6", 1, -5.04, keys=("c", "d"))]
        first, second = B(*self.two_trades(), pairs=pairs)
        self.assertEqual((first.trade_time, second.trade_time), ("10:00", "11:00"))
        self.assertEqual((first.file_pnl, second.file_pnl), (18.96, -5.04))
        self.assertEqual((first.result, second.result), ("win", "loss"))

    def test_keyed_rows_of_a_reversal_in_one_minute(self):
        # a re-saved file has no seconds: all three fills and both rows sit on 01:40. The row of each trade
        # names the reversing fill by its own key (the /close and /open halves are made later, by build)
        fills = [F("MNQZ6", "buy", 2, 25900.0, "01:40:00", seq=1, key="in"),
                 F("MNQZ6", "sell", 4, 25910.0, "01:40:00", seq=2, key="flip"),
                 F("MNQZ6", "buy", 2, 25895.0, "01:40:00", seq=3, key="out")]
        pairs = [ti.Pair("", "MNQZ6", 2, 58.96, keys=("flip", "out")),
                 ti.Pair("", "MNQZ6", 2, 38.96, keys=("in", "flip"))]
        first, second = B(*fills, pairs=pairs)
        self.assertEqual((first.direction, second.direction), ("long", "short"))
        self.assertEqual((first.file_pnl, second.file_pnl), (38.96, 58.96))

    def test_keyed_rows_of_a_scaled_trade_are_summed(self):
        fills = [F("MNQZ6", "buy", 2, 25600.0, "10:00:00", key="in"), F("MNQZ6", "sell", 1, 25610.0, "10:05:00", key="o1"),
                 F("MNQZ6", "sell", 1, 25620.0, "10:09:00", key="o2")]
        pairs = [ti.Pair("", "MNQZ6", 1, 19.0, keys=("in", "o1")),
                 ti.Pair("", "MNQZ6", 1, 38.5, keys=("in", "o2"))]
        c = self.one(B(*fills, pairs=pairs))
        self.assertEqual(c.file_pnl, 57.5)
        self.assertMoney(c.price_pnl, 60.0)   # 10 x $2 + 20 x $2

    def test_keyed_rows_covering_only_part_or_missing_a_pnl_switch_it_off(self):
        def fills():
            return [F("MNQZ6", "buy", 2, 25600.0, "10:00:00", key="in"),
                    F("MNQZ6", "sell", 1, 25610.0, "10:05:00", key="o1"),
                    F("MNQZ6", "sell", 1, 25620.0, "10:09:00", key="o2")]
        part = [ti.Pair("", "MNQZ6", 1, 19.0, keys=("in", "o1"))]
        gap = part + [ti.Pair("", "MNQZ6", 1, None, keys=("in", "o2"))]
        for pairs in (part, gap):
            c = self.one(B(*fills(), pairs=pairs))
            self.assertIsNone(c.file_pnl)
            self.assertMoney(c.pnl, 60.0)

    def test_a_keyed_row_whose_fills_ended_up_in_two_trades_belongs_to_neither(self):
        pairs = [ti.Pair("", "MNQZ6", 1, 77.0, keys=("a", "d"))]
        first, second = B(*self.two_trades(), pairs=pairs)
        self.assertEqual((first.file_pnl, second.file_pnl), (None, None))
        self.assertMoney(first.pnl, 20.0)     # 10 points x $2
        self.assertMoney(second.pnl, -4.0)    # 2 points against x $2

    def test_a_keyed_row_of_fills_this_file_does_not_have_is_ignored(self):
        pairs = [ti.Pair("", "MNQZ6", 1, 77.0, keys=("x", "y"))]
        first, second = B(*self.two_trades(), pairs=pairs)
        self.assertEqual((first.file_pnl, second.file_pnl), (None, None))

    def test_a_keyed_row_of_an_open_position_is_not_used(self):
        fills = [F("MNQZ6", "buy", 2, 25600.0, "10:00:00", key="in"), F("MNQZ6", "sell", 1, 25610.0, "10:05:00", key="o1")]
        c = self.one(B(*fills, pairs=[ti.Pair("", "MNQZ6", 1, 19.0, keys=("in", "o1"))]))
        self.assertEqual(c.status, OPEN)
        self.assertIsNone(c.file_pnl)
        self.assertIsNone(c.pnl)

    def test_a_row_cannot_be_made_without_naming_its_fills(self):
        # placing a row by its times alone was wrong for trades in the same minute, so there is no such row any more
        with self.assertRaises(TypeError):
            ti.Pair("", "MNQZ6", 1, 18.96)

    def test_rows_listed_newest_first_still_find_their_own_trade(self):
        fills = self.two_trades()
        pairs = [R(fills[2], fills[3], -5.04), R(fills[0], fills[1], 18.96)]
        first, second = B(*fills, pairs=pairs)
        self.assertEqual((first.file_pnl, second.file_pnl), (18.96, -5.04))

    def test_one_trade_a_day_without_times_keeps_its_pnl(self):
        one, two = "2026-12-01 00:00:00", "2026-12-02 00:00:00"
        fills = [F("XYZ", "buy", 2, 100.0, one, has_time=False, seq=0),
                 F("XYZ", "sell", 2, 105.0, one, has_time=False, seq=1),
                 F("XYZ", "buy", 2, 106.0, two, has_time=False, seq=2),
                 F("XYZ", "sell", 2, 103.0, two, has_time=False, seq=3)]
        pairs = [R(fills[0], fills[1], 9.0), R(fills[2], fills[3], -7.0)]
        first, second = B(*fills, pairs=pairs)
        self.assertEqual((first.pnl, second.pnl), (9.0, -7.0))

    def test_rows_of_another_account_or_contract_are_not_used(self):
        # the same trade at the same time on another account, in another contract and an hour earlier: each of
        # those has a row, the trade looked at has none
        def trades():
            return (round_trip("MNQZ6", "buy", 1, 25600.0, 25610.0, "10:00:00", "10:05:00", account="A"),
                    round_trip("MNQZ6", "buy", 1, 25600.0, 25610.0, "10:00:00", "10:05:00", account="B"),
                    round_trip("MNQH7", "buy", 1, 25600.0, 25610.0, "10:00:00", "10:05:00", account="A"),
                    round_trip("MNQZ6", "buy", 1, 25600.0, 25610.0, "09:00:00", "09:05:00", account="A"))
        for other in (1, 2, 3):
            groups = trades()
            cands = B(*groups[0], *groups[other], pairs=[R(*groups[other], 7.0)])
            mine = self.one([c for c in cands if c.entries[0] is groups[0][0]])
            theirs = self.one([c for c in cands if c.entries[0] is groups[other][0]])
            self.assertIsNone(mine.file_pnl, other)
            self.assertMoney(mine.pnl, 20.0)
            self.assertEqual(theirs.file_pnl, 7.0, other)

    def test_two_accounts_each_get_their_own(self):
        fills = (round_trip("MNQZ6", "buy", 1, 25600.0, 25610.0, "10:00:00", "10:05:00", account="A")
                 + round_trip("MNQZ6", "buy", 1, 25600.0, 25610.0, "10:00:00", "10:05:00", account="B"))
        pairs = [R(fills[2], fills[3], 17.5), R(fills[0], fills[1], 18.5)]
        self.assertEqual([p.account for p in pairs], ["B", "A"])
        a, b = B(*fills, pairs=pairs)
        self.assertEqual((a.account, a.file_pnl, b.account, b.file_pnl), ("A", 18.5, "B", 17.5))

    def test_an_open_position_gets_none(self):
        # a finished trade, then a buy that is never closed: the row belongs to the finished one only
        fills = round_trip("MNQZ6", "buy", 1, 25600.0, 25610.0, "10:00:00", "10:05:00")
        still_open = F("MNQZ6", "buy", 1, 25620.0, "10:30:00")
        done, c = B(*fills, still_open, pairs=[R(*fills, 5.0)])
        self.assertEqual((done.status, done.file_pnl), (NEW, 5.0))
        self.assertEqual(c.status, OPEN)
        self.assertIsNone(c.file_pnl)
        self.assertIsNone(c.pnl)

    def test_unknown_contract_takes_the_files_pnl(self):
        fills = round_trip("XYZ", "sell", 2, 100.0, 105.0, "10:00:00", "10:05:00")
        c = self.one(B(*fills, pairs=[R(*fills, -31.4)]))
        self.assertIsNone(c.price_pnl)
        self.assertEqual(c.pnl, -31.4)
        self.assertEqual(c.result, "loss")

    def test_a_stated_zero_is_a_pnl_not_a_gap(self):
        fills = round_trip("MNQZ6", "buy", 1, 25600.0, 25610.0, "10:00:00", "10:05:00")
        c = self.one(B(*fills, pairs=[R(*fills, 0.0)]))
        self.assertEqual(c.file_pnl, 0.0)
        self.assertEqual(c.pnl, 0.0, "a P/L of exactly 0 in the file must not fall back to the prices")
        self.assertEqual(c.result, "breakeven")

    def test_summed_to_cents(self):
        fills = [F("MNQZ6", "buy", 3, 25600.0, "10:00:00"), F("MNQZ6", "sell", 3, 25610.0, "10:05:00")]
        pairs = [R(*fills, 0.1, qty=1) for _ in range(3)]      # one fill each way, paired a contract at a time
        c = self.one(B(*fills, pairs=pairs))
        self.assertEqual(c.file_pnl, 0.3)   # 0.1 three times is 0.30000000000000004 until it is rounded


# ---- win / loss / breakeven ---------------------------------------------------------------------------------------------------

class TestResult(Case):
    def result(self, symbol, side, entry, exit_, pairs_pnl=None, qty=1):
        fills = round_trip(symbol, side, qty, entry, exit_, "10:00:00", "10:05:00")
        pairs = [] if pairs_pnl is None else [R(*fills, pairs_pnl)]
        return self.one(B(*fills, pairs=pairs)).result

    def test_from_the_dollars(self):
        self.assertEqual(self.result("MNQZ6", "buy", 25600.0, 25600.25), "win")
        self.assertEqual(self.result("MNQZ6", "buy", 25600.0, 25599.75), "loss")
        self.assertEqual(self.result("MNQZ6", "sell", 25600.0, 25599.75), "win")
        self.assertEqual(self.result("MNQZ6", "sell", 25600.0, 25600.25), "loss")
        self.assertEqual(self.result("MNQZ6", "buy", 25600.0, 25600.0), "breakeven")
        self.assertEqual(self.result("MNQZ6", "sell", 25600.0, 25600.0), "breakeven")

    def test_unknown_contract_goes_by_the_price_move(self):
        self.assertEqual(self.result("XYZ", "buy", 100.0, 101.0), "win")
        self.assertEqual(self.result("XYZ", "buy", 100.0, 99.0), "loss")
        self.assertEqual(self.result("XYZ", "sell", 100.0, 99.0), "win")
        self.assertEqual(self.result("XYZ", "sell", 100.0, 101.0), "loss")
        self.assertEqual(self.result("XYZ", "buy", 100.0, 100.0), "breakeven")
        self.assertEqual(self.result("XYZ", "sell", 100.0, 100.0), "breakeven")

    # Was a bug (fixed): the price move was rounded to 2 decimals before its sign was looked at,
    # so every one of these came out "breakeven".
    def test_unknown_contract_with_small_prices(self):
        # a currency moves in the fourth decimal: 3 pips up is a win for a long, a loss for a short
        self.assertEqual(self.result("EURUSD", "buy", 1.0850, 1.0853), "win")
        self.assertEqual(self.result("EURUSD", "buy", 1.0850, 1.0847), "loss")
        self.assertEqual(self.result("EURUSD", "sell", 1.0850, 1.0853), "loss")
        self.assertEqual(self.result("6EZ6", "sell", 1.0850, 1.0847), "win")
        self.assertEqual(self.result("EURUSD", "buy", 1.0850, 1.0890), "win")                  # 40 pips
        self.assertEqual(self.result("DOGEUSDT", "buy", 0.1500, 0.1540, qty=5000), "win")      # +2.7 %
        self.assertEqual(self.result("DOGEUSDT", "sell", 0.1500, 0.1540, qty=5000), "loss")

    def test_unknown_contract_same_price_in_and_out_is_breakeven_whatever_the_decimals(self):
        self.assertEqual(self.result("EURUSD", "buy", 1.0850, 1.0850), "breakeven")
        self.assertEqual(self.result("DOGEUSDT", "sell", 0.1500, 0.1500, qty=5000), "breakeven")

    def test_unknown_contract_the_smallest_moves_at_any_price_level(self):
        self.assertEqual(self.result("SHIBUSDT", "buy", 0.00001234, 0.00001240, qty=1000000), "win")
        self.assertEqual(self.result("SHIBUSDT", "sell", 0.00001234, 0.00001240, qty=1000000), "loss")
        self.assertEqual(self.result("USDJPY", "sell", 151.234, 151.233), "win")
        self.assertEqual(self.result("BTCUSDT", "buy", 90000.00, 90000.01, qty=0.5), "win")
        self.assertEqual(self.result("BTCUSDT", "buy", 90000.01, 90000.00, qty=0.5), "loss")
        self.assertEqual(self.result("BTCUSDT", "sell", 90000.01, 90000.01, qty=0.5), "breakeven")

    def test_unknown_contract_breakeven_with_awkward_decimals(self):
        # 0.1 + 2 x 0.1 isn't exactly 3 x 0.1 in binary: in and out at the same price is still breakeven
        c = self.one(B(F("DOGEUSDT", "sell", 1, 0.1, "10:00:00"), F("DOGEUSDT", "sell", 2, 0.1, "10:01:00"),
                       F("DOGEUSDT", "buy", 3, 0.1, "10:05:00")))
        self.assertIsNone(c.pnl)
        self.assertEqual(c.result, "breakeven")
        c = self.one(B(F("EURUSD", "buy", 3, 1.0853, "10:00:00"), F("EURUSD", "sell", 1, 1.0853, "10:01:00"),
                       F("EURUSD", "sell", 1, 1.0853, "10:02:00"), F("EURUSD", "sell", 1, 1.0853, "10:03:00")))
        self.assertEqual(c.result, "breakeven")

    def test_unknown_contract_scaled_goes_by_the_average_prices(self):
        # short 1 @ 50 and 3 @ 54 (average 53), covered at 52: a win although the first sale was below the cover
        c = self.one(B(F("XYZ", "sell", 1, 50.0, "10:00:00"), F("XYZ", "sell", 3, 54.0, "10:01:00"),
                       F("XYZ", "buy", 4, 52.0, "10:02:00")))
        self.assertIsNone(c.pnl)
        self.assertEqual(c.result, "win")

    def test_the_files_pnl_decides_when_it_is_there(self):
        self.assertEqual(self.result("MNQZ6", "buy", 25600.0, 25600.25, pairs_pnl=-0.54), "loss")   # fees ate the tick
        self.assertEqual(self.result("MNQZ6", "buy", 25600.0, 25600.25, pairs_pnl=0.0), "breakeven")
        self.assertEqual(self.result("MNQZ6", "buy", 25600.0, 25590.0, pairs_pnl=12.0), "win")

    def test_breakeven_is_judged_in_cents(self):
        self.assertEqual(self.result("MNQZ6", "buy", 25600.0, 25600.0, pairs_pnl=0.004), "breakeven")
        self.assertEqual(self.result("MNQZ6", "buy", 25600.0, 25600.0, pairs_pnl=-0.004), "breakeven")
        self.assertEqual(self.result("MNQZ6", "buy", 25600.0, 25600.0, pairs_pnl=0.01), "win")
        self.assertEqual(self.result("MNQZ6", "buy", 25600.0, 25600.0, pairs_pnl=-0.01), "loss")


# ---- the sample scenario, built by hand, against EXPECTED ------------------------------------------------------------------

def sample_fills(account_column: bool = True) -> list[ti.Fill]:
    """make_samples.FILLS as Fill objects (Sydney time = UTC + 11 h on those dates)."""
    return [ti.Fill(symbol=contract, root=symbol_root(contract), side=side, qty=float(qty), price=price,
                    at=at + timedelta(minutes=PC_OFFSET), key=f"sample:{i}", order_id=str(9000 + i),
                    account=account if account_column else "", line=i + 2, seq=float(i))
            for i, (_trade, account, contract, side, qty, price, at) in enumerate(FILLS)]


def sample_pairs(fee_per_contract: float = 0.0) -> list[ti.Pair]:
    closed = [f for f in FILLS if f[0] != "OPEN"]
    out = []
    for account, contract, qty, a, b in fifo_pairs(closed):
        buy, sell = (a, b) if closed[a][3] == "buy" else (b, a)
        pnl = (closed[sell][5] - closed[buy][5]) * qty * POINT[contract[:-2]] - fee_per_contract * qty
        keys = (f"sample:{FILLS.index(closed[a])}", f"sample:{FILLS.index(closed[b])}")      # as sample_fills
        out.append(ti.Pair(account, contract, float(qty), round(pnl, 2), keys))
    return out


TRADED = {"T1": 2, "T9": 1, "T2": 3, "T3": 3, "T4": 5, "T5": 1, "T6": 1, "T7": 2, "T8": 2}   # contracts opened


class TestSampleScenario(Case):
    def by_name(self, cands):
        found = {}
        for name, e in EXPECTED.items():
            match = [c for c in cands if (c.account, c.symbol, c.trade_date, c.trade_time) ==
                     (e["account"], e["symbol"], e["date"], e["time"])]
            self.assertEqual(len(match), 1, f"{name}: {[brief(c) for c in match]}")
            found[name] = match[0]
        return found

    def test_every_expected_trade_and_nothing_else(self):
        cands = ti.build(parsed(sample_fills()))
        closed = [c for c in cands if c.status != OPEN]
        self.assertEqual(len(closed), len(EXPECTED))
        for name, c in self.by_name(cands).items():
            e = EXPECTED[name]
            with self.subTest(trade=name):
                self.assertEqual((c.direction, c.contracts, c.status, c.include),
                                 (e["direction"], e["contracts"], NEW, True))
                self.assertAlmostEqual(c.entry_price, e["entry"], delta=0.00006)
                self.assertAlmostEqual(c.exit_price, e["exit"], delta=0.00006)
                self.assertMoney(c.price_pnl, e["pnl"])
                self.assertEqual(c.exit_time, e["exit_time"])
                self.assertEqual(c.traded, TRADED[name])
                self.assertEqual(c.result, "breakeven" if e["pnl"] == 0 else "win" if e["pnl"] > 0 else "loss")
        still_open = [c for c in cands if c.status == OPEN]
        self.assertEqual([(c.account, c.symbol, c.direction, c.contracts, c.include, c.trade_date, c.trade_time)
                          for c in still_open], [(A1, "MGCG7", "long", 1, False, "2026-12-04", "12:00")])
        self.assertEqual(self.by_name(cands)["T6"].days_later, 1)
        self.assertEqual(self.by_name(cands)["T9"].account, A2)

    def test_the_files_own_pnl_is_matched_to_the_right_trade(self):
        cands = ti.build(parsed(sample_fills(), sample_pairs(fee_per_contract=1.0)))
        for name, c in self.by_name(cands).items():
            with self.subTest(trade=name):   # every row was written $1 a contract under the price P/L
                self.assertIsNotNone(c.file_pnl)
                self.assertAlmostEqual(c.file_pnl, EXPECTED[name]["pnl"] - TRADED[name], places=6)
                self.assertMoney(c.price_pnl, EXPECTED[name]["pnl"])
        self.assertTrue(all(c.file_pnl is None for c in cands if c.status == OPEN))

    def test_importing_it_twice_flags_everything(self):
        first = ti.build(parsed(sample_fills()))
        fill_links, journal = {}, []
        for n, c in enumerate(c for c in first if c.status != OPEN):   # what the first import would have stored
            trade_id = 100 + n
            journal.append(J(trade_id, c.trade_date, c.trade_time, c.root, c.entry_price, c.contracts))
            for f in c.fills:
                fill_links[f.key] = trade_id
        second = ti.build(parsed(sample_fills()))
        ti.mark_duplicates(second, journal, fill_links, {})
        closed = [c for c in second if c.status != OPEN]
        self.assertEqual(len(closed), len(EXPECTED))
        self.assertEqual([c.status for c in closed], [DUPLICATE] * len(closed))
        self.assertTrue(all(c.certain and not c.include for c in closed))
        self.assertEqual([c.duplicate_of for c in closed], [100 + n for n in range(len(closed))])
        self.assertEqual([(c.status, c.include) for c in second if c.status == OPEN], [(OPEN, False)])
        self.assertFalse(any(c.include for c in second), "a second import must leave nothing ticked")

    def test_importing_it_twice_without_stored_fills_still_flags_everything(self):
        # the journal holds the same trades typed by hand: same time, size and entry price, but no fills behind them
        first = [c for c in ti.build(parsed(sample_fills())) if c.status != OPEN]
        journal = [J(200 + n, c.trade_date, c.trade_time, c.root, c.entry_price, c.contracts)
                   for n, c in enumerate(first)]
        second = ti.build(parsed(sample_fills()))
        ti.mark_duplicates(second, journal, {}, {})
        closed = [c for c in second if c.status != OPEN]
        self.assertEqual([(c.status, c.include, c.certain, c.duplicate_of) for c in closed],
                         [(DUPLICATE, False, True, 200 + n) for n in range(len(closed))])


# ---- already in the journal? ---------------------------------------------------------------------------------------------------

class TestDuplicates(Case):
    def mnq(self, opened="01:35:00", closed="01:52:00", qty=2, entry=25600.0, exit_=25630.5, **kw):
        return round_trip("MNQZ6", "buy", qty, entry, exit_, opened, closed, **kw)

    def assertNew(self, c):
        self.assertEqual((c.status, c.include, c.duplicate_of, c.certain), (NEW, True, None, False), c.reason)

    def assertDup(self, c, trade_id, certain):
        self.assertEqual((c.status, c.include, c.duplicate_of, c.certain), (DUPLICATE, False, trade_id, certain),
                         c.reason)
        self.assertTrue(c.reason)

    # -- nothing to find
    def test_empty_journal(self):
        cands = B(*self.mnq())
        ti.mark_duplicates(cands, [])
        self.assertNew(cands[0])
        self.assertEqual(cands[0].reason, "")

    def test_no_links_given_at_all(self):
        cands = B(*self.mnq())
        ti.mark_duplicates(cands, [], None, None)
        self.assertNew(cands[0])

    def test_journal_trades_that_have_nothing_to_do_with_it(self):
        cands = B(*self.mnq())
        journal = [J(1, "2026-11-30", "01:35", "MNQ", 25600.0, 2),          # the day before
                   J(2, "2026-12-01", "09:00", "MNQ", 25600.0, 2),          # hours later
                   J(3, "2026-12-01", "01:35", "Micro Gold (COMEX)", 3650.0, 2),
                   J(4, "2026-12-02", "01:35", "MNQ", 25600.0, 2)]
        ti.mark_duplicates(cands, journal, {"some-other-fill": 1}, {"555": 2})
        self.assertNew(cands[0])

    # -- the very same fills
    def test_all_fill_keys_already_on_a_trade(self):
        fills = self.mnq()
        cands = B(*fills)
        ti.mark_duplicates(cands, [J(7, "2026-12-01", "01:35", "MNQ", 25600.0, 2)], {f.key: 7 for f in fills}, {})
        self.assertDup(cands[0], 7, True)
        self.assertEqual(cands[0].duplicate_of, 7)
        self.assertNotIn("#7", cands[0].reason)                 # no journal ids in the words
        self.assertIn("the trade of 1 Dec 2026, 1:35 am", cands[0].reason)

    def test_fill_keys_decide_even_if_the_trade_was_edited_since(self):
        fills = self.mnq()
        cands = B(*fills)
        edited = J(7, "2026-11-20", "15:00", "Micro Gold (COMEX)", 1.0, 9)   # nothing else matches any more
        ti.mark_duplicates(cands, [edited], {f.key: 7 for f in fills}, {})
        self.assertDup(cands[0], 7, True)

    def test_linked_trade_missing_from_the_list(self):
        fills = self.mnq()
        cands = B(*fills)
        ti.mark_duplicates(cands, [], {f.key: 41 for f in fills}, {})
        self.assertDup(cands[0], 41, True)

    def test_some_fill_keys_already_on_a_trade(self):
        fills = [F("MNQZ6", "buy", 1, 25600.0, "01:35:00", key="a"), F("MNQZ6", "buy", 1, 25601.0, "01:36:00", key="b"),
                 F("MNQZ6", "sell", 2, 25610.0, "01:40:00", key="c")]
        cands = B(*fills)
        ti.mark_duplicates(cands, [J(7, "2026-12-01", "01:35", "MNQ", 25600.0, 1)], {"a": 7}, {})
        self.assertDup(cands[0], 7, False)

    def test_both_halves_of_a_reversal_are_found_again(self):
        def fills():
            return [F("MNQZ6", "buy", 2, 25900.0, "01:30:00", key="in"), F("MNQZ6", "sell", 4, 25910.0, "01:40:00", key="flip"),
                    F("MNQZ6", "buy", 2, 25895.0, "01:55:00", key="out")]
        stored = {"in": 11, "flip/close": 11, "flip/open": 12, "out": 12}   # as the first import saved them
        cands = B(*fills())
        ti.mark_duplicates(cands, [], stored, {})
        self.assertDup(cands[0], 11, True)
        self.assertDup(cands[1], 12, True)

    # -- order numbers (the screenshot import stores them)
    def test_all_order_numbers_already_on_a_trade(self):
        fills = [F("MNQZ6", "buy", 2, 25600.0, "01:35:00", order_id="9001"),
                 F("MNQZ6", "sell", 2, 25630.5, "01:52:00", order_id="9002")]
        cands = B(*fills)
        ti.mark_duplicates(cands, [J(5, "2026-12-01", "01:35", "MNQ", 25600.0, 2)], {"tv:other": 5},
                           {"9001": 5, "9002": 5})
        self.assertDup(cands[0], 5, True)

    def test_some_order_numbers_already_on_a_trade(self):
        fills = [F("MNQZ6", "buy", 2, 25600.0, "01:35:00", order_id="9001"),
                 F("MNQZ6", "sell", 2, 25630.5, "01:52:00", order_id="9002")]
        cands = B(*fills)
        ti.mark_duplicates(cands, [], {}, {"9001": 5})
        self.assertDup(cands[0], 5, False)

    def test_fills_without_an_order_number_never_match_by_order_number(self):
        cands = B(*self.mnq())
        ti.mark_duplicates(cands, [], {}, {"": 3})
        self.assertNew(cands[0])

    # -- the same trade, typed by hand
    def test_same_minute_size_and_price_is_certain(self):
        cands = B(*self.mnq(opened="01:35:10", closed="01:52:40"))
        ti.mark_duplicates(cands, [J(1, "2026-12-01", "01:35", "MNQ", 25600.0, 2)])
        self.assertDup(cands[0], 1, True)
        self.assertEqual(cands[0].reason, "already in your journal: the trade of 1 Dec 2026, 1:35 am has the same "
                                          "time, size and entry price")

    def test_same_trade_under_the_journals_long_symbol_name(self):
        cands = B(*self.mnq())
        ti.mark_duplicates(cands, [J(1, "2026-12-01", "01:35", "Micro E-mini NASDAQ (MNQ)", 25600.0, 2)])
        self.assertDup(cands[0], 1, True)
        gold = B(*round_trip("MGCG7", "sell", 3, 3650.0, 3654.2, "10:05:00", "10:20:30"))
        ti.mark_duplicates(gold, [J(2, "2026-12-01", "10:05", "Micro Gold (COMEX)", 3650.0, 3)])
        self.assertDup(gold[0], 2, True)

    def test_same_minute_and_price_but_another_size_is_only_probable(self):
        cands = B(*self.mnq())
        ti.mark_duplicates(cands, [J(1, "2026-12-01", "01:35", "MNQ", 25600.0, 5)])
        self.assertDup(cands[0], 1, False)

    def test_same_minute_and_size_but_a_slightly_different_price_is_only_probable(self):
        cands = B(*self.mnq())
        ti.mark_duplicates(cands, [J(1, "2026-12-01", "01:35", "MNQ", 25601.0, 2)])
        self.assertDup(cands[0], 1, False)

    def test_within_fifteen_minutes_and_a_similar_price_is_probable(self):
        for time in ("01:45", "01:50", "01:25", "01:20"):   # 10 and 15 minutes after, 10 and 15 before
            with self.subTest(journal_time=time):
                cands = B(*self.mnq())
                ti.mark_duplicates(cands, [J(1, "2026-12-01", time, "MNQ", 25610.0, 2)])
                self.assertDup(cands[0], 1, False)

    def test_sixteen_minutes_away_is_not_a_duplicate(self):
        for time in ("01:51", "01:19", "02:35", "00:35"):
            with self.subTest(journal_time=time):
                cands = B(*self.mnq())
                ti.mark_duplicates(cands, [J(1, "2026-12-01", time, "MNQ", 25600.0, 2)])
                self.assertNew(cands[0])

    def test_a_price_one_percent_away_is_not_a_duplicate(self):
        for price in (25856.0, 25344.0):   # 25600 +- 1 %
            with self.subTest(journal_price=price):
                cands = B(*self.mnq())
                ti.mark_duplicates(cands, [J(1, "2026-12-01", "01:35", "MNQ", price, 2)])
                self.assertNew(cands[0])

    def test_no_price_in_the_journal_still_matches_by_time(self):
        cands = B(*self.mnq())
        ti.mark_duplicates(cands, [J(1, "2026-12-01", "01:37", "MNQ", None, None)])
        self.assertDup(cands[0], 1, False)

    def test_another_market_is_not_a_duplicate(self):
        # each at a price of its own market: a trade of another market at the same minute is another trade
        for symbol, price in (("Micro Gold (COMEX)", 3650.0), ("GOLD", 3650.0), ("BTC", 91000.0), ("MES", 6800.0),
                              ("ES", 6800.0), ("", 3650.0)):
            with self.subTest(journal_symbol=symbol):
                cands = B(*self.mnq())
                ti.mark_duplicates(cands, [J(1, "2026-12-01", "01:35", symbol, price, 2)])
                self.assertNew(cands[0])

    def test_one_saved_under_the_wrong_symbol_is_probable(self):
        """A trade saved under another market's symbol (or none) at the same minute, at this trade's own price:
        that price can't belong to the symbol it was saved as, so it is this trade saved under the wrong one."""
        for symbol, shown in (("Micro Gold (COMEX)", "Micro Gold (COMEX)"), ("MES", "MES"), ("", "no symbol")):
            with self.subTest(journal_symbol=symbol):
                cands = B(*self.mnq())
                ti.mark_duplicates(cands, [J(1, "2026-12-01", "01:35", symbol, 25610.0, 3)])
                self.assertDup(cands[0], 1, False)
                self.assertEqual(cands[0].reason, f"looks like the trade of 1 Dec 2026, 1:35 am already in your "
                                                  f"journal, but that one is saved as {shown}: check its symbol")
        gold = B(*round_trip("MGCG7", "sell", 3, 3670.0, 3660.0, "12:39:00", "12:50:00"))
        ti.mark_duplicates(gold, [J(2, "2026-12-01", "12:39", "MNQ", 3670.0, 3)])
        self.assertDup(gold[0], 2, False)

    def test_one_saved_under_the_wrong_symbol_needs_the_same_minute_and_price(self):
        for time, price in (("01:37", 25600.0), ("01:35", 25700.0)):   # 2 minutes off; 0.4 % off
            with self.subTest(time=time, price=price):
                cands = B(*self.mnq())
                ti.mark_duplicates(cands, [J(1, "2026-12-01", time, "Micro Gold (COMEX)", price, 2)])
                self.assertNew(cands[0])

    def test_the_right_symbol_wins_over_the_wrong_one(self):
        cands = B(*self.mnq())
        ti.mark_duplicates(cands, [J(1, "2026-12-01", "01:35", "", 25600.0, 2),
                                   J(2, "2026-12-01", "01:40", "MNQ", 25605.0, 2)])
        self.assertDup(cands[0], 2, False)

    def test_micro_and_full_size_of_one_market_is_probable_never_certain(self):
        gold = B(*round_trip("MGCG7", "sell", 3, 3650.0, 3654.2, "10:05:00", "10:20:30"))
        ti.mark_duplicates(gold, [J(1, "2026-12-01", "10:05", "GOLD", 3650.0, 3)])   # GOLD is GC in the journal
        self.assertDup(gold[0], 1, False)
        full = B(*round_trip("GCG7", "sell", 3, 3650.0, 3654.2, "10:05:00", "10:20:30"))
        ti.mark_duplicates(full, [J(2, "2026-12-01", "10:05", "Micro Gold (COMEX)", 3650.0, 3)])
        self.assertDup(full[0], 2, False)
        nasdaq = B(*round_trip("NQZ6", "buy", 2, 25600.0, 25630.5, "01:35:00", "01:52:00"))
        ti.mark_duplicates(nasdaq, [J(3, "2026-12-01", "01:35", "MNQ", 25600.0, 2)])
        self.assertDup(nasdaq[0], 3, False)

    def test_just_after_midnight_against_just_before(self):
        cands = B(*self.mnq(opened="2026-12-01 00:05:00", closed="2026-12-01 00:20:00"))
        ti.mark_duplicates(cands, [J(1, "2026-11-30", "23:55", "MNQ", 25600.0, 2)])
        self.assertDup(cands[0], 1, False)

    # -- a journal trade with no time
    def test_journal_trade_without_a_time_same_day_same_price(self):
        cands = B(*self.mnq())
        ti.mark_duplicates(cands, [J(1, "2026-12-01", "", "MNQ", 25600.0, 2)])
        self.assertDup(cands[0], 1, False)

    def test_journal_trade_without_a_time_on_another_day(self):
        for day in ("2026-11-30", "2026-12-02"):
            with self.subTest(day=day):
                cands = B(*self.mnq())
                ti.mark_duplicates(cands, [J(1, day, "", "MNQ", 25600.0, 2)])
                self.assertNew(cands[0])

    def test_journal_trade_without_a_time_or_a_price(self):
        cands = B(*self.mnq())
        ti.mark_duplicates(cands, [J(1, "2026-12-01", "", "MNQ", None, 2)])
        self.assertNew(cands[0])

    def test_journal_trade_without_a_time_and_another_price(self):
        cands = B(*self.mnq())
        ti.mark_duplicates(cands, [J(1, "2026-12-01", "", "MNQ", 25856.0, 2)])
        self.assertNew(cands[0])

    def test_imported_trade_without_a_time_against_a_timed_journal_trade(self):
        cands = B(F("MNQZ6", "buy", 2, 25600.0, "2026-12-01 00:00:00", has_time=False),
                  F("MNQZ6", "sell", 2, 25630.5, "2026-12-01 00:00:00", has_time=False))
        ti.mark_duplicates(cands, [J(1, "2026-12-01", "14:20", "MNQ", 25600.0, 2)])
        self.assertDup(cands[0], 1, False)
        cands = B(F("MNQZ6", "buy", 2, 25600.0, "2026-12-01 00:00:00", has_time=False),
                  F("MNQZ6", "sell", 2, 25630.5, "2026-12-01 00:00:00", has_time=False))
        ti.mark_duplicates(cands, [J(1, "2026-12-02", "00:05", "MNQ", 25600.0, 2)])
        self.assertNew(cands[0])

    def test_journal_trade_with_a_broken_date_is_skipped(self):
        cands = B(*self.mnq())
        ti.mark_duplicates(cands, [J(1, "not a date", "01:35", "MNQ", 25600.0, 2), J(2, "", "", "MNQ", 25600.0, 2)])
        self.assertNew(cands[0])

    # -- one journal trade, one twin
    def test_a_journal_trade_is_the_twin_of_the_closest_one_only(self):
        def cands():
            return B(*self.mnq(opened="01:35:00", closed="01:36:00", qty=1, entry=25600.0, exit_=25601.0),
                     *self.mnq(opened="01:40:00", closed="01:41:00", qty=1, entry=25605.0, exit_=25606.0))
        journal = [J(5, "2026-12-01", "01:39", "MNQ", 25604.0, 1)]
        cs = cands()
        ti.mark_duplicates(cs, journal)
        self.assertNew(cs[0])
        self.assertDup(cs[1], 5, False)
        cs = cands()
        ti.mark_duplicates(list(reversed(cs)), journal)   # whichever way round they are handed in
        self.assertNew(cs[0])
        self.assertDup(cs[1], 5, False)

    def test_two_journal_trades_two_twins(self):
        cs = B(*self.mnq(opened="01:35:00", closed="01:36:00", qty=1, entry=25600.0, exit_=25601.0),
               *self.mnq(opened="01:40:00", closed="01:41:00", qty=1, entry=25605.0, exit_=25606.0))
        ti.mark_duplicates(cs, [J(5, "2026-12-01", "01:39", "MNQ", 25604.0, 1),
                                J(6, "2026-12-01", "01:34", "MNQ", 25600.5, 1)])
        self.assertDup(cs[0], 6, False)
        self.assertDup(cs[1], 5, False)

    def test_identical_trades_on_two_accounts_and_one_journal_trade(self):
        cs = B(*self.mnq(account="A"), *self.mnq(account="B"))
        ti.mark_duplicates(cs, [J(1, "2026-12-01", "01:35", "MNQ", 25600.0, 2)])
        self.assertEqual(sorted(c.status for c in cs), [DUPLICATE, NEW], "one journal trade can only cover one of them")
        self.assertEqual(sorted(c.include for c in cs), [False, True])

    def test_the_exact_match_wins_over_a_look_alike_in_the_same_minute(self):
        cs = B(*self.mnq(opened="01:35:05", qty=1, entry=25601.0, account="B"),         # comes first, but isn't it
               *self.mnq(opened="01:35:40", account="A"))                               # 2 @ 25600: the journal's trade
        ti.mark_duplicates(cs, [J(1, "2026-12-01", "01:35", "MNQ", 25600.0, 2)])
        a = next(c for c in cs if c.account == "A")
        b = next(c for c in cs if c.account == "B")
        self.assertDup(a, 1, True)
        self.assertNew(b)

    def test_an_imported_trade_is_matched_to_the_closest_journal_trade(self):
        journal = [J(1, "2026-12-01", "01:25", "MNQ", 25605.0, 2),     # 10 minutes before
                   J(2, "2026-12-01", "01:37", "MNQ", 25605.0, 2),     # 2 minutes after: the closest
                   J(3, "2026-12-01", "01:45", "MNQ", 25605.0, 2)]     # 10 minutes after
        for order in (journal, list(reversed(journal))):
            cands = B(*self.mnq(opened="01:35:10"))
            ti.mark_duplicates(cands, order)
            self.assertDup(cands[0], 2, False)

    def test_a_certain_twin_is_preferred_to_a_look_alike_listed_first(self):
        cands = B(*self.mnq(opened="01:35:10"))
        ti.mark_duplicates(cands, [J(1, "2026-12-01", "01:35", "MNQ", 25603.0, 2),     # same minute, another price
                                   J(2, "2026-12-01", "01:35", "MNQ", 25600.0, 2)])    # same minute, size and price
        self.assertDup(cands[0], 2, True)

    def test_marking_twice_changes_nothing(self):
        cs = B(*self.mnq(opened="01:35:00", closed="01:36:00"),
               *self.mnq(opened="03:00:00", closed="03:10:00", entry=25700.0, exit_=25710.0),
               *self.mnq(opened="05:00:00", closed="05:10:00", entry=25800.0, exit_=25810.0))
        journal = [J(2, "2026-12-01", "01:35", "MNQ", 25600.0, 2), J(3, "2026-12-01", "03:07", "MNQ", 25703.0, 1)]
        ti.mark_duplicates(cs, journal)
        once = [(c.status, c.include, c.duplicate_of, c.certain, c.reason) for c in cs]
        ti.mark_duplicates(cs, journal)
        self.assertEqual([(c.status, c.include, c.duplicate_of, c.certain, c.reason) for c in cs], once)
        self.assertEqual([c.status for c in cs], [DUPLICATE, DUPLICATE, NEW])

    def test_marking_changes_nothing_about_the_trade_itself(self):
        def facts(c):
            return (c.account, c.symbol, c.direction, c.contracts, c.entry_price, c.exit_price, c.price_pnl, c.pnl,
                    c.result, c.trade_date, c.trade_time, c.exit_time, [f.key for f in c.fills])
        cs = B(*self.mnq())
        before = facts(cs[0])
        ti.mark_duplicates(cs, [J(1, "2026-12-01", "01:35", "MNQ", 25600.0, 2)])
        self.assertEqual(cs[0].status, DUPLICATE)
        self.assertEqual(facts(cs[0]), before)

    def test_a_trade_found_by_its_fills_is_not_handed_out_again(self):
        first = self.mnq(account="A")
        cs = B(*first, *self.mnq(account="B"))
        ti.mark_duplicates(cs, [J(1, "2026-12-01", "01:35", "MNQ", 25600.0, 2)], {f.key: 1 for f in first}, {})
        a = next(c for c in cs if c.account == "A")
        b = next(c for c in cs if c.account == "B")
        self.assertDup(a, 1, True)
        self.assertNew(b)

    # -- still open
    def test_an_open_position_is_never_flagged(self):
        fill = F("MNQZ6", "buy", 2, 25600.0, "01:35:00", key="open-one", order_id="9001")
        cands = B(fill)
        ti.mark_duplicates(cands, [J(1, "2026-12-01", "01:35", "MNQ", 25600.0, 2)], {"open-one": 1}, {"9001": 1})
        c = cands[0]
        self.assertEqual((c.status, c.include, c.duplicate_of, c.certain), (OPEN, False, None, False))

    def test_an_open_position_does_not_use_up_a_journal_trade(self):
        cs = B(*self.mnq(opened="01:35:00", closed="01:36:00"), F("MNQZ6", "buy", 2, 25600.0, "01:37:00"))
        ti.mark_duplicates(cs, [J(1, "2026-12-01", "01:37", "MNQ", 25600.0, 2)])
        self.assertEqual(cs[0].status, DUPLICATE)
        self.assertEqual((cs[1].status, cs[1].include), (OPEN, False))

    # -- all together
    def test_ticks_after_marking(self):
        linked = round_trip("MGCG7", "buy", 1, 3650.0, 3651.0, "09:00:00", "09:10:00")
        cs = B(*linked,                                                                      # the very same fills
               *self.mnq(opened="01:35:00", closed="01:36:00"),                              # typed by hand before
               *self.mnq(opened="03:00:00", closed="03:10:00", entry=25700.0, exit_=25710.0),   # looks like one
               *self.mnq(opened="05:00:00", closed="05:10:00", entry=25800.0, exit_=25810.0),   # new
               F("ESZ6", "buy", 1, 6000.0, "06:00:00"))                                      # still open
        journal = [J(1, "2026-12-01", "09:00", "Micro Gold (COMEX)", 3650.0, 1),
                   J(2, "2026-12-01", "01:35", "MNQ", 25600.0, 2),
                   J(3, "2026-12-01", "03:07", "MNQ", 25703.0, 1)]
        ti.mark_duplicates(cs, journal, {f.key: 1 for f in linked}, {})
        by_time = {c.trade_time: c for c in cs}
        self.assertDup(by_time["09:00"], 1, True)
        self.assertDup(by_time["01:35"], 2, True)
        self.assertDup(by_time["03:00"], 3, False)
        self.assertNew(by_time["05:00"])
        self.assertEqual((by_time["06:00"].status, by_time["06:00"].include), (OPEN, False))
        for c in cs:
            self.assertEqual(c.include, c.status == NEW, (c.trade_time, c.status))
        self.assertEqual(len({c.duplicate_of for c in cs if c.status == DUPLICATE}), 3)


class Marks(Case):
    """What the duplicate tests below share."""

    def mnq(self, opened="01:35:00", closed="01:52:00", qty=2, entry=25600.0, exit_=25630.5, **kw):
        return round_trip("MNQZ6", "buy", qty, entry, exit_, opened, closed, **kw)

    def assertNew(self, c):
        self.assertEqual((c.status, c.include, c.duplicate_of, c.certain), (NEW, True, None, False), c.reason)
        self.assertEqual(c.reason, "")

    def assertDup(self, c, trade_id, certain):
        self.assertEqual((c.status, c.include, c.duplicate_of, c.certain), (DUPLICATE, False, trade_id, certain),
                         c.reason)
        self.assertTrue(c.reason)


# ---- how a flag names the journal trade: by its date and time, never by its number ---------------------------------

class TestReasons(Marks):
    def test_the_very_same_fills(self):
        fills = self.mnq()
        cands = B(*fills)
        ti.mark_duplicates(cands, [J(7, "2026-12-01", "01:35", "MNQ", 25600.0, 2)], {f.key: 7 for f in fills}, {})
        self.assertDup(cands[0], 7, True)
        self.assertEqual(cands[0].reason,
                         "already in your journal: the trade of 1 Dec 2026, 1:35 am has these exact fills")

    def test_some_of_the_fills(self):
        fills = [F("MNQZ6", "buy", 1, 25600.0, "01:35:00", key="a"), F("MNQZ6", "buy", 1, 25601.0, "01:36:00", key="b"),
                 F("MNQZ6", "sell", 2, 25610.0, "01:40:00", key="c")]
        cands = B(*fills)
        ti.mark_duplicates(cands, [J(7, "2026-12-01", "01:35", "MNQ", 25600.0, 1)], {"a": 7}, {})
        self.assertDup(cands[0], 7, False)
        self.assertEqual(cands[0].reason, "some of these fills are already on the trade of 1 Dec 2026, 1:35 am")

    def test_same_time_size_and_entry_price(self):
        cands = B(*self.mnq(opened="01:35:10", closed="01:52:40"))
        ti.mark_duplicates(cands, [J(31, "2026-12-01", "01:35", "MNQ", 25600.0, 2)])
        self.assertDup(cands[0], 31, True)
        self.assertEqual(cands[0].reason,
                         "already in your journal: the trade of 1 Dec 2026, 1:35 am has the same time, size and "
                         "entry price")

    def test_a_look_alike(self):
        cands = B(*self.mnq(opened="01:35:10", closed="01:52:40"))
        ti.mark_duplicates(cands, [J(31, "2026-12-01", "01:33", "MNQ", 25601.0, 2)])
        self.assertDup(cands[0], 31, False)
        self.assertEqual(cands[0].reason,
                         "looks like the trade of 1 Dec 2026, 1:33 am already in your journal (same market, about "
                         "the same time)")

    def test_the_time_is_written_the_way_the_journal_shows_it(self):
        for day, time, opened, want in (("2026-12-01", "13:05", "2026-12-01 13:05:20", "1 Dec 2026, 1:05 pm"),
                                        ("2026-12-01", "12:00", "2026-12-01 12:00:00", "1 Dec 2026, 12:00 pm"),
                                        ("2026-12-01", "00:10", "2026-12-01 00:10:30", "1 Dec 2026, 12:10 am"),
                                        ("2026-11-17", "09:07", "2026-11-17 09:07:00", "17 Nov 2026, 9:07 am"),
                                        ("2026-12-10", "23:59", "2026-12-10 23:59:59", "10 Dec 2026, 11:59 pm")):
            with self.subTest(time=time):
                closed = (T(opened) + timedelta(minutes=5)).isoformat(sep=" ")
                cands = B(*self.mnq(opened=opened, closed=closed))
                ti.mark_duplicates(cands, [J(4321, day, time, "MNQ", 25600.0, 2)])
                self.assertDup(cands[0], 4321, True)
                self.assertEqual(cands[0].reason, f"already in your journal: the trade of {want} has the same time, "
                                                  "size and entry price")

    def test_no_reason_ever_shows_a_trade_number(self):
        linked = round_trip("MGCG7", "buy", 1, 3650.0, 3651.0, "09:00:00", "09:10:00")
        part = [F("ESZ6", "buy", 1, 6000.0, "07:00:00", key="p1"), F("ESZ6", "sell", 1, 6001.0, "07:05:00", key="p2")]
        cs = B(*linked, *part, *self.mnq(opened="01:35:00", closed="01:36:00"),
               *self.mnq(opened="03:00:00", closed="03:10:00", entry=25700.0, exit_=25710.0))
        journal = [J(4711, "2026-12-01", "09:00", "Micro Gold (COMEX)", 3650.0, 1),
                   J(4712, "2026-12-01", "01:35", "MNQ", 25600.0, 2),
                   J(4713, "2026-12-01", "03:07", "MNQ", 25703.0, 1),
                   J(4714, "2026-12-01", "", "ES", 6000.0, 1)]             # typed in without a time
        ti.mark_duplicates(cs, journal, {**{f.key: 4711 for f in linked}, "p1": 4714}, {})
        self.assertEqual(sorted(c.duplicate_of for c in cs), [4711, 4712, 4713, 4714])
        for c in cs:
            self.assertNotRegex(c.reason, r"#|471\d", c.reason)
            self.assertIn("the trade of 1 Dec 2026", c.reason)
        untimed = next(c for c in cs if c.duplicate_of == 4714)
        self.assertEqual(untimed.reason, "some of these fills are already on the trade of 1 Dec 2026")


# ---- "certain by time" needs the very same minute -------------------------------------------------------------------

class TestSameMinute(Marks):
    def test_any_second_of_the_journals_minute_is_certain(self):
        for opened in ("01:35:00", "01:35:10", "01:35:59"):
            with self.subTest(opened=opened):
                cands = B(*self.mnq(opened=opened))
                ti.mark_duplicates(cands, [J(1, "2026-12-01", "01:35", "MNQ", 25600.0, 2)])
                self.assertDup(cands[0], 1, True)

    def test_the_minute_after_or_before_is_only_a_look_alike(self):
        # used to be "certain" up to a minute and a half away, with a reason that said "the same time"
        for opened, journal_time in (("01:35:10", "01:36"), ("01:35:59", "01:36"), ("01:35:00", "01:34"),
                                     ("01:35:40", "01:34"), ("01:35:10", "01:37")):
            with self.subTest(opened=opened, journal_time=journal_time):
                cands = B(*self.mnq(opened=opened))
                ti.mark_duplicates(cands, [J(1, "2026-12-01", journal_time, "MNQ", 25600.0, 2)])
                self.assertDup(cands[0], 1, False)
                self.assertTrue(cands[0].reason.startswith("looks like the trade of 1 Dec 2026, "), cands[0].reason)
                self.assertNotIn("same time, size", cands[0].reason)

    def test_the_same_minute_without_a_size_in_the_journal_is_certain(self):
        cands = B(*self.mnq(opened="01:35:30"))
        ti.mark_duplicates(cands, [J(1, "2026-12-01", "01:35", "MNQ", 25600.0, None)])
        self.assertDup(cands[0], 1, True)

    def test_a_dateless_import_is_never_certain_by_time(self):
        cands = B(F("MNQZ6", "buy", 2, 25600.0, "2026-12-01 00:00:00", has_time=False),
                  F("MNQZ6", "sell", 2, 25630.5, "2026-12-01 00:00:00", has_time=False))
        ti.mark_duplicates(cands, [J(1, "2026-12-01", "00:00", "MNQ", 25600.0, 2)])   # journal: midnight sharp
        self.assertDup(cands[0], 1, False)


# ---- which look-alike: the price decides first, then the time --------------------------------------------------------

class TestRanking(Marks):
    def scalps(self, first, second):
        """Two one-lot MNQ scalps: (opened, entry price) each, closed a minute later one point up."""
        out = []
        for opened, entry in (first, second):
            closed = (T(opened) + timedelta(minutes=1)).strftime("%H:%M:%S")
            out += self.mnq(opened=opened, closed=closed, qty=1, entry=entry, exit_=entry + 1)
        return out

    def test_the_exact_price_beats_the_closer_time(self):
        # journal: one hand-typed trade at 10:05, entry 25604. The file has scalp A at 10:02:10 (3 minutes away,
        # 3 points off) and scalp B at 10:09:00 (4 minutes away, the very price). B is the one in the journal.
        journal = [J(1, "2026-12-01", "10:05", "MNQ", 25604.0)]
        for flip in (False, True):
            with self.subTest(handed_in_backwards=flip):
                a, b = B(*self.scalps(("10:02:10", 25601.0), ("10:09:00", 25604.0)))
                ti.mark_duplicates([b, a] if flip else [a, b], journal)
                self.assertNew(a)
                self.assertDup(b, 1, False)

    def test_the_nearer_price_beats_the_closer_time(self):
        # A: 1 minute away, 3 points off.  B: 7 minutes away, 1 point off.
        a, b = B(*self.scalps(("10:04:00", 25601.0), ("10:12:00", 25603.0)))
        ti.mark_duplicates([a, b], [J(1, "2026-12-01", "10:05", "MNQ", 25604.0)])
        self.assertNew(a)
        self.assertDup(b, 1, False)

    def test_the_same_price_leaves_it_to_the_time(self):
        # both at 25604: A 3 minutes before, B 4 minutes after
        a, b = B(*self.scalps(("10:02:10", 25604.0), ("10:09:00", 25604.0)))
        ti.mark_duplicates([b, a], [J(1, "2026-12-01", "10:05", "MNQ", 25604.0)])
        self.assertDup(a, 1, False)
        self.assertNew(b)

    def test_no_price_in_the_journal_leaves_it_to_the_time(self):
        a, b = B(*self.scalps(("10:02:10", 25601.0), ("10:09:00", 25604.0)))
        ti.mark_duplicates([b, a], [J(1, "2026-12-01", "10:05", "MNQ", None)])
        self.assertDup(a, 1, False)
        self.assertNew(b)

    def test_an_imported_trade_takes_the_journal_trade_with_the_nearest_price(self):
        journal = [J(1, "2026-12-01", "01:36", "MNQ", 25605.0, 2),     # 1 minute away, 5 points off
                   J(2, "2026-12-01", "01:44", "MNQ", 25600.5, 2)]     # 9 minutes away, half a point off
        for order in (journal, list(reversed(journal))):
            cands = B(*self.mnq(opened="01:35:10"))
            ti.mark_duplicates(cands, order)
            self.assertDup(cands[0], 2, False)

    def test_two_journal_trades_two_scalps_each_gets_its_own_price(self):
        a, b = B(*self.scalps(("10:02:10", 25601.0), ("10:09:00", 25604.0)))
        ti.mark_duplicates([a, b], [J(1, "2026-12-01", "10:05", "MNQ", 25604.0),
                                    J(2, "2026-12-01", "10:06", "MNQ", 25601.0)])
        self.assertDup(a, 2, False)
        self.assertDup(b, 1, False)


# ---- a look-alike on another journal account is another trade ------------------------------------------------------

class TestAccounts(Marks):
    """A trade copier puts the same trade on two accounts at the same second and price."""

    def copy(self, account):
        return round_trip("MNQZ6", "buy", 1, 25600.0, 25610.0, "10:00:05", "10:05:00", account=account)

    def journal(self, account_id=1, trade_id=1):
        return J(trade_id, "2026-12-01", "10:00", "MNQ", 25600.0, 1, account_id=account_id)

    def test_the_twin_on_another_account_is_new(self):
        cands = B(*self.copy("DEMO-50K-02"))
        ti.mark_duplicates(cands, [self.journal(account_id=1)], {}, {}, {"DEMO-50K-02": 2})
        self.assertNew(cands[0])

    def test_the_twin_on_the_account_it_is_saved_to_is_a_duplicate(self):
        cands = B(*self.copy("DEMO-50K-02"))
        ti.mark_duplicates(cands, [self.journal(account_id=2)], {}, {}, {"DEMO-50K-02": 2})
        self.assertDup(cands[0], 1, True)

    def test_a_look_alike_on_another_account_is_new_too(self):
        cands = B(*self.copy("DEMO-50K-02"))
        look_alike = J(1, "2026-12-01", "10:07", "MNQ", 25603.0, 1, account_id=1)
        ti.mark_duplicates(cands, [look_alike], {}, {}, {"DEMO-50K-02": 2})
        self.assertNew(cands[0])
        cands = B(*self.copy("DEMO-50K-02"))
        ti.mark_duplicates(cands, [look_alike], {}, {}, {"DEMO-50K-02": 1})
        self.assertDup(cands[0], 1, False)

    def test_without_an_account_choice_the_account_is_not_looked_at(self):
        for account_ids in (None, {}, {"SOME-OTHER-ACCOUNT": 2}):
            with self.subTest(account_ids=account_ids):
                cands = B(*self.copy("DEMO-50K-02"))
                ti.mark_duplicates(cands, [self.journal(account_id=1)], {}, {}, account_ids)
                self.assertDup(cands[0], 1, True)

    def test_a_journal_trade_without_an_account_can_still_be_the_twin(self):
        cands = B(*self.copy("DEMO-50K-02"))
        ti.mark_duplicates(cands, [self.journal(account_id=None)], {}, {}, {"DEMO-50K-02": 2})
        self.assertDup(cands[0], 1, True)

    def test_a_file_without_an_account_column(self):
        cands = B(*self.copy(""))
        ti.mark_duplicates(cands, [self.journal(account_id=1)], {}, {}, {"": 2})
        self.assertNew(cands[0])
        cands = B(*self.copy(""))
        ti.mark_duplicates(cands, [self.journal(account_id=1)], {}, {}, {"": 1})
        self.assertDup(cands[0], 1, True)

    def test_both_copies_in_one_file_only_the_one_on_the_journals_account_is_flagged(self):
        for flagged, other in (("A", "B"), ("B", "A")):
            with self.subTest(journal_account=flagged):
                cs = B(*self.copy("A"), *self.copy("B"))
                ids = {"A": 1, "B": 2}
                ti.mark_duplicates(cs, [self.journal(account_id=ids[flagged])], {}, {}, ids)
                by = {c.account: c for c in cs}
                self.assertDup(by[flagged], 1, True)
                self.assertNew(by[other])

    def test_both_copies_already_in_the_journal_each_finds_its_own(self):
        journal = [self.journal(account_id=2, trade_id=20), self.journal(account_id=1, trade_id=10)]
        for order in (journal, list(reversed(journal))):
            cs = B(*self.copy("A"), *self.copy("B"))
            ti.mark_duplicates(cs, order, {}, {}, {"A": 1, "B": 2})
            by = {c.account: c for c in cs}
            self.assertDup(by["A"], 10, True)
            self.assertDup(by["B"], 20, True)

    def test_the_very_same_fills_are_found_whatever_the_account(self):
        fills = self.copy("DEMO-50K-02")
        cands = B(*fills)
        ti.mark_duplicates(cands, [self.journal(account_id=1)], {f.key: 1 for f in fills}, {}, {"DEMO-50K-02": 2})
        self.assertDup(cands[0], 1, True)
        self.assertIn("has these exact fills", cands[0].reason)

    def test_the_very_same_orders_are_found_whatever_the_account(self):
        fills = [F("MNQZ6", "buy", 1, 25600.0, "10:00:05", order_id="9001", account="DEMO-50K-02"),
                 F("MNQZ6", "sell", 1, 25610.0, "10:05:00", order_id="9002", account="DEMO-50K-02")]
        cands = B(*fills)
        stored = {"9001": [ti.Linked(1, "tv:1", "MNQ", "buy", T("10:00:05"))],
                  "9002": [ti.Linked(1, "tv:2", "MNQ", "sell", T("10:05:00"))]}
        ti.mark_duplicates(cands, [self.journal(account_id=1)], {}, stored, {"DEMO-50K-02": 2})
        self.assertDup(cands[0], 1, True)


# ---- order numbers: only together with the market, the side, the reversal half and the time ---------------------------

class TestOrderLinks(Marks):
    def trade(self, day="2026-12-01", orders=("1001", "1002"), symbol="MNQZ6"):
        return [F(symbol, "buy", 2, 25600.0, f"{day} 01:35:00", order_id=orders[0]),
                F(symbol, "sell", 2, 25630.5, f"{day} 01:52:00", order_id=orders[1])]

    def stored(self, trade_id=5, day="2026-12-01", root="MNQ", sides=("buy", "sell"), shift=timedelta(0),
               orders=("1001", "1002")):
        return {orders[0]: [ti.Linked(trade_id, "old:in", root, sides[0], T(f"{day} 01:35:00") + shift)],
                orders[1]: [ti.Linked(trade_id, "old:out", root, sides[1], T(f"{day} 01:52:00") + shift)]}

    def test_linked_has_the_fields_links_fills_in(self):
        one = ti.Linked(5, "tv:1", "MNQ", "buy", T("01:35:00"))
        self.assertEqual((one.trade_id, one.key, one.root, one.side, one.at), (5, "tv:1", "MNQ", "buy", T("01:35:00")))

    def test_the_same_orders_of_the_same_fills_are_a_certain_duplicate(self):
        cands = B(*self.trade())
        ti.mark_duplicates(cands, [J(5, "2026-12-01", "01:35", "MNQ", 25600.0, 2)], {}, self.stored())
        self.assertDup(cands[0], 5, True)
        self.assertEqual(cands[0].reason,
                         "already in your journal: the trade of 1 Dec 2026, 1:35 am has these exact fills")

    def test_a_few_minutes_apart_still_counts(self):
        for shift in (timedelta(minutes=9), timedelta(minutes=-9), timedelta(seconds=40)):
            with self.subTest(shift=shift):
                cands = B(*self.trade())
                ti.mark_duplicates(cands, [], {}, self.stored(shift=shift))
                self.assertDup(cands[0], 5, True)

    def test_more_than_ten_minutes_apart_does_not_count(self):
        for shift in (timedelta(minutes=11), timedelta(minutes=-11), timedelta(hours=3)):
            with self.subTest(shift=shift):
                cands = B(*self.trade())
                ti.mark_duplicates(cands, [], {}, self.stored(shift=shift))
                self.assertNew(cands[0])

    def test_a_later_file_whose_numbers_start_again_is_new(self):
        # the journal already holds a trade of 20 Nov imported from a file whose ID column ran 1001, 1002
        cands = B(*self.trade(day="2026-12-01"))
        ti.mark_duplicates(cands, [J(5, "2026-11-20", "01:35", "MNQ", 25480.0, 2)], {}, self.stored(day="2026-11-20"))
        self.assertNew(cands[0])

    def test_a_number_a_spreadsheet_rounded_does_not_tie_every_trade_to_the_first(self):
        # every order of a re-saved file reads 6.91644E+11. Four fills of 21 Oct are stored under it (trades 3, 4).
        mangled = "6.91644E+11"
        stored = {mangled: [ti.Linked(3, "x1", "MNQ", "buy", T("2026-10-21 00:40:00")),
                            ti.Linked(3, "x2", "MNQ", "sell", T("2026-10-21 00:45:00")),
                            ti.Linked(4, "x3", "MNQ", "buy", T("2026-10-21 00:52:00")),
                            ti.Linked(4, "x4", "MNQ", "sell", T("2026-10-21 00:58:00"))]}
        journal = [J(3, "2026-10-21", "00:40", "MNQ", 25300.0, 2), J(4, "2026-10-21", "00:52", "MNQ", 25310.0, 2)]
        cands = B(*self.trade(day="2026-10-22", orders=(mangled, mangled)),
                  *self.trade(day="2026-10-27", orders=(mangled, mangled)),
                  *self.trade(day="2026-12-01", orders=(mangled, mangled)))
        ti.mark_duplicates(cands, journal, {}, stored)
        self.assertEqual(len(cands), 3)
        for c in cands:
            self.assertNew(c)

    def test_the_same_number_in_another_market_does_not_count(self):
        cands = B(*self.trade())
        ti.mark_duplicates(cands, [], {}, self.stored(root="MGC"))
        self.assertNew(cands[0])

    def test_the_same_number_on_the_other_side_does_not_count(self):
        cands = B(*self.trade())
        ti.mark_duplicates(cands, [], {}, self.stored(sides=("sell", "buy")))
        self.assertNew(cands[0])

    def test_one_agreeing_order_out_of_two_is_some_of_the_fills(self):
        cands = B(*self.trade())
        stored = self.stored()
        stored["1002"] = [ti.Linked(5, "old:out", "MGC", "sell", T("01:52:00"))]     # another market: doesn't count
        ti.mark_duplicates(cands, [J(5, "2026-12-01", "01:35", "MNQ", 25600.0, 2)], {}, stored)
        self.assertDup(cands[0], 5, False)
        self.assertEqual(cands[0].reason, "some of these fills are already on the trade of 1 Dec 2026, 1:35 am")

    def test_the_stored_fill_that_agrees_is_picked_among_several_under_one_number(self):
        cands = B(*self.trade())
        stored = {"1001": [ti.Linked(3, "g:1", "MGC", "buy", T("01:35:00")),               # gold: no
                           ti.Linked(4, "g:2", "MNQ", "buy", T("2026-11-20 01:35:00")),    # days ago: no
                           ti.Linked(8, "g:3", "MNQ", "buy", T("01:35:00"))],              # this one
                  "1002": [ti.Linked(8, "g:4", "MNQ", "sell", T("01:52:00"))]}
        ti.mark_duplicates(cands, [], {}, stored)
        self.assertDup(cands[0], 8, True)

    def test_a_bare_trade_id_is_taken_on_trust(self):
        cands = B(*self.trade(day="2026-12-01"))
        ti.mark_duplicates(cands, [], {}, {"1001": 5, "1002": 5})
        self.assertDup(cands[0], 5, True)

    def test_the_fill_key_wins_over_the_order_number(self):
        fills = self.trade()
        cands = B(*fills)
        ti.mark_duplicates(cands, [], {f.key: 9 for f in fills}, self.stored(trade_id=5))
        self.assertDup(cands[0], 9, True)

    # -- reversals: both halves of the reversing fill carry the same order number
    def reversal(self, closed: bool = True):
        fills = [F("MNQZ6", "buy", 2, 25900.0, "01:30:00", key="in", order_id="9001"),
                 F("MNQZ6", "sell", 4, 25910.0, "01:40:00", key="flip", order_id="9002")]
        if closed:
            fills.append(F("MNQZ6", "buy", 2, 25895.0, "01:55:00", key="out", order_id="9003"))
        return fills

    LONG_KEYS = {"in": 1, "flip/close": 1}                                    # as the import stored the long
    LONG_ORDERS = {"9001": [ti.Linked(1, "in", "MNQ", "buy", T("01:30:00"))],
                   "9002": [ti.Linked(1, "flip/close", "MNQ", "sell", T("01:40:00"))]}
    SHORT_KEYS = {"flip/open": 2, "out": 2}
    SHORT_ORDERS = {"9002": [ti.Linked(2, "flip/open", "MNQ", "sell", T("01:40:00"))],
                    "9003": [ti.Linked(2, "out", "MNQ", "buy", T("01:55:00"))]}

    def test_the_second_leg_is_new_after_the_first_was_imported_while_it_was_still_open(self):
        # download 1: Buy 2 (9001), Sell 4 (9002): the long is imported, the short is still open
        first, still_open = B(*self.reversal(closed=False))
        self.assertEqual((first.status, still_open.status), (NEW, OPEN))
        self.assertEqual(sorted(f.key for f in first.fills), sorted(self.LONG_KEYS))
        # download 2 has the closing Buy 2 (9003) as well
        long, short = B(*self.reversal())
        ti.mark_duplicates([long, short], [J(1, "2026-12-01", "01:30", "MNQ", 25900.0, 2)],
                           dict(self.LONG_KEYS), dict(self.LONG_ORDERS))
        self.assertDup(long, 1, True)
        self.assertNew(short)

    def test_the_first_leg_is_new_when_only_the_second_is_in_the_journal(self):
        # both were imported, then the long was deleted from the journal
        long, short = B(*self.reversal())
        ti.mark_duplicates([long, short], [J(2, "2026-12-01", "01:40", "MNQ", 25910.0, 2)],
                           dict(self.SHORT_KEYS), dict(self.SHORT_ORDERS))
        self.assertNew(long)
        self.assertDup(short, 2, True)

    def test_each_leg_finds_its_own_trade_by_order_number(self):
        # the same fills under other keys (as another download of them might carry), the same order numbers
        fills = self.reversal()
        for f, key in zip(fills, ("x1", "x2", "x3")):
            f.key = key
        long, short = B(*fills)
        orders = {"9001": self.LONG_ORDERS["9001"], "9002": self.LONG_ORDERS["9002"] + self.SHORT_ORDERS["9002"],
                  "9003": self.SHORT_ORDERS["9003"]}
        for flip in (False, True):
            if flip:
                orders["9002"] = list(reversed(orders["9002"]))
                long, short = B(*[F("MNQZ6", f.side, f.qty, f.price, f.at, key=f.key, order_id=f.order_id)
                                  for f in fills])
            ti.mark_duplicates([long, short], [], {}, orders)
            self.assertDup(long, 1, True)
            self.assertDup(short, 2, True)

    # The short's opening fill "s2" has the order number, market, side and second of the stored fill "s1", and
    # neither key ends in /open or /close. But "s1" is in this very file under its own key (on the long): a stored
    # fill that the file holds by key can't also be another fill of the file.
    def test_an_order_filled_in_two_parts_the_first_flattens_the_second_opens(self):
        # Sell 4 (9002) came as two fills of 2: "s1" closes the long, "s2" opens the short. No fill is split.
        def fills(closed):
            out = [F("MNQZ6", "buy", 2, 25900.0, "01:30:00", key="in", order_id="9001"),
                   F("MNQZ6", "sell", 2, 25910.0, "01:40:00", key="s1", order_id="9002", seq=1),
                   F("MNQZ6", "sell", 2, 25910.0, "01:40:00", key="s2", order_id="9002", seq=2)]
            return out + ([F("MNQZ6", "buy", 2, 25895.0, "01:55:00", key="out", order_id="9003")] if closed else [])
        first, still_open = B(*fills(False))
        self.assertEqual((first.status, [f.key for f in first.fills], still_open.status), (NEW, ["in", "s1"], OPEN))
        keys = {"in": 1, "s1": 1}                                             # the long, as it was imported
        orders = {"9001": [ti.Linked(1, "in", "MNQ", "buy", T("01:30:00"))],
                  "9002": [ti.Linked(1, "s1", "MNQ", "sell", T("01:40:00"))]}
        long, short = B(*fills(True))
        ti.mark_duplicates([long, short], [J(1, "2026-12-01", "01:30", "MNQ", 25900.0, 2)], keys, orders)
        self.assertDup(long, 1, True)
        self.assertNew(short)   # its fill "s2" is not the stored "s1": that one is in this file under its own key


# ---- a contract whose fills don't add up -----------------------------------------------------------------------------

class TestDoubt(Case):
    """The row of a fill couldn't be read (a Problem that still names its contract): the trades built around the
    hole may be wrong, whether the contract's other fills end flat or not."""

    def fills(self, account=""):
        # what really happened:  09:00 long +5 points | 10:00 long, closed 10:05 (THAT row can't be read) |
        #                        11:00 short, covered 11:05 | 12:00 long, sold 12:05
        return [F("MNQZ6", "buy", 1, 25000.0, "09:00:00", line=2, account=account),
                F("MNQZ6", "sell", 1, 25005.0, "09:05:00", line=3, account=account),
                F("MNQZ6", "buy", 1, 25000.0, "10:00:00", line=4, account=account),
                # line 5: Sell 1 at 10:05, price "n/a"
                F("MNQZ6", "sell", 1, 25010.0, "11:00:00", line=6, account=account),
                F("MNQZ6", "buy", 1, 25030.0, "11:05:00", line=7, account=account),
                F("MNQZ6", "buy", 1, 25000.0, "12:00:00", line=8, account=account),
                F("MNQZ6", "sell", 1, 25020.0, "12:05:00", line=9, account=account)]

    def hole(self, account="", symbol="MNQZ6", at="10:05:00"):
        return ti.Problem(5, "no price", "raw text of line 5", account, symbol, T(at) if at else None)

    def build(self, problems=None, fills=None):
        p = parsed(self.fills() if fills is None else fills, rows=8,
                   problems=[self.hole()] if problems is None else problems)
        return p, ti.build(p)

    def test_problem_carries_where_the_row_belonged(self):
        plain = ti.Problem(9, "no quantity", "x")
        self.assertEqual((plain.account, plain.symbol, plain.at), ("", "", None))
        placed = self.hole(account="A")
        self.assertEqual((placed.line, placed.reason, placed.account, placed.symbol, placed.at),
                         (5, "no price", "A", "MNQZ6", T("10:05:00")))

    def test_the_trade_built_across_the_hole_is_doubtful_and_unticked(self):
        _p, cands = self.build()
        # without line 5 the 10:00 buy is "closed" by the 11:00 sell, and everything after it is off by one:
        # the 11:05 buy opens a "long", the 12:00 buy adds to it (2), the 12:05 sell leaves 1 open
        self.assertEqual([(c.trade_time, c.direction, c.contracts, c.status, c.include) for c in cands],
                         [("09:00", "long", 1, NEW, True),
                          ("10:00", "long", 1, DOUBT, False),
                          ("11:05", "long", 2, OPEN, False)])
        self.assertEqual((cands[1].exit_time, cands[1].entry_price, cands[1].exit_price), ("11:00", 25000.0, 25010.0))
        doubt = cands[1]
        self.assertEqual((doubt.duplicate_of, doubt.certain), (None, False))
        self.assertIn("row 5", doubt.reason)
        self.assertIn("MNQZ6", doubt.reason)
        self.assertIn("may be wrong", doubt.reason)
        self.assertMoney(doubt.price_pnl, 20.0)   # what the file seems to say: 10 points x $2 (it stays visible)

    def test_no_does_not_end_flat_note_when_the_unreadable_row_explains_it(self):
        p, _cands = self.build()
        self.assertEqual(p.notes, [])

    def test_trades_finished_before_the_hole_stay_new(self):
        _p, cands = self.build()
        self.assertEqual((cands[0].status, cands[0].include, cands[0].reason), (NEW, True, ""))

    def test_a_hole_without_a_time_puts_every_trade_of_the_contract_in_doubt(self):
        _p, cands = self.build(problems=[self.hole(at=None)])
        self.assertEqual([(c.status, c.include) for c in cands], [(DOUBT, False), (DOUBT, False), (OPEN, False)])

    def test_a_contract_that_still_ends_flat_is_not_doubted_when_the_hole_is_in_no_trade(self):
        # the unreadable row (10:05) was something that didn't change the position: it lies between two trades
        fills = self.fills()[:2] + self.fills()[3:5]
        p, cands = self.build(fills=fills)
        self.assertEqual([(c.trade_time, c.status, c.include) for c in cands],
                         [("09:00", NEW, True), ("11:00", NEW, True)])
        self.assertEqual(p.notes, [])

    def test_only_that_contract_and_that_account_are_doubted(self):
        fills = (self.fills(account="A")
                 + round_trip("MGCG7", "buy", 1, 3650.0, 3651.0, "10:30:00", "11:30:00", account="A")
                 + round_trip("MNQZ6", "buy", 1, 25000.0, 25010.0, "10:30:00", "11:30:00", account="B"))
        p = parsed(fills, problems=[self.hole(account="A")])
        cands = ti.build(p)
        self.assertEqual(sorted((c.account, c.symbol, c.trade_time, c.status) for c in cands),
                         [("A", "MGCG7", "10:30", NEW), ("A", "MNQZ6", "09:00", NEW), ("A", "MNQZ6", "10:00", DOUBT),
                          ("A", "MNQZ6", "11:05", OPEN), ("B", "MNQZ6", "10:30", NEW)])

    def test_an_unreadable_row_of_another_contract_or_account_explains_nothing(self):
        for problem in (self.hole(symbol="MGCG7"), self.hole(account="B")):
            with self.subTest(problem=problem):
                p, cands = self.build(problems=[problem])
                self.assertEqual([(c.trade_time, c.status, c.include) for c in cands],
                                 [("09:00", NEW, True), ("10:00", NEW, True), ("11:05", OPEN, False)])
                self.assertEqual(len(p.notes), 1, p.notes)
                self.assertTrue(p.notes[0].startswith("MNQZ6 doesn’t end flat in this file"), p.notes[0])

    # -- a row that doesn't even name its contract can't be tied to a trade: the file says so, once
    def test_a_row_with_no_contract_is_named_in_a_note(self):
        p, cands = self.build(problems=[ti.Problem(5, "no price", "raw")])
        self.assertEqual([(c.trade_time, c.status, c.include) for c in cands],
                         [("09:00", NEW, True), ("10:00", NEW, True), ("11:05", OPEN, False)])
        self.assertEqual(len(p.notes), 2, p.notes)
        self.assertTrue(p.notes[0].startswith("MNQZ6 doesn’t end flat in this file"), p.notes[0])
        self.assertEqual(p.notes[1], "Row 5 couldn’t be read well enough to tell which contract it belongs to, so if "
                                     "it was part of a trade, that trade is short of it. Check the trades near that "
                                     "row against what you remember.")
        ti.build(p)
        self.assertEqual(len(p.notes), 2, "said once, however often it is built")

    def test_several_rows_with_no_contract_share_one_note(self):
        fills = round_trip("MNQZ6", "buy", 1, 25000.0, 25010.0, "10:00:00", "10:05:00")
        for lines, start in (([4, 9], "Rows 4 and 9 couldn’t be read well enough to tell which contract they belong "
                                      "to, so if they were part of a trade, that trade is short of them."),
                             ([4, 9, 12, 30], "Rows 4, 9 and 2 more couldn’t be read well enough")):
            p = parsed(fills, problems=[ti.Problem(n, "has 2 columns, the header has 5") for n in lines])
            cands = ti.build(p)
            self.assertEqual([(c.status, c.include) for c in cands], [(NEW, True)])
            self.assertEqual(len(p.notes), 1, p.notes)
            self.assertTrue(p.notes[0].startswith(start), p.notes[0])
            self.assertTrue(p.notes[0].endswith("Check the trades near those rows against what you remember."))

    def test_no_such_note_when_the_file_has_no_trade_to_check(self):
        for fills in ([], [F("MNQZ6", "buy", 1, 25000.0, "10:00:00")]):       # nothing, or only a position still open
            p = parsed(fills, problems=[ti.Problem(5, "no price", "raw")])
            ti.build(p)
            self.assertFalse(any("which contract" in n for n in p.notes), p.notes)

    # -- the contract still ends flat, and a trade is short of a row all the same
    def scaled(self):
        #  09:00 long 1, out 09:05 | 10:00 long 2 and 10:01 long 1 (THAT row, 5, can't be read), out 10:05 (the
        #  third contract's sale went with its row) | 11:00 short 1, covered 11:05
        return (round_trip("MNQZ6", "buy", 1, 25000.0, 25005.0, "09:00:00", "09:05:00")
                + round_trip("MNQZ6", "buy", 2, 25000.0, 25010.0, "10:00:00", "10:05:00")
                + round_trip("MNQZ6", "sell", 1, 25010.0, 25000.0, "11:00:00", "11:05:00"))

    def paired_hole(self, opened="10:01:00", closed="10:05:00", line=5, symbol="MNQZ6", account=""):
        return ti.Problem(line, "no quantity", "raw", account, symbol, T(opened), T(closed))

    def test_a_trade_short_of_a_paired_row_is_doubtful_though_it_looks_complete(self):
        p = parsed(self.scaled(), problems=[self.paired_hole()])
        cands = ti.build(p)
        self.assertEqual([(c.trade_time, c.contracts, c.status, c.include) for c in cands],
                         [("09:00", 1, NEW, True), ("10:00", 2, DOUBT, False), ("11:00", 1, NEW, True)])
        self.assertEqual(cands[1].reason,
                         "MNQZ6 row 5 couldn’t be read and falls within this trade, so this trade may be wrong (too "
                         "few contracts, too little P/L): check it before ticking it")
        self.assertMoney(cands[1].price_pnl, 40.0)      # what is left of it: 10 points x 2 x $2
        self.assertEqual(p.notes, [], "the row is in the list of rows that couldn’t be read; nothing more to say")
        self.assertEqual((cands[0].reason, cands[2].reason), ("", ""))

    def test_a_row_only_has_to_touch_the_trade(self):
        # open before the trade and closed in its first second | opened in its last second | all around it
        for opened, closed in (("09:58:00", "10:00:00"), ("10:05:00", "10:07:00"), ("09:59:00", "10:06:00")):
            with self.subTest(opened=opened, closed=closed):
                cands = ti.build(parsed(self.scaled(), problems=[self.paired_hole(opened, closed)]))
                self.assertEqual([c.status for c in cands], [NEW, DOUBT, NEW])
        for opened, closed in (("09:05:01", "09:59:59"), ("10:05:01", "10:59:59"), ("12:00:00", "12:01:00")):
            with self.subTest(opened=opened, closed=closed):      # between two trades, or after the last
                cands = ti.build(parsed(self.scaled(), problems=[self.paired_hole(opened, closed)]))
                self.assertEqual([c.status for c in cands], [NEW, NEW, NEW])

    def test_a_row_that_was_open_across_two_trades_puts_both_in_doubt(self):
        # without the row that held from 10:02 to 11:02 the 10:00 and the 11:00 trade look like two
        cands = ti.build(parsed(self.scaled(), problems=[self.paired_hole("10:02:00", "11:02:00")]))
        self.assertEqual([c.status for c in cands], [NEW, DOUBT, DOUBT])
        self.assertEqual([c.include for c in cands], [True, False, False])

    def test_two_rows_within_one_trade_are_both_named(self):
        problems = [self.paired_hole(), self.paired_hole("10:02:00", "10:04:00", line=9)]
        cands = ti.build(parsed(self.scaled(), problems=problems))
        self.assertEqual([c.status for c in cands], [NEW, DOUBT, NEW])
        self.assertTrue(cands[1].reason.startswith("MNQZ6 rows 5 and 9 couldn’t be read and fall within this trade,"),
                        cands[1].reason)

    def test_a_row_whose_time_is_not_known_puts_every_trade_of_the_contract_in_doubt(self):
        fills = self.scaled() + round_trip("MGCG7", "buy", 1, 3650.0, 3651.0, "10:00:00", "10:05:00")
        cands = ti.build(parsed(fills, problems=[ti.Problem(5, "can’t read the bought time “x”", "raw", "", "MNQZ6")]))
        self.assertEqual(sorted((c.symbol, c.trade_time, c.status, c.include) for c in cands),
                         [("MGCG7", "10:00", NEW, True), ("MNQZ6", "09:00", DOUBT, False),
                          ("MNQZ6", "10:00", DOUBT, False), ("MNQZ6", "11:00", DOUBT, False)])
        mnq = [c for c in cands if c.symbol == "MNQZ6"]
        self.assertEqual({c.reason for c in mnq},
                         {"MNQZ6 row 5 couldn’t be read, its time included, so this trade may be wrong (it could be "
                          "short of a part): check it before ticking it"})

    def test_a_row_within_the_trade_is_the_reason_given_before_one_without_a_time(self):
        problems = [self.paired_hole(), ti.Problem(9, "can’t read the sold time “x”", "raw", "", "MNQZ6")]
        cands = ti.build(parsed(self.scaled(), problems=problems))
        self.assertEqual([c.status for c in cands], [DOUBT, DOUBT, DOUBT])
        self.assertIn("row 9 couldn’t be read, its time included", cands[0].reason)
        self.assertIn("row 5 couldn’t be read and falls within this trade", cands[1].reason)

    def test_only_the_account_and_contract_of_the_row_when_everything_ends_flat(self):
        fills = (round_trip("MNQZ6", "buy", 2, 25000.0, 25010.0, "10:00:00", "10:05:00", account="A")
                 + round_trip("MNQZ6", "buy", 2, 25000.0, 25010.0, "10:00:00", "10:05:00", account="B")
                 + round_trip("MGCG7", "buy", 2, 3650.0, 3651.0, "10:00:00", "10:05:00", account="A"))
        cands = ti.build(parsed(fills, problems=[self.paired_hole(account="A")]))
        self.assertEqual(sorted((c.account, c.symbol, c.status) for c in cands),
                         [("A", "MGCG7", NEW), ("A", "MNQZ6", DOUBT), ("B", "MNQZ6", NEW)])

    def test_a_single_fill_that_could_not_be_read_inside_a_trade_that_ends_flat(self):
        # one fill per row (Fills, Orders): the row at 10:02 can't be read and the trade around it still balances
        problems = [ti.Problem(5, "the side isn’t Buy or Sell", "raw", "", "MNQZ6", T("10:02:00"))]
        cands = ti.build(parsed(self.scaled(), problems=problems))
        self.assertEqual([(c.trade_time, c.status, c.include) for c in cands],
                         [("09:00", NEW, True), ("10:00", DOUBT, False), ("11:00", NEW, True)])
        self.assertIn("MNQZ6 row 5 couldn’t be read and falls within this trade", cands[1].reason)
        problems = [ti.Problem(5, "the side isn’t Buy or Sell", "raw", "", "MNQZ6", T("10:30:00"))]
        cands = ti.build(parsed(self.scaled(), problems=problems))
        self.assertEqual([c.status for c in cands], [NEW, NEW, NEW], "one stray row between two trades")

    def test_trades_between_two_single_fills_that_could_not_be_read(self):
        # a buy at 09:59 and a sell at 10:07 that can't be read cancel out: the 10:00 trade between them looks
        # complete with 2 contracts and was a part of something bigger
        problems = [ti.Problem(5, "no price", "raw", "", "MNQZ6", T("09:59:00")),
                    ti.Problem(8, "no price", "raw", "", "MNQZ6", T("10:07:00"))]
        cands = ti.build(parsed(self.scaled(), problems=problems))
        self.assertEqual([(c.trade_time, c.status, c.include) for c in cands],
                         [("09:00", NEW, True), ("10:00", DOUBT, False), ("11:00", NEW, True)])
        self.assertEqual(cands[1].reason,
                         "MNQZ6 rows 5 and 8 couldn’t be read and this trade lies between them, so this trade may be "
                         "wrong (it could be short of a part): check it before ticking it")

    def test_two_paired_rows_do_not_put_what_lies_between_them_in_doubt(self):
        # a paired row takes its buy and its sell with it, so nothing outside its own times is short of it
        problems = [self.paired_hole("09:10:00", "09:20:00"), self.paired_hole("10:30:00", "10:40:00", line=8)]
        cands = ti.build(parsed(self.scaled(), problems=problems))
        self.assertEqual([c.status for c in cands], [NEW, NEW, NEW])

    def test_marking_keeps_a_trade_short_of_a_row_doubtful(self):
        cands = ti.build(parsed(self.scaled(), problems=[self.paired_hole()]))
        ti.mark_duplicates(cands, [J(1, "2026-12-01", "15:00", "MNQ", 25000.0, 1)])    # nothing like it
        self.assertEqual([(c.status, c.include) for c in cands], [(NEW, True), (DOUBT, False), (NEW, True)])
        self.assertIn("row 5", cands[1].reason)
        pre = ti.Preview(None, parsed(self.scaled()), cands)
        self.assertEqual((pre.doubtful, pre.new), ([cands[1]], [cands[0], cands[2]]))

    def test_marking_leaves_a_doubtful_trade_doubtful_and_unticked(self):
        _p, cands = self.build()
        ti.mark_duplicates(cands, [J(1, "2026-12-01", "15:00", "MNQ", 25000.0, 1)])    # nothing like it
        self.assertEqual([(c.status, c.include) for c in cands], [(NEW, True), (DOUBT, False), (OPEN, False)])
        self.assertIn("row 5", cands[1].reason)

    def test_a_doubtful_trade_already_in_the_journal_is_a_duplicate(self):
        _p, cands = self.build()
        ti.mark_duplicates(cands, [], {f.key: 3 for f in cands[1].fills}, {})
        self.assertEqual((cands[1].status, cands[1].include, cands[1].duplicate_of, cands[1].certain),
                         (DUPLICATE, False, 3, True))

    def test_preview_lists_them_apart(self):
        p, cands = self.build()
        pre = ti.Preview(None, p, cands)
        self.assertEqual(pre.doubtful, [cands[1]])
        self.assertEqual(pre.new, [cands[0]])
        self.assertEqual(pre.still_open, [cands[2]])
        self.assertEqual(pre.duplicates, [])


class TestDoesNotEndFlat(Case):
    """No unreadable row, and still a contract doesn't end flat: the trades are built as before (nothing is
    guessed), but the file gets a warning."""

    def mid_position(self):
        # the file starts with the sell that closed a long from before it: Sell 2, Buy 2, Sell 2, Buy 1, Sell 1
        return [F("MGCG7", "sell", 2, 4105.0, "10:00:00"), F("MGCG7", "buy", 2, 4100.0, "10:10:00"),
                F("MGCG7", "sell", 2, 4108.0, "10:20:00"), F("MGCG7", "buy", 1, 4102.0, "10:30:00"),
                F("MGCG7", "sell", 1, 4101.0, "10:40:00")]

    def test_a_warning_names_the_contract(self):
        p = parsed(self.mid_position())
        cands = ti.build(p)
        self.assertEqual(len(p.notes), 1, p.notes)
        self.assertTrue(p.notes[0].startswith("MGCG7 doesn’t end flat in this file"), p.notes[0])
        # nothing is guessed at: the trades are what the fills say when read from the top
        self.assertEqual([(c.direction, c.contracts, c.status, c.include) for c in cands],
                         [("short", 2, NEW, True), ("short", 2, OPEN, False)])
        self.assertMoney(cands[0].price_pnl, 100.0)   # 5.0 x 2 x $10

    def test_said_once_however_often_it_is_built(self):
        p = parsed(self.mid_position())
        ti.build(p)
        ti.build(p)
        self.assertEqual(len(p.notes), 1, p.notes)

    def test_one_warning_per_contract_and_none_for_those_that_end_flat(self):
        p = parsed(self.mid_position()
                   + round_trip("MNQZ6", "buy", 1, 25000.0, 25010.0, "10:00:00", "10:05:00")
                   + [F("ESZ6", "buy", 1, 6000.0, "11:00:00")])
        ti.build(p)
        self.assertEqual(sorted(n.split(" ")[0] for n in p.notes), ["ESZ6", "MGCG7"])
        self.assertTrue(all(" doesn’t end flat in this file" in n for n in p.notes), p.notes)

    def test_a_file_that_ends_flat_has_no_warning(self):
        p = parsed(round_trip("MNQZ6", "buy", 1, 25000.0, 25010.0, "10:00:00", "10:05:00")
                   + round_trip("MGCG7", "sell", 1, 4105.0, 4100.0, "10:00:00", "10:05:00"))
        ti.build(p)
        self.assertEqual(p.notes, [])

    def test_notes_already_there_are_kept(self):
        p = parsed(self.mid_position())
        p.notes.append("something the parser said")
        ti.build(p)
        self.assertEqual(p.notes[0], "something the parser said")
        self.assertEqual(len(p.notes), 2)


# ---- a stand-in journal: Preview.mark, links and save without a database -------------------------------------------

class FakeJournal:
    """Only what journal_links(), Preview.mark() and save() use; it records everything that is done to it."""

    def __init__(self, trades=(), fill_rows=()):
        self.journal = list(trades)
        self.fill_rows = list(fill_rows)      # (order_id, trade_id, fill_key, symbol, side, filled_at[, qty, price])
        self.conn = self
        self.saved: dict[int, db.Trade] = {}
        self.linked: dict[int, list[str]] = {}
        self.save_calls = 0
        self.fail_keys: set[str] = set()
        self.settings: dict[str, str] = {}
        self.tags: dict[int, SimpleNamespace] = {}

    # reading
    def trades(self, *_a, **_open_too):
        return list(self.journal)

    def read_open(self):
        return []   # (trades that are still open: test_open_trades.py)

    def stored_fill_keys(self):
        return {row[2]: row[1] for row in self.fill_rows}

    def execute(self, sql, *_a):
        assert "trade_fills" in sql and "order_id" in sql, sql
        return [tuple(row) + (None, None) * (len(row) == 6) for row in self.fill_rows if row[0] != ""]

    def trade_fills(self, trade_id):
        return list(self.linked.get(trade_id, ()))

    def save_track(self, trade_id, track):
        pass   # (what is kept of a trade's orders: test_tracking.py)

    def set_written(self, trade_id, values):
        pass   # (what an import itself put on a trade: test_open_trades.py)

    def symbols(self, active_only=True):
        return []

    def traded_symbols(self):
        return []

    def tags_by_id(self):
        return dict(self.tags)

    def setting(self, key, default=None):
        return self.settings.get(key, default)

    # writing
    @contextmanager
    def transaction(self):
        before = dict(self.saved), dict(self.linked)
        try:
            yield
        except Exception:
            self.saved, self.linked = before
            raise

    def set_setting(self, key, value):
        self.settings[key] = value

    def add_tag(self, category, name):
        tag_id = len(self.tags) + 1
        self.tags[tag_id] = SimpleNamespace(id=tag_id, category=category, name=name, active=True)
        return tag_id

    def set_tag_active(self, tag_id, active):
        self.tags[tag_id].active = active

    def save_trade(self, t):
        self.save_calls += 1
        trade_id = 100 + self.save_calls
        self.saved[trade_id] = t
        return trade_id

    def add_trade_fills(self, trade_id, fills):
        fills = list(fills)
        if any(f.key in self.fail_keys for f in fills):
            raise RuntimeError("the fills table is locked")
        self.linked[trade_id] = [f.key for f in fills]


def stored_rows(c: ti.Candidate, trade_id: int):
    """The trade_fills rows an import of this candidate leaves behind."""
    return [(f.order_id, trade_id, f.key, f.symbol, f.side, f.at.isoformat(sep=" ")) for f in c.fills]


class TestLinks(Case):
    def test_links_gives_fill_keys_and_the_fills_under_each_order_number(self):
        rows = [("9001", 1, "tv:a", "MNQZ6", "buy", "2026-12-01 01:30:00"),
                ("9002", 1, "tv:b/close", "MNQZ6", "sell", "2026-12-01T01:40:00"),
                ("9002", 2, "tv:b/open", "MNQZ6", "sell", "2026-12-01 01:40:00"),
                ("", 3, "gen:c", "MGCG7", "buy", "2026-12-01 09:00:00"),       # no order number
                ("77", 4, "gen:d", "MGCG7", "sell", "")]                        # no time stored
        fill_links, order_links = ti.journal_links(FakeJournal(fill_rows=rows))
        self.assertEqual(fill_links, {"tv:a": 1, "tv:b/close": 1, "tv:b/open": 2, "gen:c": 3, "gen:d": 4})
        self.assertEqual(sorted(order_links), ["77", "9001", "9002"])
        self.assertEqual(order_links["9001"], [ti.Linked(1, "tv:a", "MNQ", "buy", T("01:30:00"))])
        self.assertEqual(order_links["9002"], [ti.Linked(1, "tv:b/close", "MNQ", "sell", T("01:40:00")),
                                               ti.Linked(2, "tv:b/open", "MNQ", "sell", T("01:40:00"))])
        self.assertEqual(order_links["77"], [ti.Linked(4, "gen:d", "MGC", "sell", None)])

    def test_signatures(self):
        def names(fn):
            return list(inspect.signature(fn).parameters)
        self.assertEqual(names(ti.mark_duplicates), ["cands", "trades", "fill_links", "order_links", "account_ids",
                                                     "file_fills", "zone_assumed", "zone_fixed"])
        self.assertEqual(names(ti.Preview.mark), ["self", "db", "account_ids", "busy_id"])
        self.assertEqual(names(ti.Preview.mark_late), ["self", "db", "cands", "account_ids"])
        self.assertEqual(names(ti.preview), ["table", "fmt", "db", "zone", "mapping", "pc_offset", "account_ids",
                                             "orders_table", "busy_id"])
        self.assertEqual(names(ti.save), ["db", "cands", "account_ids", "backup", "progress", "updates"])
        self.assertIsNone(inspect.signature(ti.save).parameters["progress"].default)


class TestPreviewMark(Marks):
    def preview(self, *fills, problems=()):
        p = parsed(fills, problems=problems)
        return ti.Preview(None, p, ti.build(p))

    def test_mark_reads_the_journal(self):
        pre = self.preview(*self.mnq(), *self.mnq(opened="05:00:00", closed="05:10:00", entry=25800.0, exit_=25810.0))
        first, second = pre.candidates
        journal = FakeJournal([J(7, "2026-12-01", "01:35", "MNQ", 1.0, 9)], stored_rows(first, 7))
        pre.mark(journal)
        self.assertDup(first, 7, True)
        self.assertEqual(first.reason, "already in your journal: the trade of 1 Dec 2026, 1:35 am has these exact fills")
        self.assertNew(second)
        self.assertEqual((pre.new, pre.duplicates), ([second], [first]))

    def test_marking_again_clears_flags_the_journal_no_longer_backs(self):
        pre = self.preview(*self.mnq())
        c = pre.candidates[0]
        journal = FakeJournal([J(7, "2026-12-01", "01:35", "MNQ", 25600.0, 2)], stored_rows(c, 7))
        pre.mark(journal)
        self.assertDup(c, 7, True)
        journal.journal, journal.fill_rows = [], []        # the trade was deleted in the journal meanwhile
        pre.mark(journal)
        self.assertNew(c)

    def test_marking_again_finds_what_has_come_into_the_journal_since(self):
        pre = self.preview(*self.mnq())
        c = pre.candidates[0]
        journal = FakeJournal()
        pre.mark(journal)
        self.assertNew(c)
        journal.journal = [J(9, "2026-12-01", "01:35", "MNQ", 25600.0, 2)]     # the screenshot import made it meanwhile
        pre.mark(journal)
        self.assertDup(c, 9, True)

    def test_changing_the_account_rechecks(self):
        pre = self.preview(*self.mnq(account="DEMO-50K-02"))
        c = pre.candidates[0]
        journal = FakeJournal([J(1, "2026-12-01", "01:35", "MNQ", 25600.0, 2, account_id=1)])
        pre.mark(journal, {"DEMO-50K-02": 1})
        self.assertDup(c, 1, True)
        pre.mark(journal, {"DEMO-50K-02": 2})
        self.assertNew(c)
        pre.mark(journal, {"DEMO-50K-02": 1})
        self.assertDup(c, 1, True)

    def test_an_open_position_stays_open(self):
        pre = self.preview(F("MNQZ6", "buy", 2, 25600.0, "01:35:00", key="o"))
        journal = FakeJournal([J(1, "2026-12-01", "01:35", "MNQ", 25600.0, 2)],
                              [("", 1, "o", "MNQZ6", "buy", "2026-12-01 01:35:00")])
        pre.mark(journal)
        pre.mark(journal)
        c = pre.candidates[0]
        self.assertEqual((c.status, c.include, c.duplicate_of), (OPEN, False, None))

    def doubtful(self):
        maker = TestDoubt()
        p = parsed(maker.fills(), rows=8, problems=[maker.hole()])
        pre = ti.Preview(None, p, ti.build(p))
        return pre, pre.candidates[1]

    def test_a_doubtful_trade_stays_doubtful_through_a_recheck(self):
        pre, doubt = self.doubtful()
        self.assertEqual(doubt.status, DOUBT)
        pre.mark(FakeJournal())
        pre.mark(FakeJournal())
        self.assertEqual((doubt.status, doubt.include), (DOUBT, False))
        self.assertIn("row 5", doubt.reason)

    # The window calls mark() again whenever an account box or the time zone is changed: a DOUBT trade that was
    # flagged DUPLICATE must not come back from the next check as NEW and ticked.
    def test_a_doubtful_trade_is_doubtful_again_once_its_twin_has_left_the_journal(self):
        # flagged as a duplicate, then the journal trade is deleted (or the account box is changed): the fresh
        # check must bring back "check: may be wrong", unticked, and not turn it into a ticked NEW trade
        pre, doubt = self.doubtful()
        journal = FakeJournal([J(3, "2026-12-01", "10:00", "MNQ", 25000.0, 1)], stored_rows(doubt, 3))
        pre.mark(journal)
        self.assertEqual((doubt.status, doubt.duplicate_of), (DUPLICATE, 3))
        journal.journal, journal.fill_rows = [], []
        pre.mark(journal)
        self.assertEqual((doubt.status, doubt.include, doubt.duplicate_of), (DOUBT, False, None))
        self.assertIn("row 5", doubt.reason)

    def test_the_same_for_a_trade_that_is_short_of_a_row_and_still_ends_flat(self):
        maker = TestDoubt()
        p = parsed(maker.scaled(), problems=[maker.paired_hole()])
        pre = ti.Preview(None, p, ti.build(p))
        before, doubt, after = pre.candidates
        why = doubt.reason
        self.assertIn("row 5 couldn’t be read and falls within this trade", why)
        journal = FakeJournal([J(3, "2026-12-01", "10:00", "MNQ", 25000.0, 2)], stored_rows(doubt, 3))
        pre.mark(journal)
        self.assertEqual((doubt.status, doubt.include, doubt.duplicate_of), (DUPLICATE, False, 3))
        self.assertEqual((before.status, after.status), (NEW, NEW))
        journal.journal, journal.fill_rows = [], []
        pre.mark(journal)
        self.assertEqual((doubt.status, doubt.include, doubt.duplicate_of, doubt.reason), (DOUBT, False, None, why))
        self.assertEqual((pre.doubtful, pre.new), ([doubt], [before, after]))


# ---- save(): once each, and nothing left behind by a failure -----------------------------------------------------------

class TestSaveOnce(Marks):
    def three(self):
        return B(*self.mnq(opened="01:35:00", closed="01:52:00", account="A"),
                 *self.mnq(opened="03:00:00", closed="03:10:00", entry=25700.0, exit_=25690.0, account="A"),
                 *self.mnq(opened="05:00:00", closed="05:10:00", entry=25800.0, exit_=25800.0, account="B"))

    def test_each_ticked_trade_is_saved_with_its_fills_and_remembers_its_id(self):
        cands = self.three()
        journal = FakeJournal()
        done = ti.save(journal, list(reversed(cands)), {"A": 7}, backup=False)
        self.assertEqual((done.trade_ids, done.failed, done.backup), ([101, 102, 103], [], None))
        self.assertEqual([c.saved_id for c in cands], [101, 102, 103], "saved oldest first, whatever the order given")
        self.assertEqual(journal.linked, {101: [f.key for f in cands[0].fills], 102: [f.key for f in cands[1].fills],
                                          103: [f.key for f in cands[2].fills]})
        got = [(t.trade_date, t.trade_time, t.exit_time, t.outcome, t.amount, t.entry_price, t.exit_price,
                t.contracts, t.account_id) for t in journal.saved.values()]
        self.assertEqual(got, [("2026-12-01", "01:35", "01:52", "win", 122.0, 25600.0, 25630.5, 2, 7),      # 30.5 x 2 x $2
                               ("2026-12-01", "03:00", "03:10", "loss", 40.0, 25700.0, 25690.0, 2, 7),     # 10 x 2 x $2
                               ("2026-12-01", "05:00", "05:10", "breakeven", 0.0, 25800.0, 25800.0, 2, None)])
        tag = int(journal.settings[ti.TAG_SETTING])
        self.assertTrue(all(t.tag_ids == {tag} for t in journal.saved.values()))

    def test_saving_the_same_trades_again_saves_nothing(self):
        cands = self.three()
        journal = FakeJournal()
        ti.save(journal, cands, backup=False)
        again = ti.save(journal, cands, backup=False)
        self.assertEqual((again.trade_ids, again.failed), ([], []))
        self.assertEqual(journal.save_calls, 3)
        self.assertEqual(sorted(journal.saved), [101, 102, 103])
        self.assertEqual([c.saved_id for c in cands], [101, 102, 103])

    def test_a_second_press_only_saves_what_has_been_ticked_since(self):
        cands = self.three()
        cands[1].include = False
        journal = FakeJournal()
        first = ti.save(journal, cands, backup=False)
        self.assertEqual(first.trade_ids, [101, 102])
        self.assertEqual([c.saved_id for c in cands], [101, None, 102])
        cands[1].include = True
        second = ti.save(journal, cands, backup=False)
        self.assertEqual(second.trade_ids, [103])
        self.assertEqual([c.saved_id for c in cands], [101, 103, 102])
        self.assertEqual(journal.save_calls, 3)

    def test_a_trade_whose_fills_cannot_be_linked_is_not_saved(self):
        cands = self.three()
        journal = FakeJournal()
        journal.fail_keys = {cands[1].fills[0].key}
        done = ti.save(journal, cands, backup=False)
        self.assertEqual(done.trade_ids, [101, 103])
        self.assertEqual(done.failed, [(cands[1], "the fills table is locked")])
        self.assertEqual(sorted(journal.saved), [101, 103])
        self.assertEqual(sorted(journal.linked), [101, 103])
        self.assertEqual([c.saved_id for c in cands], [101, None, 103])
        # trying again once the fault is gone saves that one trade, and only that one
        journal.fail_keys = set()
        again = ti.save(journal, cands, backup=False)
        self.assertEqual((again.trade_ids, again.failed), ([104], []))
        self.assertEqual(sorted(journal.saved), [101, 103, 104])
        self.assertEqual(cands[1].saved_id, 104)

    def test_a_failure_while_saving_the_trade_itself_stops_only_that_one(self):
        cands = self.three()
        journal = FakeJournal()
        real = journal.save_trade

        def save_trade(t):
            if t.trade_time == "03:00":
                raise ValueError("no such column")
            return real(t)
        journal.save_trade = save_trade
        done = ti.save(journal, cands, backup=False)
        self.assertEqual(done.trade_ids, [101, 102])
        self.assertEqual(done.failed, [(cands[1], "no such column")])
        self.assertEqual([c.saved_id for c in cands], [101, None, 102])

    def test_progress_is_told_after_every_trade_failed_or_not(self):
        cands = self.three() + B(F("ESZ6", "buy", 1, 6000.0, "06:00:00"))                 # + one still open
        extra = B(*self.mnq(opened="07:00:00", closed="07:10:00"))
        extra[0].include = False                                                           # + one unticked
        journal = FakeJournal()
        journal.fail_keys = {cands[1].fills[0].key}
        seen = []
        ti.save(journal, cands + extra, backup=False, progress=lambda done, total: seen.append((done, total)))
        self.assertEqual(seen, [(1, 3), (2, 3), (3, 3)])

    def test_a_doubtful_trade_is_saved_only_once_it_is_ticked(self):
        maker = TestDoubt()
        cands = ti.build(parsed(maker.fills(), rows=8, problems=[maker.hole()]))
        new, doubt, still_open = cands
        journal = FakeJournal()
        first = ti.save(journal, cands, backup=False)
        self.assertEqual(first.trade_ids, [101])
        self.assertEqual((new.saved_id, doubt.saved_id, still_open.saved_id), (101, None, None))
        doubt.include = True                       # you checked it and ticked it yourself
        second = ti.save(journal, cands, backup=False)
        self.assertEqual(second.trade_ids, [102])
        self.assertEqual((doubt.saved_id, doubt.status), (102, DOUBT))
        self.assertEqual(journal.save_calls, 2)

    def test_a_fresh_candidate_has_no_saved_id(self):
        self.assertTrue(all(c.saved_id is None for c in self.three()))


# ---- the same order read on another clock ----------------------------------------------------------------------------

class TestOrderOnAnotherClock(Marks):
    """The Fills report is in the journal (trade 5); the Orders report of the same trade is read on another clock.
    Tradovate's order numbers have 12 digits and are never used twice."""
    IN, OUT = "691644000101", "691644000102"
    JOURNAL = [J(5, "2026-12-01", "01:35", "MNQ", 25600.0, 2)]

    def cand(self, shift=timedelta(hours=1), buy_id=IN, sell_id=OUT):
        return B(F("MNQZ6", "buy", 2, 25600.0, T("01:35:00") + shift, key="order:in", order_id=buy_id),
                 F("MNQZ6", "sell", 2, 25630.5, T("01:52:00") + shift, key="order:out", order_id=sell_id))[0]

    def stored(self, buy=("MNQ", "buy", 2.0, 25600.0), sell=("MNQ", "sell", 2.0, 25630.5), buy_id=IN, sell_id=OUT):
        return {buy_id: [ti.Linked(5, "fill:1", buy[0], buy[1], T("01:35:00"), buy[2], buy[3])],
                sell_id: [ti.Linked(5, "fill:2", sell[0], sell[1], T("01:52:00"), sell[2], sell[3])]}

    def test_an_hour_out_is_flagged_and_unticked_with_the_reason(self):
        c = self.cand()
        ti.mark_duplicates([c], self.JOURNAL, {}, self.stored())
        self.assertDup(c, 5, False)
        self.assertEqual(c.reason, "the order number matches the trade of 1 Dec 2026, 1:35 am already in your journal, "
                                   "but the time differs by about 1 hour: check the “Times in the file” box")

    def test_how_far_apart_is_said_in_hours_or_minutes(self):
        for shift, words in ((timedelta(hours=-16), "about 16 hours"), (timedelta(hours=5, minutes=30), "about 5.5 hours"),
                             (timedelta(minutes=20), "20 minutes"), (timedelta(minutes=58), "58 minutes"),
                             (timedelta(seconds=601), "10 minutes"), (timedelta(hours=1, minutes=4), "about 1 hour")):
            with self.subTest(shift=shift):
                c = self.cand(shift)
                ti.mark_duplicates([c], [], {}, self.stored())
                self.assertDup(c, 5, False)
                self.assertIn(f"the time differs by {words}:", c.reason)

    def test_a_file_that_states_its_own_zone_has_no_box_to_check(self):
        c = self.cand()
        ti.mark_duplicates([c], self.JOURNAL, {}, self.stored(), zone_fixed=True)
        self.assertDup(c, 5, False)
        self.assertEqual(c.reason, "the order number matches the trade of 1 Dec 2026, 1:35 am already in your journal, "
                                   "but the time differs by about 1 hour: that trade may have been imported with the "
                                   "wrong time zone")

    def test_within_ten_minutes_it_is_still_the_very_same_fill(self):
        c = self.cand(timedelta(minutes=10))
        ti.mark_duplicates([c], self.JOURNAL, {}, self.stored())
        self.assertDup(c, 5, True)
        self.assertIn("these exact fills", c.reason)

    def test_one_order_recognised_is_enough(self):
        c = self.cand(sell_id="691644000199")
        ti.mark_duplicates([c], self.JOURNAL, {}, self.stored())
        self.assertDup(c, 5, False)
        self.assertIn("the order number matches", c.reason)

    def test_a_short_number_keeps_the_strict_rule(self):
        # another file's numbers may start at 1 again: 7 digits and fewer prove nothing an hour away
        for buy_id, sell_id in (("1", "2"), ("9001", "9002"), ("1234567", "1234568")):
            with self.subTest(buy_id=buy_id):
                c = self.cand(buy_id=buy_id, sell_id=sell_id)
                ti.mark_duplicates([c], [], {}, self.stored(buy_id=buy_id, sell_id=sell_id))
                self.assertNew(c)
        c = self.cand(buy_id="12345678", sell_id="12345679")                 # as long as the screenshot import asks for
        ti.mark_duplicates([c], [], {}, self.stored(buy_id="12345678", sell_id="12345679"))
        self.assertDup(c, 5, False)

    def test_another_size_price_side_or_market_is_another_order(self):
        for what, stored in (("size", self.stored(buy=("MNQ", "buy", 1.0, 25600.0), sell=("MNQ", "sell", 1.0, 25630.5))),
                             ("price", self.stored(buy=("MNQ", "buy", 2.0, 25600.25), sell=("MNQ", "sell", 2.0, 25630.0))),
                             ("side", self.stored(buy=("MNQ", "sell", 2.0, 25600.0), sell=("MNQ", "buy", 2.0, 25630.5))),
                             ("market", self.stored(buy=("MGC", "buy", 2.0, 25600.0), sell=("MGC", "sell", 2.0, 25630.5))),
                             ("nothing stored about the size", self.stored(buy=("MNQ", "buy", None, 25600.0),
                                                                             sell=("MNQ", "sell", None, 25630.5))),
                             ("nothing stored about the price", self.stored(buy=("MNQ", "buy", 2.0, None),
                                                                              sell=("MNQ", "sell", 2.0, None))),
                             ("nothing stored about the market", self.stored(buy=("", "buy", 2.0, 25600.0),
                                                                               sell=("", "sell", 2.0, 25630.5)))):
            with self.subTest(different=what):
                c = self.cand()
                ti.mark_duplicates([c], [], {}, stored)
                self.assertNew(c)

    def test_a_stored_fill_without_a_time_counts_as_it_always_did(self):
        stored = {k: [ti.Linked(5, v[0].key, v[0].root, v[0].side, None, v[0].qty, v[0].price)]
                  for k, v in self.stored().items()}
        c = self.cand()
        ti.mark_duplicates([c], self.JOURNAL, {}, stored)
        self.assertDup(c, 5, True)   # with no stored time the number, market and side are all there is

    def test_each_half_of_a_reversal_only_matches_its_own_half(self):
        # sell 4 (...0102) closed the long (trade 5) and opened the short (trade 6)
        def fills():
            shift = timedelta(hours=1)
            return [F("MNQZ6", "buy", 2, 25600.0, T("01:35:00") + shift, key="order:in", order_id=self.IN),
                    F("MNQZ6", "sell", 4, 25630.5, T("01:52:00") + shift, key="order:rev", order_id=self.OUT),
                    F("MNQZ6", "buy", 2, 25620.0, T("02:10:00") + shift, key="order:cover", order_id="691644000103")]
        stored = {self.IN: [ti.Linked(5, "fill:1", "MNQ", "buy", T("01:35:00"), 2.0, 25600.0)],
                  self.OUT: [ti.Linked(6, "fill:2/open", "MNQ", "sell", T("01:52:00"), 2.0, 25630.5),
                             ti.Linked(5, "fill:2/close", "MNQ", "sell", T("01:52:00"), 2.0, 25630.5)],
                  "691644000103": [ti.Linked(6, "fill:3", "MNQ", "buy", T("02:10:00"), 2.0, 25620.0)]}
        long, short = B(*fills())
        ti.mark_duplicates([long, short], [], {}, stored)
        self.assertDup(long, 5, False)
        self.assertDup(short, 6, False)
        # only the long is in the journal: the short's opening half is not the long's closing half
        long, short = B(*fills())
        ti.mark_duplicates([long, short], [], {}, {self.IN: stored[self.IN], self.OUT: [stored[self.OUT][1]]})
        self.assertDup(long, 5, False)
        self.assertNew(short)

    def test_the_orders_of_a_copied_account_are_that_accounts_own(self):
        c = self.cand()
        ti.mark_duplicates([c], [J(5, "2026-12-01", "01:35", "MNQ", 25600.0, 2, account_id=1)], {}, self.stored(),
                           {"": 2})
        self.assertNew(c)

    def test_the_orders_of_a_copied_account_under_tradovates_own_keys_are_not_new(self):
        fills = [F("MNQZ6", "buy", 2, 25600.0, T("01:35:00"), key=f"csv:tradovate:order:{self.IN}", order_id=self.IN),
                 F("MNQZ6", "sell", 2, 25630.5, T("01:52:00"), key=f"csv:tradovate:order:{self.OUT}",
                   order_id=self.OUT)]
        cands = B(*fills)
        ti.mark_duplicates(cands, [J(5, "2026-12-01", "01:35", "MNQ", 25600.0, 2, account_id=1)], {}, self.stored(),
                           {"": 2})
        self.assertDup(cands[0], 5, True)

    def test_links_hands_over_the_size_and_price(self):
        rows = [(self.IN, 5, "fill:1", "MNQZ6", "buy", "2026-12-01 01:35:00", 2.0, 25600.0),
                ("77", 6, "old", "MNQZ6", "sell", "2026-12-01 01:52:00")]
        _fill_links, order_links = ti.journal_links(FakeJournal(fill_rows=rows))
        self.assertEqual(order_links[self.IN], [ti.Linked(5, "fill:1", "MNQ", "buy", T("01:35:00"), 2.0, 25600.0)])
        self.assertEqual(order_links["77"], [ti.Linked(6, "old", "MNQ", "sell", T("01:52:00"))])

    def test_the_span_between_two_times_in_words(self):
        self.assertEqual([ti.apart_words(s) for s in (20, 60, 3600, 5400, 9000, 16 * 3600, 26 * 3600)],
                         ["1 minute", "1 minute", "about 1 hour", "about 1.5 hours", "about 2.5 hours",
                          "about 16 hours", "about 26 hours"])


# ---- one stored fill is the twin of one fill of the file ---------------------------------------------------------------

class TestOneTwinEach(Marks):
    """the screenshot import left a long in the journal (trade 5): bought under order ...100, sold 1 under order ...200. The
    Fills report shows order ...200 was filled in two parts: the first closed the long, the second opened a short.
    The screenshot import's keys are its own, so only the order number ties the stored sell to the file."""
    IN, OUT, COVER = "700000000100", "700000000200", "700000000300"
    JOURNAL = [J(5, "2026-12-01", "09:50", "MNQ", 25600.0, 1)]

    def stored(self, sold=1.0):
        return {self.IN: [ti.Linked(5, f"MNQ|buy|1|25600|order:{self.IN}#1", "MNQ", "buy", T("09:50:00"), 1.0,
                                    25600.0)],
                self.OUT: [ti.Linked(5, f"MNQ|sell|1|25610|order:{self.OUT}#1", "MNQ", "sell", T("10:00:00"), sold,
                                     25610.0)]}

    def cands(self, second_part="10:00:01"):
        return B(F("MNQZ6", "buy", 1, 25600.0, "09:50:00", key="csv:tradovate:fill:101", order_id=self.IN),
                 F("MNQZ6", "sell", 1, 25610.0, "10:00:00", key="csv:tradovate:fill:201", order_id=self.OUT),
                 F("MNQZ6", "sell", 1, 25610.0, second_part, key="csv:tradovate:fill:202", order_id=self.OUT),
                 F("MNQZ6", "buy", 1, 25605.0, "10:30:00", key="csv:tradovate:fill:301", order_id=self.COVER))

    def test_the_second_part_of_the_order_is_a_new_trade(self):
        # was a bug: the one stored sell was matched to both parts, so the short was flagged
        # "some of these fills are already on the trade of 1 Dec 2026, 9:50 am"
        long, short = self.cands()
        ti.mark_duplicates([long, short], self.JOURNAL, {}, self.stored())
        self.assertDup(long, 5, True)
        self.assertNew(short)

    def test_a_second_part_minutes_later_is_not_the_stored_fill_on_another_clock(self):
        # was a bug: 20 minutes on, at the same limit price, it was flagged "the order number matches ... but the
        # time differs by 20 minutes"
        long, short = self.cands(second_part="10:20:00")
        ti.mark_duplicates([long, short], self.JOURNAL, {}, self.stored())
        self.assertDup(long, 5, True)
        self.assertNew(short)

    def test_the_nearer_part_is_the_twin_whichever_comes_first_in_the_file(self):
        # the part that made the short came first this time (09:40); the stored sell is the one at 10:00:00
        early = B(F("MNQZ6", "sell", 1, 25610.0, "09:40:00", key="csv:tradovate:fill:202", order_id=self.OUT),
                  F("MNQZ6", "buy", 1, 25605.0, "09:45:00", key="csv:tradovate:fill:301", order_id=self.COVER),
                  F("MNQZ6", "buy", 1, 25600.0, "09:50:00", key="csv:tradovate:fill:101", order_id=self.IN),
                  F("MNQZ6", "sell", 1, 25610.0, "10:00:00", key="csv:tradovate:fill:201", order_id=self.OUT))
        short, long = early
        ti.mark_duplicates(early, self.JOURNAL, {}, self.stored())
        self.assertDup(long, 5, True)
        self.assertNew(short)

    def test_a_stored_order_still_covers_every_part_the_file_splits_it_into(self):
        # the journal holds the whole sell of 2 as one fill; the file lists it as two fills of 1
        cands = B(F("MNQZ6", "buy", 2, 25600.0, "09:50:00", key="f1", order_id=self.IN),
                  F("MNQZ6", "sell", 1, 25610.0, "10:00:00", key="f2", order_id=self.OUT),
                  F("MNQZ6", "sell", 1, 25610.0, "10:00:01", key="f3", order_id=self.OUT))
        stored = self.stored(sold=2.0)
        stored[self.IN][0].qty = 2.0
        ti.mark_duplicates(cands, [J(5, "2026-12-01", "09:50", "MNQ", 25600.0, 2)], {}, stored)
        self.assertEqual(len(cands), 1)
        self.assertDup(cands[0], 5, True)

    def test_the_parts_stored_one_by_one_still_cover_the_whole_order_of_the_file(self):
        # the other way round: the journal holds two fills of 1, an Orders report has the one sell of 2
        cands = B(F("MNQZ6", "buy", 2, 25600.0, "09:50:00", key="o1", order_id=self.IN),
                  F("MNQZ6", "sell", 2, 25610.0, "10:00:00", key="o2", order_id=self.OUT))
        stored = {self.IN: [ti.Linked(5, "fill:1", "MNQ", "buy", T("09:50:00"), 2.0, 25600.0)],
                  self.OUT: [ti.Linked(5, "fill:2", "MNQ", "sell", T("10:00:00"), 1.0, 25610.0),
                             ti.Linked(5, "fill:3", "MNQ", "sell", T("10:00:01"), 1.0, 25610.0)]}
        ti.mark_duplicates(cands, [J(5, "2026-12-01", "09:50", "MNQ", 25600.0, 2)], {}, stored)
        self.assertDup(cands[0], 5, True)

    def test_a_stored_fill_without_a_size_is_the_twin_of_every_part_as_it_always_was(self):
        long, short = self.cands()
        stored = self.stored()
        for fills in stored.values():
            fills[0].qty = None
        ti.mark_duplicates([long, short], self.JOURNAL, {}, stored)
        self.assertDup(long, 5, True)
        self.assertDup(short, 5, False)

    def test_the_check_just_before_saving_knows_the_other_part_too(self):
        # only the ticked short is checked again: its twin-less part must not take the long's stored sell
        p = parsed([f for c in self.cands() for f in c.fills])
        pre = ti.Preview(None, p, ti.build(p))
        long, short = pre.candidates
        journal = FakeJournal(self.JOURNAL,
                              [(self.IN, 5, f"MNQ|buy|1|25600|order:{self.IN}#1", "MNQZ6", "buy",
                                "2026-12-01 09:50:00", 1.0, 25600.0),
                               (self.OUT, 5, f"MNQ|sell|1|25610|order:{self.OUT}#1", "MNQZ6", "sell",
                                "2026-12-01 10:00:00", 1.0, 25610.0)])
        pre.mark(journal)
        self.assertDup(long, 5, True)
        self.assertNew(short)
        self.assertEqual(pre.mark_late(journal, [short]), [])
        self.assertNew(short)


# ---- a file without an account column, imported for a second (copied) account ---------------------------------------

class TestCopiedAccount(Marks):
    """DeepCharts and some other files name no account, so their fill keys are the same whichever journal account
    they are imported for. Trade 7 (account 1) holds these fills already; trade 9 is on account 2. Whether the
    file is trade 7 over again or a copied account's own trade, only you can say: flagged, unticked, yours to tick."""

    def marked(self, account_ids, journal_account=1, file_account="", links=None):
        fills = self.mnq(account=file_account)
        cands = B(*fills)
        keys = {f.key: 7 for f in fills} if links is None else links(fills)
        ti.mark_duplicates(cands, [J(7, "2026-12-01", "01:35", "MNQ", 25600.0, 2, account_id=journal_account),
                                   J(9, "2026-12-01", "09:00", "MNQ", 25600.0, 2, account_id=2)], keys, {},
                           account_ids)
        return cands[0]

    def test_for_another_account_the_same_fills_are_flagged_for_you_to_decide(self):
        # was a bug: they came back New and ticked, so the same file opened with the box on another account
        # (it starts on the account last used in the Journal) was imported a second time with one click
        c = self.marked({"": 2})
        self.assertDup(c, 7, False)
        self.assertEqual(c.reason, "these exact fills are already on the trade of 1 Dec 2026, 1:35 am, on another "
                                   "account: tick this one only if it is that trade copied to the account chosen here")

    def test_some_of_the_fills_on_another_account_say_so(self):
        c = self.marked({"": 2}, links=lambda fills: {fills[0].key: 7})
        self.assertDup(c, 7, False)
        self.assertTrue(c.reason.startswith("some of these fills are already on the trade of 1 Dec 2026, 1:35 am, on "
                                            "another account: "), c.reason)

    def test_a_fill_under_tradovates_own_number_is_the_same_fill_on_any_account(self):
        # a Performance report names no account, but its fill numbers belong to one real account
        for prefix in ("csv:tradovate:fill:", "csv:tradovate:order:"):
            with self.subTest(prefix):
                fills = [F("MNQZ6", "buy", 2, 25600.0, "01:35:00", key=f"{prefix}700000000101"),
                         F("MNQZ6", "sell", 2, 25630.5, "01:52:00", key=f"{prefix}700000000122")]
                cands = B(*fills)
                ti.mark_duplicates(cands, [J(7, "2026-12-01", "01:35", "MNQ", 25600.0, 2, account_id=1)],
                                   {f.key: 7 for f in fills}, {}, {"": 2})
                self.assertDup(cands[0], 7, True)
                self.assertIn("has these exact fills", cands[0].reason)
        self.assertFalse(ti._broker_numbered("csv:tradovate:MNQZ6|buy|2|25600|2026-12-01T01:35:00#1"))
        self.assertFalse(ti._broker_numbered("csv:deepcharts:MNQ|buy|25600|2026-12-01 01:35:10|in"))

    def test_for_the_same_account_they_are_the_trade_already_there(self):
        self.assertDup(self.marked({"": 1}), 7, True)

    def test_with_no_account_chosen_or_none_on_the_journal_trade_they_still_count(self):
        self.assertDup(self.marked({}), 7, True)
        self.assertDup(self.marked({"": 2}, journal_account=None), 7, True)

    def test_a_file_that_names_its_account_is_the_same_fills_whatever_box_is_chosen(self):
        # Tradovate's fill numbers belong to one real account: choosing another journal account doesn't make them new
        self.assertDup(self.marked({"A": 2}, file_account="A"), 7, True)

    def test_a_second_import_for_the_copied_account_is_recognised_by_its_own_keys(self):
        def links(fills):
            return {**{f.key: 7 for f in fills}, **{ti._scoped_key(f.key, 2): 9 for f in fills}}
        c = self.marked({"": 2}, links=links)
        self.assertDup(c, 9, True)
        self.assertIn("these exact fills", c.reason)
        self.assertDup(self.marked({"": 1}, links=links), 7, True)

    def test_the_copied_accounts_keys_alone_are_enough(self):
        # the first account's trade was deleted since
        def links(fills):
            return {ti._scoped_key(f.key, 2): 9 for f in fills}
        self.assertDup(self.marked({"": 2}, links=links), 9, True)
        self.assertNew(self.marked({"": 3}, links=links))

    def test_an_account_key_keeps_the_half_of_a_reversal_last(self):
        self.assertEqual(ti._scoped_key("csv:deepcharts:x", 2), "csv:deepcharts:x@account:2")
        self.assertEqual(ti._scoped_key("csv:deepcharts:x/close", 2), "csv:deepcharts:x@account:2/close")
        self.assertEqual(ti._scoped_key("csv:deepcharts:x/open", 12), "csv:deepcharts:x@account:12/open")
        for plain in ("csv:deepcharts:x", "csv:deepcharts:x/close", "csv:deepcharts:x/open", "a@account:b|c"):
            self.assertEqual(ti._plain_key(ti._scoped_key(plain, 7)), plain)
            self.assertEqual(ti._plain_key(plain), plain)

    def test_two_parts_of_one_order_are_told_apart_under_account_keys_too(self):
        fills = [F("MNQZ6", "buy", 2, 25900.0, "01:30:00", key="in", order_id="9001"),
                 F("MNQZ6", "sell", 2, 25910.0, "01:40:00", key="s1", order_id="9002", seq=1),
                 F("MNQZ6", "sell", 2, 25910.0, "01:40:00", key="s2", order_id="9002", seq=2),
                 F("MNQZ6", "buy", 2, 25895.0, "01:55:00", key="out", order_id="9003")]
        keys = {"in@account:2": 9, "s1@account:2": 9}
        orders = {"9001": [ti.Linked(9, "in@account:2", "MNQ", "buy", T("01:30:00"))],
                  "9002": [ti.Linked(9, "s1@account:2", "MNQ", "sell", T("01:40:00"))]}
        long, short = B(*fills)
        ti.mark_duplicates([long, short], [J(9, "2026-12-01", "01:30", "MNQ", 25900.0, 2, account_id=2)], keys,
                           orders, {"": 2})
        self.assertDup(long, 9, True)
        self.assertNew(short)


# ---- the file's time zone is only a guess ---------------------------------------------------------------------------

class TestGuessedZone(Marks):
    """A DeepCharts or generic file says nothing about its clock, so Sydney is taken as a start. The same trade
    written on another clock then sits a whole number of half-hours away from the one in the journal."""

    def marked(self, journal, account_ids=None, assumed=True, **kw):
        cands = B(*self.mnq(**kw))
        ti.mark_duplicates(cands, journal, {}, {}, account_ids, zone_assumed=assumed)
        return cands[0]

    def test_sixteen_hours_away_is_flagged_and_unticked_with_the_reason(self):
        c = self.marked([J(4, "2026-12-01", "17:35", "MNQ", 25600.0, 2)])
        self.assertDup(c, 4, False)
        self.assertEqual(c.reason, "looks like the trade of 1 Dec 2026, 5:35 pm already in your journal, but about 16 "
                                   "hours apart: check the “Times in the file” box")

    def test_only_while_the_zone_is_a_guess(self):
        self.assertNew(self.marked([J(4, "2026-12-01", "17:35", "MNQ", 25600.0, 2)], assumed=False))

    def test_a_whole_number_of_half_hours_from_30_minutes_to_26_hours(self):
        for day, clock, flagged in (("2026-12-01", "02:05", True), ("2026-12-01", "07:05", True),
                                    ("2026-11-30", "09:35", True), ("2026-12-02", "03:35", True),
                                    ("2026-11-29", "23:35", True), ("2026-12-02", "04:05", False),
                                    ("2026-11-29", "23:05", False), ("2026-12-01", "17:45", False),
                                    ("2026-12-01", "02:00", False)):
            with self.subTest(journal_trade=f"{day} {clock}"):
                c = self.marked([J(4, day, clock, "MNQ", 25600.0, 2)])
                if flagged:
                    self.assertDup(c, 4, False)
                    self.assertIn("apart: check the “Times in the file” box", c.reason)
                else:
                    self.assertNew(c)

    def test_the_size_and_the_entry_price_must_be_the_same(self):
        for what, t in (("size", J(4, "2026-12-01", "17:35", "MNQ", 25600.0, 3)),
                        ("price", J(4, "2026-12-01", "17:35", "MNQ", 25600.25, 2)),
                        ("no size in the journal", J(4, "2026-12-01", "17:35", "MNQ", 25600.0)),
                        ("no price in the journal", J(4, "2026-12-01", "17:35", "MNQ", None, 2)),
                        ("no time in the journal", J(4, "2026-12-02", "", "MNQ", 25600.0, 2)),
                        ("market", J(4, "2026-12-01", "17:35", "MGC", 25600.0, 2))):
            with self.subTest(different=what):
                self.assertNew(self.marked([t]))

    def test_a_file_without_times_is_not_checked_this_way(self):
        self.assertNew(self.marked([J(4, "2026-12-02", "02:00", "MNQ", 25600.0, 2)], opened="00:00:00",
                                   closed="00:00:00", has_time=False))

    def test_a_trade_of_another_account_is_not_a_twin(self):
        journal = [J(4, "2026-12-01", "17:35", "MNQ", 25600.0, 2, account_id=1)]
        self.assertNew(self.marked(journal, {"": 2}))
        self.assertDup(self.marked(journal, {"": 1}), 4, False)
        self.assertDup(self.marked(journal), 4, False)

    def test_each_journal_trade_is_the_twin_of_one_imported_trade_the_nearest(self):
        cands = B(*self.mnq(), *self.mnq(opened="03:35:00", closed="03:52:00"))
        ti.mark_duplicates(cands, [J(4, "2026-12-01", "17:35", "MNQ", 25600.0, 2)], {}, {}, zone_assumed=True)
        self.assertNew(cands[0])
        self.assertDup(cands[1], 4, False)
        self.assertIn("about 14 hours apart", cands[1].reason)

    def test_it_never_takes_a_trade_a_closer_check_wanted(self):
        # the journal trade of 2:05 is the look-alike of the 2:00 trade (5 minutes), not the 1:35 one on another clock
        cands = B(*self.mnq(), *self.mnq(opened="02:00:00", closed="02:20:00", entry=25601.0))
        ti.mark_duplicates(cands, [J(4, "2026-12-01", "02:05", "MNQ", 25600.0, 2)], {}, {}, zone_assumed=True)
        self.assertNew(cands[0])
        self.assertDup(cands[1], 4, False)
        self.assertIn("about the same time", cands[1].reason)

    def test_the_very_same_fills_come_first(self):
        fills = self.mnq()
        cands = B(*fills)
        ti.mark_duplicates(cands, [J(4, "2026-12-01", "17:35", "MNQ", 25600.0, 2)], {f.key: 4 for f in fills}, {},
                           zone_assumed=True)
        self.assertDup(cands[0], 4, True)

    def test_the_preview_knows_whether_its_zone_was_assumed(self):
        journal = FakeJournal([J(4, "2026-12-01", "17:35", "MNQ", 25600.0, 2)])
        for zone, flagged in ((ti.Zone("Australia/Sydney", assumed=True), True), (ti.Zone("Australia/Sydney"), False)):
            with self.subTest(assumed=zone.assumed):
                p = parsed(self.mnq())
                p.zone = zone
                pre = ti.Preview(None, p, ti.build(p))
                pre.mark(journal)
                if flagged:
                    self.assertDup(pre.candidates[0], 4, False)
                    pre.mark(FakeJournal())
                self.assertNew(pre.candidates[0])


# ---- the check just before saving: only the ticked trades ------------------------------------------------------------

class TestMarkLate(Marks):
    def test_a_ticked_trade_in_doubt_that_reached_the_journal_is_found(self):
        maker = TestDoubt()
        p = parsed(maker.fills(), rows=8, problems=[maker.hole()])
        pre = ti.Preview(None, p, ti.build(p))
        new, doubt, _still_open = pre.candidates
        doubt.include = True
        journal = FakeJournal([J(3, "2026-12-01", "10:00", "MNQ", 25000.0, 1)], stored_rows(doubt, 3))
        self.assertEqual(pre.mark_late(journal, [new, doubt]), [doubt])
        self.assertEqual((doubt.status, doubt.include, doubt.duplicate_of, doubt.certain), (DUPLICATE, False, 3, True))
        self.assertEqual((new.status, new.include), (NEW, True))
        pre.mark(FakeJournal())   # and once it has left the journal again it is in doubt as before
        self.assertEqual((doubt.status, doubt.include, doubt.duplicate_of), (DOUBT, False, None))
        self.assertIn("row 5", doubt.reason)

    def test_nothing_new_in_the_journal_nothing_found(self):
        p = parsed(self.mnq())
        pre = ti.Preview(None, p, ti.build(p))
        self.assertEqual(pre.mark_late(FakeJournal(), pre.candidates), [])
        self.assertNew(pre.candidates[0])

    def test_a_trade_already_flagged_is_not_reported_again_and_an_unticked_one_is_left_alone(self):
        p = parsed(self.mnq() + self.mnq(opened="03:00:00", closed="03:10:00", entry=25700.0, exit_=25690.0))
        pre = ti.Preview(None, p, ti.build(p))
        first, second = pre.candidates
        journal = FakeJournal([J(1, "2026-12-01", "01:35", "MNQ", 25600.0, 2)], stored_rows(first, 1))
        pre.mark(journal)
        self.assertDup(first, 1, True)
        journal.journal.append(J(2, "2026-12-01", "03:00", "MNQ", 25700.0, 2))
        journal.fill_rows += stored_rows(second, 2)
        self.assertEqual(pre.mark_late(journal, [first]), [])
        self.assertNew(second)   # not among the ticked ones: its flag is as the last full check left it

    def test_the_twin_of_another_row_is_not_taken_for_a_new_look_alike(self):
        # two trades five minutes apart; the journal has the first. The second is not "the trade of 1:35 am" too.
        p = parsed(self.mnq(closed="01:37:00") + self.mnq(opened="01:40:00", closed="01:45:00"))
        pre = ti.Preview(None, p, ti.build(p))
        first, second = pre.candidates
        journal = FakeJournal([J(1, "2026-12-01", "01:35", "MNQ", 25600.0, 2)], stored_rows(first, 1))
        pre.mark(journal)
        self.assertDup(first, 1, True)
        self.assertNew(second)
        self.assertEqual(pre.mark_late(journal, [second]), [])
        self.assertNew(second)

    def test_the_other_part_of_an_order_is_known_to_be_in_the_file(self):
        # the long (with "s1") is already flagged, so only the short is checked: "s2" is still not the stored "s1"
        p = parsed([F("MNQZ6", "buy", 2, 25900.0, "01:30:00", key="in", order_id="9001"),
                    F("MNQZ6", "sell", 2, 25910.0, "01:40:00", key="s1", order_id="9002", seq=1),
                    F("MNQZ6", "sell", 2, 25910.0, "01:40:00", key="s2", order_id="9002", seq=2),
                    F("MNQZ6", "buy", 2, 25895.0, "01:55:00", key="out", order_id="9003")])
        pre = ti.Preview(None, p, ti.build(p))
        long, short = pre.candidates
        journal = FakeJournal([J(1, "2026-12-01", "01:30", "MNQ", 25900.0, 2)],
                              [("9001", 1, "in", "MNQZ6", "buy", "2026-12-01 01:30:00"),
                               ("9002", 1, "s1", "MNQZ6", "sell", "2026-12-01 01:40:00")])
        pre.mark(journal)
        self.assertDup(long, 1, True)
        self.assertNew(short)
        self.assertEqual(pre.mark_late(journal, [short]), [])
        self.assertNew(short)
        # without the file's own keys the same check would take "s2" for "s1"
        ti.mark_duplicates([short], [], *ti.journal_links(journal))
        self.assertDup(short, 1, False)


# ---- save(): nothing ticked is dropped without a word ----------------------------------------------------------------

class HalfLinking(FakeJournal):
    """A journal in which the fills in `held` are already on another trade: add_trade_fills leaves those there."""

    def __init__(self, held=(), **kw):
        super().__init__(**kw)
        self.held = set(held)

    def add_trade_fills(self, trade_id, fills):
        self.linked[trade_id] = [f.key for f in fills if f.key not in self.held]


class TestSaveSaysWhy(Marks):
    def three(self):
        return TestSaveOnce.three(self)

    def test_a_ticked_trade_without_an_opening_or_a_closing_fill_is_reported(self):
        no_entry = ti.Candidate("", "MNQZ6", "MNQ", "long", [], [F("MNQZ6", "sell", 1, 25010.0, "10:05:00")])
        no_exit = ti.Candidate("", "MNQZ6", "MNQ", "long", [F("MNQZ6", "buy", 1, 25000.0, "11:00:00")], [])
        done = ti.save(Untouchable(), [no_entry, no_exit], backup=False)
        self.assertEqual(done.trade_ids, [])
        self.assertEqual(done.failed, [(no_entry, "it has no opening fill in this file, so it isn’t a whole trade"),
                                       (no_exit, "it has no closing fill in this file, so it isn’t a whole trade")])
        self.assertEqual((no_entry.saved_id, no_exit.saved_id), (None, None))

    def test_it_is_reported_beside_the_trades_that_were_saved(self):
        cands = self.three()
        no_entry = ti.Candidate("A", "MNQZ6", "MNQ", "long", [], [F("MNQZ6", "sell", 1, 25010.0, "10:05:00")])
        seen = []
        journal = FakeJournal()
        done = ti.save(journal, cands + [no_entry], backup=False, progress=lambda n, of: seen.append((n, of)))
        self.assertEqual(done.trade_ids, [101, 102, 103])
        self.assertEqual([c for c, _why in done.failed], [no_entry])
        self.assertEqual(seen, [(1, 3), (2, 3), (3, 3)])

    def test_unticked_or_still_open_it_is_not_a_failure(self):
        no_entry = ti.Candidate("", "MNQZ6", "MNQ", "long", [], [F("MNQZ6", "sell", 1, 25010.0, "10:05:00")])
        no_entry.include = False
        still_open = B(F("MNQZ6", "buy", 1, 25000.0, "11:00:00"))[0]
        still_open.include = True
        done = ti.save(Untouchable(), [no_entry, still_open], backup=False)
        self.assertEqual((done.trade_ids, done.failed), ([], []))

    def test_a_trade_that_would_be_saved_without_some_of_its_fills_is_not_saved(self):
        cands = self.three()
        journal = HalfLinking(held={cands[1].fills[0].key})
        done = ti.save(journal, cands, backup=False)
        self.assertEqual(done.trade_ids, [101, 103])
        self.assertEqual(done.failed, [(cands[1], "some of its fills are already on another trade in your journal, so "
                                                  "it was left out: open the file again to see which trade that is")])
        self.assertEqual(sorted(journal.saved), [101, 103])
        self.assertEqual([c.saved_id for c in cands], [101, None, 103])

    def test_a_duplicate_ticked_on_purpose_is_saved_although_its_fills_stay_where_they_are(self):
        cands = self.three()
        journal = HalfLinking(held={f.key for f in cands[1].fills})
        ti.mark_duplicates(cands, [J(7, "2026-12-01", "03:00", "MNQ", 25700.0, 2)], {f.key: 7 for f in cands[1].fills})
        self.assertDup(cands[1], 7, True)
        cands[1].include = True   # ticked again, and "import it anyway" answered with Yes
        done = ti.save(journal, cands, backup=False)
        self.assertEqual((done.trade_ids, done.failed), ([101, 102, 103], []))
        self.assertEqual(journal.linked[102], [])

    def test_for_a_copied_account_the_fills_get_keys_of_that_account(self):
        cands = B(*self.mnq())
        plain = [f.key for f in cands[0].fills]
        journal = FakeJournal([J(7, "2026-12-01", "01:35", "MNQ", 25600.0, 2, account_id=1)], stored_rows(cands[0], 7))
        done = ti.save(journal, cands, {"": 2}, backup=False)
        self.assertEqual((done.trade_ids, done.failed), ([101], []))
        self.assertEqual(journal.linked[101], [f"{k}@account:2" for k in plain])
        self.assertEqual([f.key for f in cands[0].fills], plain, "the candidate's own fills are left as they were")

    def test_a_fill_under_tradovates_own_number_never_gets_an_account_key(self):
        fills = [F("MNQZ6", "buy", 2, 25600.0, "01:35:00", key="csv:tradovate:fill:700000000101"),
                 F("MNQZ6", "sell", 2, 25630.5, "01:52:00", key="csv:tradovate:fill:700000000122")]
        cands = B(*fills)
        journal = FakeJournal([J(7, "2026-12-01", "01:35", "MNQ", 25600.0, 2, account_id=1)], stored_rows(cands[0], 7))
        ti.save(journal, cands, {"": 2}, backup=False)
        self.assertEqual(journal.linked[101], [f.key for f in fills])

    def test_plain_keys_wherever_no_other_account_holds_the_fills(self):
        for name, journal_account, chosen, file_account in (("nothing stored", None, {"": 2}, ""),
                                                            ("the same account", 2, {"": 2}, ""),
                                                            ("a trade without an account", None, {"": 2}, ""),
                                                            ("no account chosen", 1, {}, ""),
                                                            ("the file names its account", 1, {"A": 2}, "A")):
            with self.subTest(name):
                cands = B(*self.mnq(account=file_account))
                rows = [] if name == "nothing stored" else stored_rows(cands[0], 7)
                journal = FakeJournal([J(7, "2026-12-01", "01:35", "MNQ", 25600.0, 2, account_id=journal_account)], rows)
                ti.save(journal, cands, chosen, backup=False)
                self.assertEqual(journal.linked[101], [f.key for f in cands[0].fills])

    def test_a_reversal_keeps_its_halves_under_the_account_keys(self):
        cands = B(F("MNQZ6", "buy", 2, 25600.0, "01:35:00", key="a"), F("MNQZ6", "sell", 4, 25630.0, "01:52:00", key="b"),
                  F("MNQZ6", "buy", 2, 25620.0, "02:10:00", key="c"))
        rows = stored_rows(cands[0], 7) + stored_rows(cands[1], 8)
        journal = FakeJournal([J(7, "2026-12-01", "01:35", "MNQ", 25600.0, 2, account_id=1),
                               J(8, "2026-12-01", "01:52", "MNQ", 25630.0, 2, account_id=1)], rows)
        ti.save(journal, cands, {"": 2}, backup=False)
        self.assertEqual(journal.linked, {101: ["a@account:2", "b@account:2/close"],
                                          102: ["b@account:2/open", "c@account:2"]})


# ---- the line above the preview table ---------------------------------------------------------------------------------------

def bits(text: str) -> list[str]:
    return [b.strip() for b in text.split("·")]


class TestSummary(Case):
    def preview(self, cands, rows, problems=0):
        p = parsed([], rows=rows, problems=[ti.Problem(9 + i, "no quantity", "x") for i in range(problems)])
        return ti.Preview(None, p, cands)

    def test_one_of_each_is_singular(self):
        text = self.preview(B(*round_trip("MNQZ6", "buy", 1, 25600.0, 25610.0, "10:00:00", "10:05:00")), rows=1).summary()
        got = bits(text)
        self.assertEqual(len(got), 2, text)
        self.assertRegex(got[0], r"^1 row\b(?!s)")
        self.assertRegex(got[0], r"\b1 trade$")
        self.assertEqual(got[1], "1 new")

    def test_plurals(self):
        cands = B(*round_trip("MNQZ6", "buy", 1, 25600.0, 25610.0, "10:00:00", "10:05:00"),
                  *round_trip("MNQZ6", "buy", 1, 25600.0, 25610.0, "11:00:00", "11:05:00"))
        got = bits(self.preview(cands, rows=4).summary())
        self.assertEqual(len(got), 2)
        self.assertRegex(got[0], r"^4 rows\b")
        self.assertRegex(got[0], r"\b2 trades$")
        self.assertEqual(got[1], "2 new")

    def test_nothing_at_all(self):
        got = bits(self.preview([], rows=0).summary())
        self.assertRegex(got[0], r"^0 rows\b")
        self.assertRegex(got[0], r"\b0 trades$")
        self.assertEqual(got[1:], ["0 new"])

    def test_open_positions_are_counted_apart(self):
        cands = B(*round_trip("MNQZ6", "buy", 1, 25600.0, 25610.0, "10:00:00", "10:05:00"),
                  F("MNQZ6", "buy", 1, 25600.0, "11:00:00"), F("MGCG7", "buy", 1, 3650.0, "11:00:00"))
        text = self.preview(cands, rows=4).summary()
        got = bits(text)
        self.assertRegex(got[0], r"\b1 trade$", "open positions are not trades the import can make")
        self.assertIn("1 new", got)
        self.assertTrue(any(re.fullmatch(r"2 still open", b) for b in got), text)
        self.assertNotRegex(text, r"duplicate|already|couldn.t")

    def test_certain_duplicates(self):
        cands = B(*round_trip("MNQZ6", "buy", 2, 25600.0, 25630.5, "01:35:00", "01:52:00"),
                  *round_trip("MNQZ6", "buy", 2, 25700.0, 25730.5, "03:35:00", "03:52:00"),
                  *round_trip("MNQZ6", "buy", 2, 25800.0, 25830.5, "05:35:00", "05:52:00"))
        ti.mark_duplicates(cands, [J(1, "2026-12-01", "01:35", "MNQ", 25600.0, 2),
                                   J(2, "2026-12-01", "03:35", "MNQ", 25700.0, 2)])
        text = self.preview(cands, rows=6).summary()
        got = bits(text)
        self.assertRegex(got[0], r"^6 rows\b.*\b3 trades$")
        self.assertIn("1 new", got)
        self.assertIn("2 already in your journal", got)
        self.assertNotRegex(text, r"still open|couldn.t")

    def test_look_alikes_are_not_called_certain(self):
        cands = B(*round_trip("MNQZ6", "buy", 2, 25600.0, 25630.5, "01:35:00", "01:52:00"),
                  *round_trip("MNQZ6", "buy", 2, 25700.0, 25730.5, "03:35:00", "03:52:00"))
        ti.mark_duplicates(cands, [J(1, "2026-12-01", "01:35", "MNQ", 25600.0, 2),      # certain
                                   J(2, "2026-12-01", "03:40", "MNQ", 25705.0, 1)])     # a look-alike
        text = self.preview(cands, rows=4).summary()
        got = bits(text)
        self.assertIn("0 new", got)
        self.assertTrue(any(re.match(r"2 .*duplicates", b) for b in got), text)
        self.assertNotIn("2 already in your journal", got)

    def test_rows_that_could_not_be_read(self):
        cands = B(*round_trip("MNQZ6", "buy", 1, 25600.0, 25610.0, "10:00:00", "10:05:00"))
        one = self.preview(cands, rows=3, problems=1).summary()
        two = self.preview(cands, rows=4, problems=2).summary()
        self.assertTrue(any(re.fullmatch(r"1 row couldn.t be read", b) for b in bits(one)), one)
        self.assertTrue(any(re.fullmatch(r"2 rows couldn.t be read", b) for b in bits(two)), two)

    def test_everything_at_once(self):
        cands = B(*round_trip("MNQZ6", "buy", 2, 25600.0, 25630.5, "01:35:00", "01:52:00"),
                  *round_trip("MNQZ6", "buy", 2, 25700.0, 25730.5, "03:35:00", "03:52:00"),
                  F("MGCG7", "buy", 1, 3650.0, "11:00:00"))
        ti.mark_duplicates(cands, [J(1, "2026-12-01", "01:35", "MNQ", 25600.0, 2)])
        p = self.preview(cands, rows=7, problems=2)
        self.assertEqual((len(p.new), len(p.duplicates), len(p.still_open)), (1, 1, 1))
        got = bits(p.summary())
        self.assertEqual(len(got), 5, got)
        self.assertRegex(got[0], r"^7 rows\b.*\b2 trades$")
        self.assertEqual(got[1:4], ["1 new", "1 already in your journal", "1 still open"])
        self.assertRegex(got[4], r"^2 rows couldn.t be read$")

    def test_accounts_in_order_of_appearance(self):
        cands = B(*round_trip("MNQZ6", "buy", 1, 25600.0, 25610.0, "10:00:00", "10:05:00", account="B"),
                  *round_trip("MNQZ6", "buy", 1, 25600.0, 25610.0, "11:00:00", "11:05:00", account="A"),
                  *round_trip("MNQZ6", "buy", 1, 25600.0, 25610.0, "12:00:00", "12:05:00", account="B"))
        self.assertEqual(self.preview(cands, rows=6).accounts, ["B", "A"])
        self.assertEqual(self.preview([], rows=0).accounts, [""])

    def doubtful_file(self):
        maker = TestDoubt()
        p = parsed(maker.fills(), rows=8, problems=[maker.hole()])     # 7 readable rows + the one that isn't
        return ti.Preview(None, p, ti.build(p))

    def test_trades_to_check_are_counted_apart(self):
        text = self.doubtful_file().summary()
        got = bits(text)
        self.assertEqual(len(got), 5, text)
        self.assertRegex(got[0], r"^8 rows\b.*\b2 trades$")          # the new one and the doubtful one; not the open one
        self.assertEqual(got[1:4], ["1 new", "1 to check", "1 still open"])
        self.assertRegex(got[4], r"^1 row couldn.t be read$")

    def test_to_check_comes_after_the_duplicates(self):
        pre = self.doubtful_file()
        ti.mark_duplicates(pre.candidates, [J(1, "2026-12-01", "09:00", "MNQ", 25000.0, 1)])
        got = bits(pre.summary())
        self.assertEqual(got[1:5], ["0 new", "1 already in your journal", "1 to check", "1 still open"])

    def test_nothing_to_check_is_not_mentioned(self):
        cands = B(*round_trip("MNQZ6", "buy", 1, 25600.0, 25610.0, "10:00:00", "10:05:00"))
        self.assertNotIn("to check", self.preview(cands, rows=2, problems=1).summary())

    def test_the_whole_line_as_it_is_shown(self):
        self.assertEqual(self.doubtful_file().summary(),
                         "8 rows → 2 trades  ·  1 new  ·  1 to check  ·  1 still open  ·  1 row couldn’t be read")


if __name__ == "__main__":
    unittest.main()
