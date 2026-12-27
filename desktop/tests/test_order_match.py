"""Stop loss / take profit from orders, the pure matcher (order_match.py).

Every position and order here is made by hand (the last class writes a made-up Orders report and runs it through
trade_import): no CSV file is read and no database is opened. Expected values
come from the specification and from arithmetic written beside each test (MNQ: 0.25 tick = $0.50, so one point
on one contract is $2).

    .venv\\Scripts\\python.exe -I -B -X utf8 -m unittest discover -s tests -p "test_order_match.py" -v
"""
from __future__ import annotations

import atexit
import os
import shutil
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

CODE = Path(__file__).resolve().parents[1]
TESTS = Path(__file__).resolve().parent

# ---- never the live journal: a throw-away data folder, set before any app module is imported -----------------
TMP = Path(tempfile.mkdtemp(prefix="tj-order-match-")).resolve()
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

import order_match as om  # noqa: E402
import trade_import as ti  # noqa: E402
from order_match import (  # noqa: E402
    CANCELLED, FILLED, FOUND, LIMIT, MARKET, MOVED, NONE, NO_SOURCE, OTHER, REJECTED, SEVERAL, STATED, STOP,
    TRAILING, T_LAST_CHANGE, T_PLACEMENT, T_UNKNOWN, UNCLEAR, UNCOVERED, UNKNOWN, WORKING,
)

FILE = "the Orders file"
NO_STOP = "no stop order for this trade in the Orders file"
NO_TARGET = "no take-profit order for this trade in the Orders file"
NO_RISK = "no stop loss, so no risk"
STOP_CAVEAT = ("This is the price the order ended at: if you tightened it while the trade was open, the file "
               "doesn’t show the first price.")
TARGET_CAVEAT = "Each price is where that limit order ended; a target you moved shows only its last price."


# ---- helpers ---------------------------------------------------------------------------------------------------

def T(text: str) -> datetime:
    """'10:05:00' -> that time on 1 Dec 2026; a full 'YYYY-MM-DD HH:MM:SS' is taken as written."""
    return datetime.fromisoformat(text if len(text) > 8 else f"2026-12-01 {text}")


def src(timing: str = T_UNKNOWN, own_rows: bool = True) -> om.OrderSource:
    return om.OrderSource("orders", FILE, timing=timing, own_rows=own_rows)


COLUMNS = om.OrderSource("columns", "the file’s Stop loss / Take profit columns")


def P(ref: int = 1, opened: str | None = "10:00:00", closed: str | None = "10:05:00", *, long: bool = True,
      entries=(25600.0,), exits=None, qty: float = 1.0, traded: float | None = None, account: str = "A1",
      symbol: str = "MNQZ6", root: str = "MNQ", state: str = "closed", entry_ids=None, timed: bool = True,
      covered: bool = True, why: str = "", entry_keys=(), exit_keys=()) -> om.Position:
    """A trade: by default long 1 MNQZ6 at 25600 (order e{ref}, 10:00:00), closed at 25620 by a market order
    x{ref} at 10:05:00 (a short: closed at 25580)."""
    if exits is None:
        exits = () if closed is None else ((25620.0 if long else 25580.0, f"x{ref}"),)
    entries = tuple(entries)
    return om.Position(
        ref=ref, account=account, symbol=symbol, root=root, long=long, state=state, entry_prices=entries,
        entry_price=sum(entries) / len(entries) if entries else None, exits=tuple(exits), contracts=qty,
        traded=qty if traded is None else traded, entry_at=T(opened) if opened else None,
        exit_at=T(closed) if closed else None, timed=timed,
        entry_order_ids=frozenset((f"e{ref}",) if entry_ids is None else entry_ids),
        exit_order_ids=frozenset(i for _, i in exits if i), entry_keys=frozenset(entry_keys),
        exit_keys=frozenset(exit_keys), covered=covered, uncovered_why=why)


_line = 0


def O(side: str, kind: str, status: str, prices=(), at=(), oid: str = "", *, qty: float | None = 1.0,
      account: str = "A1", symbol: str = "MNQZ6", **more) -> om.OrderRecord:
    """One order the way the Orders reader will hand it over. `prices` and `at` take one value or several."""
    global _line
    _line += 1
    prices = (float(prices),) if isinstance(prices, (int, float)) else tuple(prices)
    times = tuple(sorted(T(t) if isinstance(t, str) else t for t in ((at,) if isinstance(at, (str, datetime))
                                                                    else at)))
    words = {STOP: "Stop", LIMIT: "Limit", MARKET: "Market"}
    if more.get("stop_limit"):
        words[STOP] = "Stop Limit"
    if more.get("trailing"):
        words[STOP] = "Trailing Stop"
    more.setdefault("label", f"{side.capitalize()} {words.get(kind, more.get('type_text', 'Other'))} order")
    more.setdefault("line", _line)
    return om.OrderRecord(account=account, symbol=symbol, side=side, kind=kind, status=status, prices=prices,
                          qty=qty, times=times, order_id=oid, **more)


def stop(price, at, oid: str = "s1", side: str = "sell", status: str = CANCELLED, **more) -> om.OrderRecord:
    return O(side, STOP, status, price, at, oid, **more)


def limit(price, at, oid: str = "l1", side: str = "sell", status: str = CANCELLED, **more) -> om.OrderRecord:
    return O(side, LIMIT, status, price, at, oid, **more)


def frame(*positions: om.Position) -> list[om.OrderRecord]:
    """The filled market orders that opened and closed these trades, as an Orders file lists them."""
    out = []
    for p in positions:
        for order_id in sorted(p.entry_order_ids):
            out.append(O("buy" if p.long else "sell", MARKET, FILLED, (), p.entry_at, order_id, qty=p.contracts,
                         account=p.account, symbol=p.symbol))
        for order_id in sorted(p.exit_order_ids - p.entry_order_ids):
            out.append(O("sell" if p.long else "buy", MARKET, FILLED, (), p.exit_at, order_id, qty=p.contracts,
                         account=p.account, symbol=p.symbol))
    return out


class Case(unittest.TestCase):
    def run_match(self, positions, orders, source=None) -> list[om.Protection]:
        got = om.match(positions, orders, source or src())
        self.assertEqual(len(got), len(positions))
        for g in got:
            self.assertTrue(g.stop_note, g)
            self.assertTrue(g.target_note, g)
        return got

    def one(self, position, orders, source=None) -> om.Protection:
        return self.run_match([position], frame(position) + list(orders), source)[0]

    def assertFound(self, g: om.Protection, price: float, risk: float | None = None):
        self.assertEqual((g.stop_state, g.stop), (FOUND, price), g.stop_note)
        if risk is not None:
            self.assertEqual(g.risk, risk, g.risk_note)

    def assertBlank(self, g: om.Protection, state: str, *phrases: str):
        """No stop, this state, these words in the reason; and with no stop there is no risk and no R."""
        self.assertEqual(g.stop_state, state, g.stop_note)
        self.assertIsNone(g.stop)
        for phrase in phrases:
            self.assertIn(phrase, g.stop_note)
        self.assertIsNone(g.risk)
        self.assertEqual(g.risk_note, NO_RISK)
        self.assertIsNone(g.rr)


# ---- the environment itself ------------------------------------------------------------------------------------

class TestSafety(Case):
    def test_data_folder_is_a_temp_folder(self):
        self.assertTrue(Path(config.DATA_DIR).resolve().is_relative_to(_SYSTEM_TEMP))
        self.assertNotIn("TradingJournal", Path(config.DATA_DIR).resolve().parts)

    def test_module_is_pure(self):
        """Only the standard library, config, fill_review and tracking: no Qt, no database, no importer."""
        text = (CODE / "order_match.py").read_text(encoding="utf-8")
        imports = [ln for ln in text.splitlines() if ln.startswith(("import ", "from "))]
        self.assertEqual(imports, ["from __future__ import annotations",
                                   "import math",
                                   "from bisect import bisect_left, bisect_right",
                                   "from dataclasses import dataclass, field",
                                   "from datetime import date, datetime, time, timedelta",
                                   "from itertools import accumulate",
                                   "from config import fmt_clock, fmt_num",
                                   "from fill_review import NO_RISK, NOT_PASSED, risk_and_rr",
                                   "from tracking import ("])

    def test_constants_are_the_specified_ones(self):
        self.assertEqual((om.LEAD_SECONDS, om.TAIL_SECONDS, om.STALE_SECONDS, om.NEAR_SECONDS), (5, 30, 600, 600))
        self.assertEqual(om.Protection(targets=(25630.5, 25650.0)).target, 25650.0)     # the furthest
        self.assertIsNone(om.Protection().target)


# ---- Matching --------------------------------------------------------------------------------------------------

class TestMatching(Case):
    def test_cancelled_stop_and_limit_give_sl_and_tp(self):
        g = self.one(P(), [stop(25580, "10:00:01"), limit(25640, "10:00:01")])
        self.assertFound(g, 25580.0, risk=40.0)                       # 20 points x $2 x 1 contract
        self.assertEqual(g.stop_note, "from your Sell Stop order at 25580 (order s1, timed 10:00:01 am). " + STOP_CAVEAT)
        self.assertEqual(g.targets, (25640.0,))
        self.assertEqual(g.target, 25640.0)
        self.assertEqual(g.targets_hit, frozenset())
        self.assertEqual(g.target_note,
                         "from your Sell Limit order at 25640 (order l1, timed 10:00:01 am). " + TARGET_CAVEAT)
        self.assertEqual(g.target_check, "")
        self.assertEqual(g.rr, 2.0)                                    # 40 points to the target / 20 to the stop
        self.assertIn("ticks", g.risk_note)

    def test_short_trade_mirrors_the_long(self):
        p = P(long=False)
        g = self.one(p, [stop(25620, "10:00:01", side="buy"), limit(25560, "10:00:01", side="buy")])
        self.assertFound(g, 25620.0, risk=40.0)
        self.assertIn("from your Buy Stop order at 25620", g.stop_note)
        self.assertEqual(g.targets, (25560.0,))
        self.assertEqual(g.rr, 2.0)

    def test_stopped_out_uses_stop_price_not_fill_price(self):
        p = P(exits=((25579.5, "s1"),))                                # slipped half a point past the stop
        g = self.one(p, [stop(25580, "10:05:00", status=FILLED)])
        self.assertFound(g, 25580.0, risk=40.0)
        self.assertIn("(order s1, filled: stopped out)", g.stop_note)

    def test_filled_limit_is_target_hit(self):
        p = P(exits=((25640.0, "l1"),))
        g = self.one(p, [limit(25640, "10:05:00", status=FILLED), stop(25580, "10:05:01")])
        self.assertFound(g, 25580.0)
        self.assertEqual(g.targets, (25640.0,))
        self.assertEqual(g.targets_hit, frozenset({25640.0}))
        self.assertIn("(order l1, filled: target hit)", g.target_note)

    def test_filled_orders_tied_by_order_number_not_time(self):
        p1 = P(1, "10:00:00", "10:05:00", exits=((25580.0, "s1"),))
        p2 = P(2, "11:00:00", "11:05:00")
        orders = frame(p1, p2) + [stop(25580, "11:02:00", "s1", status=FILLED),     # timed inside trade 2
                                  stop(25570, "11:03:00", "zz", status=FILLED)]     # belongs to no trade
        g1, g2 = self.run_match([p1, p2], orders)
        self.assertFound(g1, 25580.0)
        self.assertBlank(g2, NONE)
        self.assertEqual(g2.stop_note, NO_STOP)

    def test_entry_side_market_rejected_ignored(self):
        g = self.one(P(), [stop(25580, "10:02:00", "b1", side="buy"),               # entry side: never a stop
                           limit(25640, "10:02:30", "b2", side="buy"),
                           O("sell", MARKET, CANCELLED, (), "10:01:00", "m1"),
                           stop(25570, "10:01:00", "r1", status=REJECTED),
                           limit(25650, "10:01:00", "r2", status=REJECTED)])
        self.assertBlank(g, NONE)
        why = "a Sell {} timed 10:01:00 am was rejected, so it was never in place"
        self.assertEqual((g.stop_note, g.target_note), (why.format("Stop at 25570"), why.format("Limit at 25650")))
        self.assertEqual(g.targets, ())

    def test_working_order_on_closed_trade_not_counted(self):
        g = self.one(P(), [stop(25580, "10:00:01", status=WORKING), limit(25640, "10:00:01", status=WORKING)])
        self.assertBlank(g, NONE)
        why = "a Sell {} timed 10:00:01 am was still working when the file was downloaded, so it wasn’t counted"
        self.assertEqual((g.stop_note, g.target_note), (why.format("Stop at 25580"), why.format("Limit at 25640")))
        self.assertEqual((g.targets, g.target_check), ((), ""))

    def test_cancelled_order_without_a_time_is_never_a_member(self):
        g = self.one(P(), [stop(25580, ())])
        self.assertBlank(g, NONE)
        self.assertEqual(g.stop_note, NO_STOP)

    def test_stop_limit_uses_trigger_price(self):
        g = self.one(P(), [stop(25580, "10:00:01", stop_limit=True)])
        self.assertFound(g, 25580.0, risk=40.0)
        self.assertIn("from your Sell Stop Limit order at 25580", g.stop_note)

    def test_trailing_stop_blank(self):
        g = self.one(P(), [stop(25590, "10:05:01", trailing=True)])
        self.assertBlank(g, TRAILING)
        self.assertEqual(g.stop_note, "a trailing stop protected this trade: the file only shows where it ended "
                                      "(25590), not where it started")

    def test_unknown_type_or_status_with_stop_price_is_unclear(self):
        g = self.one(P(), [stop(25580, "10:01:00", status=UNKNOWN, status_text="Parked")])
        self.assertBlank(g, UNCLEAR)
        self.assertEqual(g.stop_note, "an order with a status/type the journal doesn’t know (“Parked”) may be "
                                      "this trade’s stop, so nothing was assumed")
        g = self.one(P(), [O("sell", OTHER, CANCELLED, 25580, "10:01:00", "o1", type_text="MIT")])
        self.assertBlank(g, UNCLEAR, "(“MIT”) may be this trade’s stop, so nothing was assumed")
        # tied by its order number instead of by its time
        p = P(exits=((25580.0, "o1"),))
        g = self.one(p, [O("sell", OTHER, FILLED, 25580, "12:00:00", "o1", type_text="MIT")])
        self.assertBlank(g, UNCLEAR, "(“MIT”)")
        # without a stop price it cannot be the stop: said under the take profit, the stop is simply not there
        g = self.one(P(), [O("sell", OTHER, CANCELLED, (), "10:01:00", "o1", type_text="MIT")])
        self.assertBlank(g, NONE)
        self.assertEqual(g.stop_note, NO_STOP)
        self.assertEqual(g.target_note, NO_TARGET + ". an order of a type the journal doesn’t know (“MIT”) is "
                                                    "near this trade and wasn’t counted")
        self.assertEqual(g.target_check, "")

    def test_unknown_type_and_status_names_the_type(self):
        g = self.one(P(), [O("sell", OTHER, UNKNOWN, (), "10:01:00", "o1", type_text="MIT", status_text="Parked")])
        self.assertIn("an order of a type the journal doesn’t know (“MIT”)", g.target_note)

    def test_order_without_a_number(self):
        g = self.one(P(), [stop(25580, "10:00:01", ""), limit(25640, "10:00:01", "")])
        self.assertIn("from your Sell Stop order at 25580 (timed 10:00:01 am). ", g.stop_note)
        self.assertIn("from your Sell Limit order at 25640 (timed 10:00:01 am). ", g.target_note)

    def test_unknown_status_limit_is_left_out_and_needs_a_look(self):
        g = self.one(P(), [stop(25580, "10:00:01"), limit(25640, "10:00:01", status=UNKNOWN, status_text="Parked")])
        self.assertFound(g, 25580.0)
        self.assertEqual(g.targets, ())
        why = "an order with a status the journal doesn’t know (“Parked”) is near this trade and wasn’t counted"
        self.assertEqual(g.target_note, f"{NO_TARGET}. {why}")
        self.assertEqual(g.target_check, why)

    def test_unknown_type_elsewhere_in_pool_does_not_flag(self):
        g = self.one(P(), [stop(25580, "10:00:01"),
                           O("sell", OTHER, CANCELLED, 25570, "12:00:00", "o1", type_text="MIT"),
                           stop(25560, "12:00:00", "u1", status=UNKNOWN, status_text="Parked"),
                           # inside the trade but on its entry side
                           O("buy", OTHER, CANCELLED, 25570, "10:02:00", "o2", type_text="MIT")])
        self.assertFound(g, 25580.0, risk=40.0)
        self.assertEqual(g.target_note, NO_TARGET)

    def test_unreadable_row_in_window_makes_unclear(self):
        p1, p2 = P(1), P(2, "12:00:00", "12:05:00")
        bad = O("", STOP, CANCELLED, (), "10:02:00", "q1", error="no stop price", line=7)
        g1, g2 = self.run_match([p1, p2], frame(p1, p2) + [bad, stop(25580, "10:00:01")])
        self.assertBlank(g1, UNCLEAR)
        self.assertEqual(g1.stop_note, "row 7 of the Orders file may be this trade’s stop but couldn’t be read "
                                       "(no stop price)")
        self.assertBlank(g2, NONE)
        self.assertEqual(g2.stop_note, NO_STOP)

    def test_unreadable_row_not_about_the_stop_does_not_flag(self):
        entry_side = O("buy", STOP, CANCELLED, (), "10:02:00", "q1", error="no stop price")
        other_account = O("sell", STOP, CANCELLED, (), "10:02:00", "q2", error="no stop price", account="A2")
        filled_elsewhere = O("sell", STOP, FILLED, (), "10:02:00", "q3", error="its rows disagree (Type)")
        bad_limit = O("sell", LIMIT, CANCELLED, (), "10:02:00", "q4", error="can’t read the time", line=9)
        g = self.one(P(), [entry_side, other_account, filled_elsewhere, bad_limit, stop(25580, "10:00:01"),
                           limit(25640, "10:00:01")])
        self.assertFound(g, 25580.0)
        # an unreadable LIMIT order cannot be the stop: the other targets are listed and the take profit is flagged
        self.assertEqual(g.targets, (25640.0,))
        self.assertIn("another limit order on row 9 couldn’t be read", g.target_note)
        self.assertEqual(g.target_check, "another limit order on row 9 couldn’t be read")

    def test_only_limit_order_unreadable(self):
        g = self.one(P(), [O("sell", LIMIT, CANCELLED, (), "10:02:00", "q4", error="can’t read the time", line=9)])
        self.assertEqual(g.target_check, "a limit order on row 9 couldn’t be read")

    def test_unreadable_exit_order_makes_unclear(self):
        p = P(exits=((25580.0, "s1"),))
        g = self.one(p, [stop(25580, "10:05:00", status=FILLED, error="its rows disagree (side)", line=11)])
        self.assertBlank(g, UNCLEAR, "row 11 of the Orders file", "(its rows disagree (side))")

    def test_unreadable_row_with_unknown_account_flags_every_account(self):
        p1, p2 = P(1), P(2, account="A2")
        bad = O("sell", STOP, CANCELLED, (), "10:02:00", "q1", error="no account", account="", line=5)
        g1, g2 = self.run_match([p1, p2], frame(p1, p2) + [bad])
        self.assertBlank(g1, UNCLEAR, "row 5")
        self.assertBlank(g2, UNCLEAR, "row 5")

    def test_untimed_unreadable_row_flags_only_its_day(self):
        p1 = P(1)                                                       # 1 December
        p2 = P(2, "2026-12-02 10:00:00", "2026-12-02 10:05:00")         # the day after: still within one day
        p3 = P(3, "2026-12-05 10:00:00", "2026-12-05 10:05:00")
        bad = O("sell", STOP, CANCELLED, (), (), "q1", error="can’t read the time “10:xx”", line=4,
                day=date(2026, 12, 1))
        g1, g2, g3 = self.run_match([p1, p2, p3], frame(p1, p2, p3) + [bad])
        self.assertBlank(g1, UNCLEAR, "row 4 of the Orders file may be this trade’s stop")
        self.assertBlank(g2, UNCLEAR, "row 4")
        self.assertBlank(g3, NONE)
        self.assertEqual(g3.stop_note, NO_STOP)
        # no readable day either: every trade on that account and contract
        nowhere = O("sell", STOP, CANCELLED, (), (), "q1", error="can’t read the date", line=4)
        for g in self.run_match([p1, p2, p3], frame(p1, p2, p3) + [nowhere]):
            self.assertBlank(g, UNCLEAR, "row 4")

    def test_every_position_gets_notes(self):
        found, bare = P(1), P(2, "11:00:00", "11:05:00")
        still_open = P(3, "12:00:00", None, state="open")
        doubt = P(4, "13:00:00", "13:05:00", state="doubt")
        uncovered = P(5, "14:00:00", "14:05:00", covered=False,
                      why="the Orders file doesn’t cover this trade (its order numbers aren’t in it)")
        positions = [found, bare, still_open, doubt, uncovered]
        got = self.run_match(positions, frame(*positions) + [stop(25580, "10:00:01")])
        self.assertEqual([g.stop_state for g in got], [FOUND, NONE, NONE, NONE, UNCOVERED])
        self.assertEqual([g.stop_note for g in got[1:]],
                         [NO_STOP, "still open", "not looked up: the trade itself may be wrong",
                          "the Orders file doesn’t cover this trade (its order numbers aren’t in it)"])
        self.assertEqual([g.target_note for g in got[1:]], [NO_TARGET] + [g.stop_note for g in got[2:]])
        for g in got:
            self.assertTrue(g.risk_note)
        for g in got[1:]:
            self.assertBlank(g, g.stop_state)

    def test_no_source_gives_every_trade_the_reason(self):
        why = "this report doesn’t list stop or target orders"
        positions = [P(1), P(2, "12:00:00", None, state="open")]
        got = self.run_match(positions, [stop(25580, "10:00:01")], om.OrderSource("none", none_reason=why))
        for g in got:
            self.assertBlank(g, NO_SOURCE)
            self.assertEqual((g.stop_note, g.target_note, g.targets), (why, why, ()))


# ---- Windows ---------------------------------------------------------------------------------------------------

class TestWindows(Case):
    def test_lead_and_tail_edges(self):
        for at, inside in (("09:59:55", True), ("09:59:54", False), ("10:05:30", True), ("10:05:31", False)):
            with self.subTest(at=at):
                g = self.one(P(), [stop(25580, at)])
                if inside:
                    self.assertFound(g, 25580.0)
                    self.assertIn(f"timed {at.lstrip('0')}", g.stop_note)
                else:
                    self.assertBlank(g, NONE, NO_STOP, "is near this trade but outside it")

    def test_lead_is_around_the_entry_orders_time_not_the_fill(self):
        """The entry order is timed 09:59:50 and filled at 10:00:00: 5 s before the ORDER is inside, and nothing
        between the two intervals is."""
        p = P()
        entry = O("buy", LIMIT, FILLED, 25600, "09:59:50", "e1")
        leave = O("sell", MARKET, FILLED, (), "10:05:00", "x1")
        for at, inside in (("09:59:45", True), ("09:59:44", False), ("09:59:55", True), ("09:59:57", False)):
            with self.subTest(at=at):
                g = self.run_match([p], [entry, leave, stop(25580, at)])[0]
                self.assertEqual(g.stop_state, FOUND if inside else NONE, g.stop_note)

    def test_timestamp_as_placement_or_cancel_time_both_match(self):
        placed = self.one(P(), [stop(25580, "10:00:01"), limit(25640, "10:00:01")])
        cancelled = self.one(P(), [stop(25580, "10:05:01"), limit(25640, "10:05:01")])
        for g in (placed, cancelled):
            self.assertFound(g, 25580.0, risk=40.0)
            self.assertEqual(g.targets, (25640.0,))

    def test_bracket_on_resting_limit_entry_matches_at_the_entry_orders_time(self):
        p = P(1, "09:40:00", "09:50:00")
        orders = [O("buy", LIMIT, FILLED, 25600, "09:00:00", "e1"), O("sell", MARKET, FILLED, (), "09:50:00", "x1"),
                  stop(25580, "09:00:01"), limit(25640, "09:00:01")]
        g = self.run_match([p], orders)[0]
        self.assertFound(g, 25580.0, risk=40.0)
        self.assertIn("timed 9:00:01 am", g.stop_note)
        self.assertEqual(g.targets, (25640.0,))

    def test_order_in_the_gap_while_a_limit_rests_is_not_a_member(self):
        p = P(1, "09:40:00", "09:50:00")
        orders = [O("buy", LIMIT, FILLED, 25600, "09:00:00", "e1"), O("sell", MARKET, FILLED, (), "09:50:00", "x1"),
                  stop(25580, "09:20:00"), limit(25640, "09:20:00")]   # cancelled while flat
        g = self.run_match([p], orders)[0]
        self.assertBlank(g, NONE)
        self.assertEqual(g.stop_note, NO_STOP)
        self.assertEqual((g.targets, g.target_note), ((), NO_TARGET))

    def test_market_longs_while_a_limit_rests_keep_their_stops(self):
        rest = P(1, "09:40:00", "09:50:00")
        first, second = P(2, "09:10:00", "09:15:00"), P(3, "09:20:00", "09:25:00")
        orders = [O("buy", LIMIT, FILLED, 25600, "09:00:00", "e1"), O("sell", MARKET, FILLED, (), "09:50:00", "x1"),
                  *frame(first, second),
                  stop(25580, "09:00:01", "s1"),      # placed with the resting limit
                  stop(25585, "09:10:01", "s2"),      # placed with the first market long
                  stop(25590, "09:25:01", "s3")]      # cancelled when the second market long ended
        g1, g2, g3 = self.run_match([first, second, rest], orders)
        self.assertFound(g1, 25585.0, risk=30.0)
        self.assertFound(g2, 25590.0, risk=20.0)
        self.assertFound(g3, 25580.0, risk=40.0)

    def _reversal(self):
        """Long 1 from 09:50, reversed at 10:00:00 by one market Sell for 2 (r1), short until 10:10."""
        long_ = P(1, "09:50:00", "10:00:00", exits=((25620.0, "r1"),))
        short = P(2, "10:00:00", "10:10:00", long=False, entries=(25620.0,), exits=((25600.0, "x2"),),
                  entry_ids=("r1",))
        orders = [O("buy", MARKET, FILLED, (), "09:50:00", "e1"),
                  O("sell", MARKET, FILLED, (), "10:00:00", "r1", qty=2),
                  O("buy", MARKET, FILLED, (), "10:10:00", "x2")]
        return long_, short, orders

    def test_reversal_orders_one_second_either_side_both_meanings(self):
        long_, short, orders = self._reversal()
        meanings = {
            # Timestamp = last change: the long's bracket is cancelled 1 s after the reversal
            "cancel time": (("10:00:01", "10:00:01"), ("10:10:01", "10:10:01")),
            # Timestamp = placement: the short's bracket is timed 1 s before / after the reversal
            "placement, a second before": (("09:50:01", "09:50:01"), ("09:59:59", "09:59:59")),
            "placement, a second after": (("09:50:01", "09:50:01"), ("10:00:01", "10:00:01")),
        }
        for name, (mine, theirs) in meanings.items():
            for timing in (T_UNKNOWN, T_PLACEMENT if name.startswith("placement") else T_LAST_CHANGE):
                with self.subTest(name=name, timing=timing):
                    brackets = [stop(25580, mine[0], "s1"), limit(25640, mine[1], "l1"),
                                stop(25640, theirs[0], "s2", side="buy"), limit(25590, theirs[1], "l2", side="buy")]
                    g1, g2 = self.run_match([long_, short], orders + brackets, src(timing))
                    self.assertFound(g1, 25580.0, risk=40.0)
                    self.assertEqual(g1.targets, (25640.0,))
                    self.assertFound(g2, 25640.0, risk=40.0)
                    self.assertEqual(g2.targets, (25590.0,))
                    self.assertEqual((g1.target_check, g2.target_check), ("", ""))

    def test_reversal_stops_beside_each_other_are_not_unfilled_entries(self):
        """A long's entry side is a short's stop side: at a reversal the two stops can be seconds apart."""
        long_, short, orders = self._reversal()
        rows = [stop(25580, ("09:50:01", "10:00:01"), "s1"), limit(25650, ("09:50:01", "10:00:01"), "l1"),
                stop(25640, ("10:00:02", "10:10:01"), "s2", side="buy"),
                limit(25590, ("10:00:02", "10:10:01"), "l2", side="buy")]      # one row per change of the order
        g1, g2 = self.run_match([long_, short], orders + rows)
        self.assertFound(g1, 25580.0, risk=40.0)
        self.assertFound(g2, 25640.0, risk=40.0)
        self.assertEqual((g1.targets, g2.targets), ((25650.0,), (25590.0,)))
        # the second trade is still open, its stop still working
        running = P(2, "10:00:00", None, long=False, state="open", entries=(25620.0,), entry_ids=("r1",))
        g1 = self.run_match([long_, running], orders[:2] + [
            stop(25580, "10:00:01", "s1"), stop(25640, "10:00:02", "s2", side="buy", status=WORKING)],
            src(T_LAST_CHANGE))[0]
        self.assertFound(g1, 25580.0, risk=40.0)

    def test_quick_flips_keep_both_stops(self):
        for name, first, second, at in (
                ("a short gap between them", ("09:59:59", "10:00:01"), ("10:00:03", "10:05:00"),
                 ("10:00:00", "10:00:04")),
                ("the second trade lasts 4 s", ("09:50:00", "10:00:00"), ("10:00:00", "10:00:04"),
                 ("10:00:00", "10:00:04"))):
            with self.subTest(name):
                p1, p2 = P(1, *first), P(2, *second, long=False)
                g1, g2 = self.run_match([p1, p2], frame(p1, p2) + [stop(25580, at[0], "s1"),
                                                                   stop(25640, at[1], "s2", side="buy")])
                self.assertFound(g1, 25580.0, risk=40.0)
                self.assertFound(g2, 25640.0, risk=80.0)

    def test_unfilled_entry_beside_a_reversal_is_still_unclear(self):
        """Long 09:50-10:00, then short. An extra short entry and its bracket are given up, at or near the reversal:
        that Sell Limit also fits the long, whose target it could have been."""
        long_, short, orders = self._reversal()
        for at in ("10:00:00", "10:00:01", "10:00:10", ("10:00:01", "10:00:40"), ("10:00:00", "10:09:59")):
            with self.subTest(at=at):
                extra = [limit(25660, at, "n1"), stop(25680, at, "n2", side="buy")]
                g2 = self.run_match([long_, short], orders + extra)[1]
                self.assertBlank(g2, UNCLEAR, "an entry order that never filled sits beside this Buy Stop")

    def test_reversal_by_one_stop_order(self):
        """A Sell Stop for 2 against a long of 1: it stops the long out and opens a short."""
        long_ = P(1, "10:00:00", "10:10:00", exits=((25579.75, "s1"),))
        short = P(2, "10:10:00", "10:20:00", long=False, entries=(25579.75,), exits=((25560.0, "x2"),),
                  entry_ids=("s1",))
        orders = [O("buy", MARKET, FILLED, (), "10:00:00", "e1"),
                  stop(25580, "10:00:01", "s1", status=FILLED, qty=2),
                  O("buy", MARKET, FILLED, (), "10:20:00", "x2"),
                  stop(25610, "10:00:03", "b0", side="buy"),     # beside the stop order's own time: not the short's
                  stop(25600, "10:10:01", "b2", side="buy")]     # the short's real stop
        g1, g2 = self.run_match([long_, short], orders)
        self.assertFound(g1, 25580.0, risk=40.0)
        self.assertIn("filled: stopped out", g1.stop_note)
        self.assertFound(g2, 25600.0, risk=40.5)                 # 20.25 points = 81 ticks x $0.50
        self.assertIn("(order b2, timed 10:10:01 am)", g2.stop_note)

    def _reentry(self):
        return P(1, "10:00:00", "10:05:00"), P(2, "10:05:20", "10:10:00")

    def test_same_direction_reentry_20s_order_in_overlap_contested_for_both(self):
        p1, p2 = self._reentry()
        g1, g2 = self.run_match([p1, p2], frame(p1, p2) + [stop(25580, "10:05:22")])
        self.assertBlank(g1, UNCLEAR)
        self.assertEqual(g1.stop_note, "a Sell Stop at 25580 timed 10:05:22 am sits between this trade and the next "
                                       "one (20 s apart) and could belong to either, so it wasn’t used")
        self.assertBlank(g2, UNCLEAR)
        self.assertEqual(g2.stop_note, "a Sell Stop at 25580 timed 10:05:22 am sits between this trade and the "
                                       "previous one (20 s apart) and could belong to either, so it wasn’t used")

    def test_same_direction_reentry_order_outside_overlap_assigned(self):
        p1, p2 = self._reentry()
        g1, g2 = self.run_match([p1, p2], frame(p1, p2) + [stop(25580, "10:05:10", "s1"),
                                                           stop(25585, "10:05:40", "s2")])
        self.assertFound(g1, 25580.0, risk=40.0)
        self.assertFound(g2, 25585.0, risk=30.0)

    def test_last_change_timing_drops_lead_placement_drops_tail(self):
        cases = {"09:59:57": {T_UNKNOWN: True, T_PLACEMENT: True, T_LAST_CHANGE: False},     # 3 s before the entry
                 "10:05:20": {T_UNKNOWN: True, T_PLACEMENT: False, T_LAST_CHANGE: True}}     # 20 s after the exit
        for at, wanted in cases.items():
            for timing, inside in wanted.items():
                with self.subTest(at=at, timing=timing):
                    g = self.one(P(), [stop(25580, at)], src(timing))
                    if inside:
                        self.assertFound(g, 25580.0, risk=40.0)
                    else:
                        self.assertBlank(g, NONE, NO_STOP)

    def _stale(self):
        """A stopless long ends 09:30:00; the next long opens 09:30:50; a Sell Stop is timed 09:31:00."""
        return P(1, "09:20:00", "09:30:00"), P(2, "09:30:50", "09:40:00")

    def test_stale_stop_after_previous_trade_is_unclear(self):
        q, p = self._stale()
        gq, gp = self.run_match([q, p], frame(q, p) + [stop(25580, "09:31:00")])
        self.assertBlank(gp, UNCLEAR)
        self.assertEqual(gp.stop_note, "a Sell Stop at 25580 timed 9:31:00 am may be left over from the trade that "
                                       "ended 1 min earlier (9:20:00 am), which has no stop of its own in the file, "
                                       "so it wasn’t used")
        self.assertBlank(gq, NONE)
        self.assertEqual(gq.stop_note, NO_STOP + ". A Sell Stop at 25580 timed 9:31:00 am is near this trade but "
                                                 "outside it; nothing ties it to the trade, so it wasn’t used.")

    def test_stale_limit_is_left_out_of_the_targets(self):
        q, p = self._stale()
        gq, gp = self.run_match([q, p], frame(q, p) + [limit(25640, "09:31:00")])
        self.assertEqual(gp.targets, ())
        self.assertIn("may be left over from the trade that ended 1 min earlier (9:20:00 am), which has no limit "
                      "order of its own in the file", gp.target_note)
        self.assertEqual(gp.target_check, gp.target_note.split(". ", 1)[1])
        self.assertEqual(gp.stop_note, NO_STOP)

    def test_stale_rule_ends_after_ten_minutes(self):
        q, p = P(1, "09:20:00", "09:30:00"), P(2, "09:39:00", "09:50:00")
        for at, stale in (("09:40:00", True), ("09:40:01", False)):     # 600 s / 601 s after the first trade ended
            with self.subTest(at=at):
                gp = self.run_match([q, p], frame(q, p) + [stop(25580, at)])[1]
                self.assertEqual(gp.stop_state, UNCLEAR if stale else FOUND, gp.stop_note)
                if stale:
                    self.assertIn("ended 10 min earlier", gp.stop_note)

    def test_stale_rule_off_when_previous_trade_has_its_own_stop(self):
        q, p = self._stale()
        gq, gp = self.run_match([q, p], frame(q, p) + [stop(25570, "09:20:01", "s0"), stop(25580, "09:31:00")])
        self.assertFound(gq, 25570.0, risk=60.0)
        self.assertFound(gp, 25580.0, risk=40.0)
        # ... also when that stop filled: a trade that was stopped out left no stop behind
        q = P(1, "09:20:00", "09:30:00", exits=((25570.0, "s0"),))
        gq, gp = self.run_match([q, p], frame(q, p)[:1] + frame(p) + [stop(25570, "09:20:01", "s0", status=FILLED),
                                                                    stop(25580, "09:31:00")])
        self.assertFound(gq, 25570.0)
        self.assertFound(gp, 25580.0)

    def test_stale_rule_off_under_placement(self):
        q, p = self._stale()
        gq, gp = self.run_match([q, p], frame(q, p) + [stop(25580, "09:31:00")], src(T_PLACEMENT))
        self.assertFound(gp, 25580.0, risk=40.0)
        self.assertBlank(gq, NONE, NO_STOP)

    def test_opposite_direction_neighbour_is_never_stale_or_contested(self):
        q, p = P(1, "09:20:00", "09:30:00", long=False), P(2, "09:30:10", "09:40:00")
        gq, gp = self.run_match([q, p], frame(q, p) + [stop(25580, "09:30:12")])
        self.assertFound(gp, 25580.0, risk=40.0)
        self.assertBlank(gq, NONE)
        self.assertEqual(gq.stop_note, NO_STOP)

    def test_unfilled_entry_beside_stop_in_tail_is_unclear(self):
        """A stopless long ends 10:05:00; ten seconds later an entry attempt with its bracket is abandoned."""
        orders = [limit(25590, "10:05:10", "n1", side="buy"), stop(25570, "10:05:10")]
        g = self.one(P(), orders)
        self.assertBlank(g, UNCLEAR)
        self.assertEqual(g.stop_note, "an entry order that never filled sits beside this Sell Stop (10:05:10 am), so "
                                      "it can’t be told whether the stop belonged to this trade or to that order")
        # six seconds apart is no longer "beside"
        g = self.one(P(), [limit(25590, "10:05:04", "n1", side="buy"), stop(25570, "10:05:10")])
        self.assertFound(g, 25570.0)

    def test_unfilled_entry_beside_resting_entry_is_unclear(self):
        p = P(1, "09:40:00", "09:50:00")
        orders = [O("buy", LIMIT, FILLED, 25600, "09:00:00", "e1"), O("sell", MARKET, FILLED, (), "09:50:00", "x1"),
                  limit(25590, "09:00:02", "n1", side="buy"),      # a second resting entry that never filled
                  stop(25570, "09:00:02"), limit(25640, "09:00:02")]
        g = self.run_match([p], orders)[0]
        self.assertBlank(g, UNCLEAR, "an entry order that never filled sits beside this Sell Stop (9:00:02 am)")
        self.assertEqual(g.targets, ())
        self.assertIn("an entry order that never filled sits beside this Sell Limit (9:00:02 am), so it can’t be "
                      "told whether the limit order belonged to this trade or to that order", g.target_note)
        self.assertTrue(g.target_check)

    def test_unreadable_contract_beside_a_stop_does_not_refuse_it(self):
        g = self.one(P(), [stop(25580, "10:00:01"), O("buy", LIMIT, CANCELLED, 25590, "10:00:02", "n1", symbol="",
                                                      error="no contract")])
        self.assertFound(g, 25580.0, risk=40.0)
        # on the same contract it still counts, whatever else is wrong with it
        g = self.one(P(), [stop(25580, "10:00:01"), O("buy", LIMIT, CANCELLED, (), "10:00:02", "n1",
                                                      error="no limit price")])
        self.assertBlank(g, UNCLEAR, "an entry order that never filled sits beside this Sell Stop")

    def test_order_before_two_resting_entries_fits_both(self):
        p1, p2 = P(1, "09:10:00", "09:15:00"), P(2, "09:40:00", "09:45:00")
        orders = [O("buy", LIMIT, FILLED, 25600, "09:00:00", "e1"), O("buy", LIMIT, FILLED, 25600, "09:00:01", "e2"),
                  O("sell", MARKET, FILLED, (), "09:15:00", "x1"), O("sell", MARKET, FILLED, (), "09:45:00", "x2"),
                  stop(25580, "09:00:02")]
        for g, other in zip(self.run_match([p1, p2], orders), ("next", "previous")):
            self.assertBlank(g, UNCLEAR)
            self.assertEqual(g.stop_note, f"a Sell Stop at 25580 timed 9:00:02 am fits both this trade and the {other} "
                                          "one, so it wasn’t used: it could belong to either")

    def test_open_position_contests_neighbours(self):
        done, running = P(1, "10:00:00", "10:05:00"), P(2, "10:05:10", None, state="open")
        g1, g2 = self.run_match([done, running], frame(done, running) + [stop(25580, "10:05:20")])
        self.assertBlank(g1, UNCLEAR, "sits between this trade and the next one (10 s apart)",
                         "could belong to either")
        self.assertBlank(g2, NONE)
        self.assertEqual(g2.stop_note, "still open")
        # an open position has no end: hours later it still contests
        late, running = P(3, "15:00:00", "15:05:00"), P(2, "10:05:10", None, state="open")
        g3, _ = self.run_match([late, running], frame(late, running) + [stop(25580, "15:00:01")])
        self.assertBlank(g3, UNCLEAR, "could belong to either")

    def test_position_with_no_entries_skipped_and_contests(self):
        headless = P(1, None, "10:00:00", entries=(), entry_ids=())
        p = P(2, "10:00:10", "10:05:00")
        g1, g2 = self.run_match([headless, p], frame(p) + [stop(25580, "10:00:12")])
        self.assertBlank(g1, NONE)
        self.assertEqual(g1.stop_note, "this file doesn’t contain the fills that opened this trade, so its stop "
                                       "can’t be worked out")
        self.assertBlank(g2, UNCLEAR, "sits between this trade and the previous one (10 s apart)")
        # its interval is open backwards: an order long before it is still contested with an earlier trade
        early = P(3, "08:00:00", "08:05:00")
        g1, g3 = self.run_match([headless, early], frame(early) + [stop(25580, "08:00:01")])
        self.assertBlank(g3, UNCLEAR, "could belong to either")

    def test_overnight_trade(self):
        p = P(1, "2026-12-01 23:50:00", "2026-12-02 00:20:00")
        g = self.one(p, [stop(25580, "2026-12-02 00:20:01"), limit(25640, "2026-12-01 23:50:01")])
        self.assertFound(g, 25580.0, risk=40.0)
        self.assertIn("timed 12:20:01 am", g.stop_note)
        self.assertEqual(g.targets, (25640.0,))

    def test_untimed_trade_not_matched_by_time(self):
        p = P(1, "00:00:00", "00:00:00", timed=False)
        g = self.one(p, [stop(25580, "10:01:00"), limit(25640, "10:01:00")])
        self.assertBlank(g, NONE)
        why = "the file gives no time for this trade, so orders can’t be matched to it"
        self.assertEqual((g.stop_note, g.target_note, g.targets), (why, why, ()))
        # a filled order is tied by its number, time or no time
        p = P(1, "00:00:00", "00:00:00", timed=False, exits=((25580.0, "s1"),))
        g = self.one(p, [stop(25580, "10:01:00", status=FILLED)])
        self.assertFound(g, 25580.0, risk=40.0)

    def test_untimed_trade_contests_its_days_orders(self):
        untimed, p = P(1, "00:00:00", "00:00:00", timed=False), P(2, "10:00:00", "10:05:00")
        g1, g2 = self.run_match([untimed, p], frame(p) + [stop(25580, "10:00:01")])
        self.assertBlank(g1, NONE, "the file gives no time for this trade")
        self.assertBlank(g2, UNCLEAR, "could belong to either")

    def test_near_miss_hint_in_none_note(self):
        g = self.one(P(), [stop(25580, "10:07:00")])
        self.assertBlank(g, NONE)
        self.assertEqual(g.stop_note, NO_STOP + ". A Sell Stop at 25580 timed 10:07:00 am is near this trade but "
                                                "outside it; nothing ties it to the trade, so it wasn’t used.")
        # 600 s outside is near, 601 s is not; and a stop another trade uses is not a near miss
        self.assertIn("is near this trade", self.one(P(), [stop(25580, "10:15:30")]).stop_note)
        self.assertEqual(self.one(P(), [stop(25580, "10:15:31")]).stop_note, NO_STOP)
        p1, p2 = P(1), P(2, "10:07:00", "10:12:00")
        g1, g2 = self.run_match([p1, p2], frame(p1, p2) + [stop(25570, "10:00:01", "s1"),
                                                           stop(25580, "10:07:01", "s2")])
        self.assertFound(g1, 25570.0)
        self.assertFound(g2, 25580.0)


# ---- Moved stops -----------------------------------------------------------------------------------------------

class TestMovedStops(Case):
    def test_stop_at_entry_blank(self):
        g = self.one(P(), [stop(25600, "10:05:01"), limit(25640, "10:05:01")])
        self.assertBlank(g, MOVED)
        self.assertEqual(g.stop_note, "the stop order ended at 25600, at your entry: moved to break-even, so it "
                                      "isn’t the planned stop")
        self.assertEqual(g.targets, (25640.0,))                         # the target is still read

    def test_stop_on_winning_side_blank(self):
        g = self.one(P(), [stop(25610, "10:05:01")])
        self.assertBlank(g, MOVED)
        self.assertEqual(g.stop_note, "the stop order ended at 25610, on the winning side of the entry 25600: it "
                                      "was moved after the entry, so the planned stop isn’t in the file")
        g = self.one(P(long=False), [stop(25590, "10:05:01", side="buy")])
        self.assertBlank(g, MOVED, "the stop order ended at 25590, on the winning side of the entry 25600")

    def test_two_stop_prices_blank_both_listed(self):
        g = self.one(P(), [stop(25580, "10:00:01", "s1"), stop(25590, "10:05:01", "s2")])
        self.assertBlank(g, SEVERAL)
        self.assertEqual(g.stop_note, "2 different stop prices for this trade (25580 / 25590): the stop was moved "
                                      "or replaced, so the planned stop isn’t known")

    def test_one_order_with_version_rows_two_prices_is_several(self):
        versions = stop((25580, 25595, 25599), ("10:00:01", "10:02:00", "10:05:01"))
        g = self.one(P(), [versions])
        self.assertBlank(g, SEVERAL, "3 different stop prices for this trade (25580 / 25595 / 25599)")

    def test_same_stop_price_twice_is_one_stop(self):
        g = self.one(P(), [stop(25580, "10:00:01", "s1"), stop(25580.0000000001, "10:05:01", "s2")])
        self.assertFound(g, 25580.0, risk=40.0)
        g = self.one(P(), [stop((25580, 25580), ("10:00:01", "10:05:01"))])
        self.assertFound(g, 25580.0, risk=40.0)

    def test_exit_past_stop_blank(self):
        p = P(exits=((25570.0, "x1"),))                                 # closed by a market order below the stop
        g = self.one(p, [stop(25580, "10:05:01")])
        self.assertBlank(g, MOVED)
        self.assertEqual(g.stop_note, "the position was closed at 25570, past the stop at 25580, so that stop "
                                      "wasn’t in place for the whole trade")
        short = P(long=False, exits=((25630.0, "x1"),))
        g = self.one(short, [stop(25620, "10:05:01", side="buy")])
        self.assertBlank(g, MOVED, "the position was closed at 25630, past the stop at 25620")
        # closed exactly at the stop price by a market order: not past it
        g = self.one(P(exits=((25580.0, "x1"),)), [stop(25580, "10:05:01")])
        self.assertFound(g, 25580.0)

    def test_two_leg_bracket_both_stops_filled_with_slippage_found(self):
        p = P(qty=2, exits=((25579.5, "s1"), (25579.25, "s2")))
        g = self.one(p, [stop(25580, "10:05:00", "s1", status=FILLED), stop(25580, "10:05:00", "s2", status=FILLED)])
        self.assertFound(g, 25580.0, risk=80.0)                         # 20 points x $2 x 2 contracts

    def test_stop_limit_not_judged_by_exit_past_stop(self):
        p = P(exits=((25570.0, "x1"),))
        g = self.one(p, [stop(25580, "10:05:01", stop_limit=True)])
        self.assertFound(g, 25580.0, risk=40.0)

    def test_scale_in_stop_between_entries_blank(self):
        p = P(entries=(25600.0, 25590.0), qty=2, entry_ids=("e1", "e1b"))
        g = self.one(p, [stop(25595, "10:05:01", qty=2)])
        self.assertBlank(g, MOVED)
        self.assertEqual(g.stop_note, "the stop 25595 sits between your entry prices (25590 to 25600), so it "
                                      "can’t be told whether it was the planned stop")
        # at one of the entry prices is "between" too, never "found"
        self.assertBlank(self.one(p, [stop(25590, "10:05:01", qty=2)]), MOVED, "sits between your entry prices")

    def test_scale_in_stop_beyond_all_entries_found(self):
        p = P(entries=(25600.0, 25590.0), qty=2, entry_ids=("e1", "e1b"))
        g = self.one(p, [stop(25580, "10:05:01", qty=2), limit(25596, "10:05:01", "l0", qty=2),
                         limit(25640, "10:05:01", "l1", qty=2)])
        self.assertFound(g, 25580.0, risk=60.0)                         # average entry 25595: 15 points x $2 x 2
        # a limit between the entry prices is not beyond every entry
        self.assertEqual(g.targets, (25640.0,))
        self.assertIn("a Sell Limit at 25596 isn’t beyond the entry", g.target_note)


# ---- Quantity --------------------------------------------------------------------------------------------------

class TestQuantity(Case):
    def test_stop_for_fewer_contracts_keeps_stop_blanks_risk(self):
        g = self.one(P(qty=3), [stop(25580, "10:00:01", qty=1), limit(25640, "10:00:01", qty=3)])
        self.assertFound(g, 25580.0)
        self.assertIsNone(g.risk)
        self.assertEqual(g.risk_note, "the stop order covered 1 of 3 contracts, so type the risk in")
        self.assertEqual(g.rr, 2.0)                                     # the planned R:R needs no dollars

    def test_stop_without_a_quantity_keeps_stop_blanks_risk(self):
        g = self.one(P(), [stop(25580, "10:00:01", qty=None)])
        self.assertFound(g, 25580.0)
        self.assertIsNone(g.risk)
        self.assertEqual(g.risk_note, "the stop order’s quantity couldn’t be read, so type the risk in")

    def test_oversized_cancelled_stop_unclear(self):
        g = self.one(P(), [stop(25580, "10:00:01", qty=2)])
        self.assertBlank(g, UNCLEAR)
        self.assertEqual(g.stop_note, "a Sell Stop for 2 with only 1 held may be an entry the other way, not a stop")
        # a limit is never judged by its size
        g = self.one(P(), [limit(25640, "10:00:01", qty=2)])
        self.assertEqual((g.targets, g.target_check), ((25640.0,), ""))

    def test_filled_stop_and_reverse_not_oversized(self):
        p = P(exits=((25580.0, "s1"),))
        g = self.one(p, [stop(25580, "10:05:00", status=FILLED, qty=2)])
        self.assertFound(g, 25580.0, risk=40.0)

    def test_two_legs_sum_to_position(self):
        g = self.one(P(qty=2), [stop(25580, "10:00:01", "s1", qty=1), stop(25580, "10:00:01", "s2", qty=1)])
        self.assertFound(g, 25580.0, risk=80.0)
        # one leg alone covers half
        g = self.one(P(qty=2), [stop(25580, "10:00:01", "s1", qty=1)])
        self.assertFound(g, 25580.0)
        self.assertEqual((g.risk, g.risk_note), (None, "the stop order covered 1 of 2 contracts, so type the risk in"))


# ---- Targets ---------------------------------------------------------------------------------------------------

class TestTargets(Case):
    def test_three_targets_furthest_is_main_all_kept(self):
        p = P(qty=3, exits=((25630.5, "l2"),))
        g = self.one(p, [limit(25650, "10:05:01", "l1"), limit(25630.5, "10:05:00", "l2", status=FILLED),
                         limit(25700, "10:05:01", "l3"), stop(25580, "10:05:01", qty=3)])
        self.assertEqual(g.targets, (25630.5, 25650.0, 25700.0))
        self.assertEqual(g.target, 25700.0)
        self.assertEqual(g.targets_hit, frozenset({25630.5}))
        self.assertEqual(g.target_note, "from your limit orders at 25630.5 (filled) · 25650 · 25700; the furthest "
                                        "from the entry is the Take profit. " + TARGET_CAVEAT)
        self.assertEqual(g.target_check, "")
        self.assertFound(g, 25580.0, risk=120.0)                        # 20 points x $2 x 3 contracts
        self.assertEqual(g.rr, 100 / 20)

    def test_short_targets_sorted_from_the_entry_down(self):
        g = self.one(P(long=False, qty=2, exits=((25590.0, "l1"),)),     # 2 contracts: for 1, one 1-lot replaced the other
                     [limit(25560, "10:05:01", "l2", side="buy"),
                      limit(25590, "10:05:00", "l1", side="buy", status=FILLED)])
        self.assertEqual(g.targets, (25590.0, 25560.0))
        self.assertEqual(g.targets_hit, frozenset({25590.0}))

    def test_limit_not_beyond_entry_left_out_others_kept(self):
        g = self.one(P(), [limit(25590, "10:00:01", "l1"), limit(25600, "10:00:01", "l2"),
                           limit(25640, "10:00:01", "l3")])
        self.assertEqual(g.targets, (25640.0,))
        self.assertIn("a Sell Limit at 25590 isn’t beyond the entry, so it wasn’t counted as a take profit",
                      g.target_note)
        self.assertIn("a Sell Limit at 25600 isn’t beyond the entry", g.target_note)
        self.assertTrue(g.target_note.startswith("from your Sell Limit order at 25640 (order l3, timed 10:00:01 am)"))
        self.assertTrue(g.target_note.endswith(TARGET_CAVEAT))
        self.assertEqual(g.target_check, "")

    def test_contested_limit_left_out_with_note(self):
        p1, p2 = P(1, "10:00:00", "10:05:00"), P(2, "10:05:20", "10:10:00")
        g1, g2 = self.run_match([p1, p2], frame(p1, p2) + [limit(25650, "10:00:01", "l1"),
                                                           limit(25640, "10:05:22", "l2")])
        why = "a Sell Limit at 25640 timed 10:05:22 am sits between this trade and the {} one (20 s apart) and " \
              "could belong to either, so it wasn’t used"
        self.assertEqual(g1.targets, (25650.0,))
        self.assertIn(why.format("next"), g1.target_note)
        self.assertEqual(g1.target_check, why.format("next"))
        self.assertEqual(g2.targets, ())
        self.assertEqual(g2.target_note, f"{NO_TARGET}. {why.format('previous')}")
        self.assertEqual(g2.target_check, why.format("previous"))
        # a refused LIMIT says nothing about the stop
        self.assertEqual((g1.stop_state, g1.stop_note, g2.stop_state, g2.stop_note), (NONE, NO_STOP, NONE, NO_STOP))

    def test_cancelled_nearest_with_market_exit_sets_target_check(self):
        g = self.one(P(), [limit(25650, "10:00:01", "l1"), limit(25630, "10:04:50", "l2"), stop(25580, "10:00:01")])
        self.assertEqual(g.targets, (25630.0, 25650.0))
        self.assertEqual(g.target_check, "the nearest (25630) was a limit order that was cancelled (timed "
                                         "10:04:50 am); if it was only an attempt to get out, it wasn’t a take "
                                         "profit (the Take profit is the furthest, 25650)")
        self.assertEqual((g.target, g.rr), (25650.0, 2.5))

    def test_replaced_target_sets_target_check(self):
        """Two 1-lot limit orders can't both be targets of one contract: one replaced the other. When the one that
        filled covers it, the other is the one replaced; else the furthest is kept, and flagged."""
        why = ("these limit orders add up to more contracts than the trade had, so one replaced another: check the "
               "Take profit")
        for gone, filled in ((25650, 25620), (25620, 25650)):
            with self.subTest(gone=gone):
                g = self.one(P(exits=((filled, "l2"),)), [
                    stop(25580, "10:05:01"), limit(gone, "10:02:00", "l1"),
                    limit(filled, "10:05:00", "l2", status=FILLED)])
                self.assertEqual((g.targets, g.target_check, g.rr), ((float(filled),), "", (filled - 25600) / 20))
                self.assertIn(f"{gone} was replaced (the ones that filled cover every contract), so it isn’t used",
                              g.target_note)
        stopped = P(exits=((25580.0, "s1"),))
        g = self.one(stopped, [stop(25580, "10:05:00", status=FILLED), limit(25650, "10:02:00", "l1"),
                               limit(25610, "10:05:00", "l2")])
        self.assertEqual((g.targets, g.target, g.target_check), ((25610.0, 25650.0), 25650.0, why))

    def test_a_2_lot_target_deleted_for_two_1_lots(self):
        """Partials when the plan changes: the 2-lot target is deleted and two 1-lots placed at other prices.
        The furthest of the two is the Take profit; the deleted one is in neither the Take profit nor the list."""
        p = P(qty=2, exits=((25620.0, "l2"), (25640.0, "l3")))
        orders = [stop(25580, "10:05:00", qty=2), limit(25650, "10:01:00", "l1", qty=2),
                  limit(25620, "10:03:00", "l2", status=FILLED), limit(25640, "10:05:00", "l3", status=FILLED)]
        for timing in (T_UNKNOWN, T_LAST_CHANGE):
            with self.subTest(timing=timing):
                g = self.one(p, orders, src(timing))
                self.assertEqual((g.targets, g.target, g.target_check), ((25620.0, 25640.0), 25640.0, ""))
                self.assertEqual(g.targets_hit, frozenset({25620.0, 25640.0}))
                self.assertEqual(g.rr, 40 / 20)
        # the second 1-lot cancelled by a stop-out: with the times of the last change the deleted one is known
        p = P(qty=2, exits=((25620.0, "l2"), (25580.0, "s1")))
        orders = [stop(25580, "10:05:00", status=FILLED), limit(25650, "10:01:00", "l1", qty=2),
                  limit(25620, "10:03:00", "l2", status=FILLED), limit(25640, "10:05:00", "l3")]
        g = self.one(p, orders, src(T_LAST_CHANGE))
        self.assertEqual((g.targets, g.target, g.target_check), ((25620.0, 25640.0), 25640.0, ""))
        # without them it can't be told which one replaced which: the furthest is kept, and flagged
        g = self.one(p, orders)
        self.assertEqual((g.target, g.target_check), (25650.0, "these limit orders add up to more contracts than "
                                                                "the trade had, so one replaced another: check the "
                                                                "Take profit"))

    def test_two_target_warnings_are_two_sentences(self):
        g = self.one(P(), [limit((25640, 25650), ("10:00:01", "10:03:00"), "l1"),
                           O("sell", LIMIT, CANCELLED, (), "10:02:00", "q4", error="can’t read the time", line=9)])
        self.assertEqual(g.target_check, "a take-profit order was moved (25640 / 25650), so its planned price isn’t "
                                         "known. a limit order on row 9 couldn’t be read")

    def test_one_cancelled_target_with_market_exit_no_check(self):
        g = self.one(P(), [limit(25650, "10:00:01", "l1")])
        self.assertEqual((g.targets, g.target_check), ((25650.0,), ""))

    def test_cancelled_targets_after_stop_out_no_check(self):
        p = P(qty=2, exits=((25580.0, "s1"),))
        g = self.one(p, [stop(25580, "10:05:00", status=FILLED, qty=2), limit(25630, "10:05:01", "l1"),
                         limit(25650, "10:05:01", "l2")])
        self.assertEqual(g.targets, (25630.0, 25650.0))
        self.assertEqual(g.target_check, "")
        self.assertEqual(g.targets_hit, frozenset())
        # ... nor when the nearest one filled and the runner was closed at the market
        p = P(qty=2, exits=((25630.0, "l1"), (25640.0, "x1")))
        g = self.one(p, [limit(25630, "10:03:00", "l1", status=FILLED), limit(25650, "10:05:01", "l2")])
        self.assertEqual((g.targets, g.target_check), ((25630.0, 25650.0), ""))

    def test_moved_target_left_out(self):
        moved = limit((25640, 25650), ("10:00:01", "10:03:00"), "l1")
        g = self.one(P(), [moved])
        why = "a take-profit order was moved (25640 / 25650), so its planned price isn’t known"
        self.assertEqual(g.targets, ())
        self.assertEqual(g.target_note, f"{NO_TARGET}. {why}")
        self.assertEqual(g.target_check, why)
        g = self.one(P(), [moved, limit(25700, "10:00:01", "l2")])
        self.assertEqual(g.targets, (25700.0,))
        self.assertIn(why, g.target_note)
        self.assertEqual(g.target_check, why)

    def test_target_tooltip_caveat(self):
        g = self.one(P(), [stop(25580, "10:00:01"), limit(25640, "10:00:01")])
        self.assertTrue(g.target_note.endswith(
            "Each price is where that limit order ended; a target you moved shows only its last price."))
        self.assertTrue(g.stop_note.endswith(
            "This is the price the order ended at: if you tightened it while the trade was open, the file "
            "doesn’t show the first price."))
        several = self.one(P(), [limit(25640, "10:00:01", "l1"), limit(25660, "10:00:01", "l2"),
                                 limit(25590, "10:00:01", "l3")])
        self.assertTrue(several.target_note.endswith(TARGET_CAVEAT))


# ---- Accounts and contracts ------------------------------------------------------------------------------------

class TestAccountsAndContracts(Case):
    def test_two_copied_accounts_keep_their_own_orders(self):
        p1, p2 = P(1, account="DEMO-25K-01"), P(2, account="DEMO-50K-02", qty=2)
        orders = frame(p1, p2) + [stop(25580, "10:00:01", "s1", account="DEMO-25K-01"),
                                  stop(25575, "10:00:01", "s2", account="DEMO-50K-02", qty=2),
                                  limit(25640, "10:00:01", "l1", account="DEMO-25K-01"),
                                  limit(25660, "10:00:01", "l2", account="DEMO-50K-02", qty=2)]
        g1, g2 = self.run_match([p1, p2], orders)
        self.assertFound(g1, 25580.0, risk=40.0)
        self.assertEqual(g1.targets, (25640.0,))
        self.assertFound(g2, 25575.0, risk=100.0)                       # 25 points x $2 x 2 contracts
        self.assertEqual(g2.targets, (25660.0,))

    def test_two_contract_months_not_mixed(self):
        p1, p2 = P(1, symbol="MNQZ6"), P(2, symbol="MNQH7", entries=(25800.0,), exits=((25820.0, "x2"),))
        orders = frame(p1, p2) + [stop(25580, "10:00:01", "s1", symbol="MNQZ6"),
                                  stop(25780, "10:00:01", "s2", symbol="MNQH7"),
                                  stop(25500, "10:00:01", "s3", symbol="MNQ")]       # the bare root is neither
        g1, g2 = self.run_match([p1, p2], orders)
        self.assertFound(g1, 25580.0, risk=40.0)
        self.assertFound(g2, 25780.0, risk=40.0)

    def test_accountless_position_with_separate_orders_file_uncovered(self):
        p = P(account="")
        g = self.one(p, [stop(25580, "10:00:01", account="")], src(own_rows=False))
        self.assertBlank(g, UNCOVERED)
        self.assertEqual(g.stop_note, "this file doesn’t say which account the trade is on, so orders can’t be "
                                      "matched to it")
        self.assertEqual(g.target_note, g.stop_note)

    def test_accountless_orders_file_alone_still_matches(self):
        p = P(account="")
        g = self.one(p, [stop(25580, "10:00:01", account="")], src(own_rows=True))
        self.assertFound(g, 25580.0, risk=40.0)

    def test_uncovered_position_gets_its_reason(self):
        why = "the Orders file’s times for this trade’s own orders don’t line up with the Fills file (order e1)"
        g = self.one(P(covered=False, why=why), [stop(25580, "10:00:01")], src(own_rows=False))
        self.assertBlank(g, UNCOVERED)
        self.assertEqual((g.stop_note, g.target_note), (why, why))


# ---- Clock -----------------------------------------------------------------------------------------------------

HOUR = 3600


class TestClock(Case):
    def test_clock_check_same_from_market_orders(self):
        # resting orders may sit for hours: only the market orders are asked
        self.assertEqual(om.clock_check([(MARKET, 0), (MARKET, 1), (MARKET, 2), (LIMIT, 3000), (STOP, 7200)]),
                         ("same", ""))
        self.assertEqual(om.clock_check([(MARKET, -5)]), ("same", ""))
        self.assertEqual(om.clock_check([(MARKET, 60), (MARKET, 60)]), ("same", ""))
        self.assertEqual(om.clock_check([(MARKET, 1), (MARKET, 2), (MARKET, 9000)])[0], "same")   # median 2

    def test_clock_check_different_when_timestamp_is_utc(self):
        verdict, why = om.clock_check([(MARKET, 11 * HOUR), (MARKET, 11 * HOUR + 1), (LIMIT, 2)])
        self.assertEqual(verdict, "different")
        self.assertEqual(why, "The Orders report’s Timestamp and Fill Time columns are on different clocks (about "
                              "11 hours apart), so order times can’t be trusted. No stop loss or take profit was read.")
        verdict, why = om.clock_check([(MARKET, -5 * HOUR - 1800)])
        self.assertEqual(verdict, "different")
        self.assertIn("(about 5.5 hours apart)", why)
        self.assertEqual(om.clock_check([(MARKET, 61)])[0], "different")
        verdict, why = om.clock_check([(MARKET, -6)])
        self.assertEqual(verdict, "different")
        self.assertIn("(6 seconds apart)", why)

    def test_clock_check_unknown_without_quick_fills(self):
        why = ("The Orders report’s Timestamp column couldn’t be checked against its Fill Time column (no order "
               "filled within 15 minutes of its Timestamp), so order times can’t be trusted. No stop loss or take "
               "profit was read.")
        self.assertEqual(om.clock_check([(LIMIT, 1800), (STOP, 5000)]), ("unknown", why))
        self.assertEqual(om.clock_check([]), ("unknown", why))
        self.assertEqual(om.clock_check([(LIMIT, 900)]), ("unknown", why))
        early = why.replace("no order filled within 15 minutes of its Timestamp",
                            "an order’s Fill Time is earlier than its Timestamp")
        self.assertEqual(om.clock_check([(LIMIT, -6), (LIMIT, 20)]), ("unknown", early))
        self.assertEqual(om.clock_check([(LIMIT, 899), (STOP, 5000)]), ("same", ""))

    def test_timing_last_change_needs_three_resting_fills(self):
        timing, note = om.timing_of([(STOP, 0), (STOP, 1), (STOP, -5), (MARKET, 0)])
        self.assertEqual(timing, T_LAST_CHANGE)
        self.assertEqual(note, "Order times: Timestamp is each order’s last change (it equals the fill time on 3 "
                               "resting orders).")
        self.assertEqual(om.timing_of([(LIMIT, 0), (STOP, 1), (MARKET, 0), (MARKET, 0)])[0], T_UNKNOWN)
        self.assertEqual(om.timing_of([(LIMIT, 0), (STOP, 1), (LIMIT, 6)])[0], T_UNKNOWN)
        # a limit order at the market fills the second it is placed: it proves nothing, but one that rested disproves
        self.assertEqual(om.timing_of([(LIMIT, 0), (LIMIT, 1), (LIMIT, 2), (STOP, 0), (STOP, 0)])[0], T_UNKNOWN)
        self.assertEqual(om.timing_of([(STOP, 0), (STOP, 1), (STOP, 2), (LIMIT, 600)])[0], T_UNKNOWN)

    def test_timing_unknown_otherwise(self):
        plain = ("Order times: the file doesn’t settle whether Timestamp is when an order was placed or when it "
                 "last changed, so an order timed where two trades meet is left unassigned.")
        self.assertEqual(om.timing_of([]), (T_UNKNOWN, plain))
        self.assertEqual(om.timing_of([(MARKET, 0), (MARKET, 500)]), (T_UNKNOWN, plain))
        self.assertEqual(om.timing_of([(LIMIT, 0), (LIMIT, 60)]), (T_UNKNOWN, plain))
        self.assertEqual(om.timing_of([(LIMIT, 0), (LIMIT, 61), (STOP, 2400), (LIMIT, 1)]),
                         (T_UNKNOWN, plain + " (2 resting orders show a Timestamp well before their fill)"))
        self.assertEqual(om.timing_of([(LIMIT, 300)]),
                         (T_UNKNOWN, plain + " (1 resting order shows a Timestamp well before its fill)"))
        # the matcher never hears "placement" from the file
        self.assertNotEqual(om.timing_of([(LIMIT, 300), (STOP, 400), (LIMIT, 500)])[0], T_PLACEMENT)

    def _shared(self, offset: float, *rows):
        """(order id, journal time) -> the triple anchor_offsets takes, the Orders clock `offset` seconds ahead."""
        return [(oid, T(when) + timedelta(seconds=offset), T(when)) for oid, when in rows]

    def test_offset_from_shared_order_ids(self):
        got = om.anchor_offsets(self._shared(11 * HOUR, ("101", "10:00:00"), ("102", "10:05:00"),
                                             ("103", "11:00:00")))
        self.assertTrue(got.ok)
        self.assertEqual(got.refusal, "")
        self.assertEqual(got.offsets, (11 * HOUR,))
        self.assertEqual([a[2] for a in got.anchors], ["101", "102", "103"])
        self.assertIn("102", [a[2] for a in got.anchors])
        self.assertNotIn("999", [a[2] for a in got.anchors])
        # an order's Timestamp as the Orders file writes it -> journal time, with no second reading
        self.assertEqual(got.to_journal(T("21:00:01")), (T("10:00:01"), None))
        self.assertEqual(got.to_journal(T("2026-12-02 03:00:00")), (T("16:00:00"), None))     # after the last anchor
        self.assertEqual(got.to_journal(T("20:00:00")), (T("09:00:00"), None))                 # before the first
        # the journal ahead of the Orders clock
        back = om.anchor_offsets(self._shared(-5 * HOUR, ("101", "10:00:00")))
        self.assertEqual(back.offsets, (-5 * HOUR,))
        self.assertEqual(back.to_journal(T("05:00:01")), (T("10:00:01"), None))

    def test_one_second_truncation_accepted(self):
        shared = (self._shared(11 * HOUR - 1, ("101", "10:00:00")) + self._shared(11 * HOUR + 2, ("102", "10:05:00"))
                  + self._shared(11 * HOUR + 3, ("103", "10:10:00")))
        got = om.anchor_offsets(shared)
        self.assertEqual(got.offsets, (11 * HOUR,))                      # snapped to the quarter hour
        self.assertEqual([a[2] for a in got.anchors], ["101", "102"])    # 3 s off is not an anchor
        self.assertNotIn("103", [a[2] for a in got.anchors])
        self.assertEqual(got.to_journal(T("21:00:00")), (T("10:00:00"), None))

    def test_multi_fill_order_15_minutes_apart_uses_consensus(self):
        """Order 200 filled at 10:00 and 10:15; the Orders file writes one Fill Time for it (21:15)."""
        written = T("21:15:00")
        multi = [("200", written, T("10:00:00")), ("200", written, T("10:15:00"))]    # 11:15 and 11:00 apart
        got = om.anchor_offsets(multi + self._shared(11 * HOUR, ("101", "09:00:00"), ("102", "12:00:00")))
        self.assertEqual(got.offsets, (11 * HOUR,))
        self.assertIn("200", [a[2] for a in got.anchors])
        self.assertIn((written, 11 * HOUR, "200"), got.anchors)
        self.assertEqual([a[0] for a in got.anchors], sorted(a[0] for a in got.anchors))   # by written time
        # alone it settles nothing: no order has exactly one candidate
        alone = om.anchor_offsets(multi)
        self.assertFalse(alone.ok)
        self.assertEqual(alone.refusal, "The Orders file’s times don’t line up with the Fills file, so its orders "
                                        "can’t be placed in time. No stop loss or take profit was read.")
        # neither of its candidates agreed by the rest of the file: not an anchor
        got = om.anchor_offsets(multi + self._shared(10 * HOUR, ("101", "09:00:00")))
        self.assertTrue(got.ok)
        self.assertNotIn("200", [a[2] for a in got.anchors])

    def test_three_offsets_or_30_minute_gap_refused(self):
        three = (self._shared(9 * HOUR, ("101", "09:00:00")) + self._shared(10 * HOUR, ("102", "10:00:00"))
                 + self._shared(11 * HOUR, ("103", "11:00:00")))
        got = om.anchor_offsets(three)
        self.assertFalse(got.ok)
        why = ("The Orders file’s and the Fills file’s clocks don’t match. Download both again on the same day. No stop "
               "loss or take profit was read.")
        self.assertEqual(got.refusal, why)
        self.assertEqual(got.anchors, ())
        half = self._shared(11 * HOUR, ("101", "09:00:00")) + self._shared(10 * HOUR + 1800, ("102", "10:00:00"))
        got = om.anchor_offsets(half)
        self.assertFalse(got.ok)
        self.assertEqual(got.refusal, why)
        # nothing lines up at all (7 minutes out), and nothing shared
        for shared in (self._shared(11 * HOUR + 420, ("101", "09:00:00")), []):
            got = om.anchor_offsets(shared)
            self.assertFalse(got.ok)
            self.assertIn("don’t line up with the Fills file", got.refusal)
        with self.assertRaises(ValueError):
            got.to_journal(T("10:00:00"))

    def _dst(self):
        """The Orders clock is 10 h ahead of the journal on 3 Oct and 11 h ahead on 5 Oct (it changed between)."""
        return om.anchor_offsets([("101", T("2026-10-03 10:00:00"), T("2026-10-03 00:00:00")),
                                  ("102", T("2026-10-05 10:00:00"), T("2026-10-04 23:00:00"))])

    def _dst_stop(self, clock: om.Anchors, written: str, price: float, oid: str, **more) -> om.OrderRecord:
        first, second = clock.to_journal(T(written))
        return stop(price, first, oid, alt_times=() if second is None else (second,), **more)

    def test_dst_weekend_only_ambiguous_records_flagged(self):
        clock = self._dst()
        self.assertEqual(clock.offsets, (10 * HOUR, 11 * HOUR))
        # written 4 Oct 12:00:01 sits between the anchors, nearer the second: 01:00:01 (11 h) or 02:00:01 (10 h)
        self.assertEqual(clock.to_journal(T("2026-10-04 12:00:01")),
                         (T("2026-10-04 01:00:01"), T("2026-10-04 02:00:01")))
        # ... nearer the first: the 10 h reading comes first
        self.assertEqual(clock.to_journal(T("2026-10-03 12:00:00")),
                         (T("2026-10-03 02:00:00"), T("2026-10-03 01:00:00")))
        before = P(1, "2026-10-02 23:00:00", "2026-10-02 23:10:00")      # before the first anchor: one reading
        doubt = P(2, "2026-10-04 01:00:00", "2026-10-04 01:30:00")       # the stop is inside only under 11 h
        other = P(3, "2026-10-04 02:00:00", "2026-10-04 02:30:00", long=False)   # another direction: untouched
        after = P(4, "2026-10-05 01:00:00", "2026-10-05 01:10:00")       # after the last anchor: one reading
        positions = [before, doubt, other, after]
        orders = frame(*positions) + [
            self._dst_stop(clock, "2026-10-03 09:00:01", 25570, "s1"),
            self._dst_stop(clock, "2026-10-04 12:00:01", 25580, "s2", line=12),
            self._dst_stop(clock, "2026-10-04 13:00:01", 25630, "s3", side="buy"),   # 02:00:01 or 03:00:01
            self._dst_stop(clock, "2026-10-05 12:00:01", 25590, "s4")]
        self.assertEqual(orders[-4].alt_times, ())
        self.assertEqual(orders[-1].alt_times, ())
        g1, g2, g3, g4 = self.run_match(positions, orders)
        self.assertFound(g1, 25570.0, risk=60.0)
        self.assertBlank(g2, UNCLEAR)
        self.assertEqual(g2.stop_note, "the PC’s clock changed (daylight saving) around a Sell Stop at 25580 on "
                                       "row 12, so it can’t be told whether it belongs to this trade")
        self.assertBlank(g3, UNCLEAR, "the PC’s clock changed (daylight saving) around a Buy Stop at 25630")
        self.assertFound(g4, 25590.0, risk=20.0)

    def test_dst_doubt_flags_the_trade_of_the_other_reading_too(self):
        first = P(1, "2026-10-04 01:00:00", "2026-10-04 01:30:00")
        second = P(2, "2026-10-04 02:00:00", "2026-10-04 02:30:00")
        record = stop(25580, "2026-10-04 01:00:01", alt_times=(T("2026-10-04 02:00:01"),), line=12)
        g1, g2 = self.run_match([first, second], frame(first, second) + [record])
        for g in (g1, g2):
            self.assertBlank(g, UNCLEAR, "the PC’s clock changed (daylight saving)", "on row 12")

    def test_dst_record_same_answer_both_ways_is_used(self):
        clock = self._dst()
        p = P(1, "2026-10-04 01:00:00", "2026-10-04 03:00:00")           # holds 01:00:01 and 02:00:01 alike
        record = self._dst_stop(clock, "2026-10-04 12:00:01", 25580, "s1")
        self.assertEqual(record.alt_times, (T("2026-10-04 02:00:01"),))
        g = self.one(p, [record])
        self.assertFound(g, 25580.0, risk=40.0)
        self.assertIn("timed 1:00:01 am", g.stop_note)


# ---- Risk ------------------------------------------------------------------------------------------------------

class TestRisk(Case):
    def test_risk_and_rr_values(self):
        risk, how, rr = om.risk_and_rr("MNQ", 25600.0, 25580.0, 25640.0, 2, 2)
        self.assertEqual((risk, rr), (80.0, 2.0))                       # 20 points = 80 ticks x $0.50 x 2
        self.assertEqual(how, "20 ÷ 0.25 = 80 ticks × $0.50 × 2 contracts")
        self.assertEqual(om.risk_and_rr("MNQ", 25600.0, 25580.0, 25640.0, 2, 2, stop_qty=2)[::2], (80.0, 2.0))
        self.assertEqual(om.risk_and_rr("MNQ", 25600.0, 25580.0, 25640.0, 2, 2, stop_qty=3)[0], 80.0)
        self.assertEqual(om.risk_and_rr("MGC", 4100.0, 4104.0, 4090.0, 3, 3)[::2], (120.0, 2.5))   # short, $10 a point
        self.assertEqual(om.risk_and_rr("MNQ", 25600.0, None, 25640.0, 2, 2), (None, "no stop loss, so no risk", None))
        risk, _, rr = om.risk_and_rr("MNQ", 25600.0, 25580.0, None, 2, 2)
        self.assertEqual((risk, rr), (80.0, None))
        self.assertEqual(om.risk_and_rr("MNQ", 25600.0, 25580.0, 25640.0, 3, 3, stop_qty=1),
                         (None, "the stop order covered 1 of 3 contracts, so type the risk in", 2.0))
        self.assertEqual(om.risk_and_rr("MNQ", 25600.0, 25580.0, 25640.0, 3, 3, stop_qty=None),
                         (None, "the stop order’s quantity couldn’t be read, so type the risk in", 2.0))

    def test_unknown_contract_stop_kept_risk_blank(self):
        g = self.one(P(symbol="XYZZ6", root="XYZ"), [stop(25580, "10:00:01", symbol="XYZZ6"),
                                                     limit(25640, "10:00:01", symbol="XYZZ6")])
        self.assertFound(g, 25580.0)
        self.assertIsNone(g.risk)
        self.assertEqual(g.risk_note, "no tick size / tick value for XYZ (CONTRACT_SPECS in config.py)")
        self.assertEqual(g.rr, 2.0)

    def test_scaled_in_and_out_risk_blank(self):
        p = P(qty=2, traded=3)
        g = self.one(p, [stop(25580, "10:00:01", qty=2), limit(25640, "10:00:01", qty=2)])
        self.assertFound(g, 25580.0)
        self.assertIsNone(g.risk)
        self.assertEqual(g.risk_note, "scaled in and out: the dollars at risk depend on which contracts were open "
                                      "when, so type the risk in")
        self.assertEqual(g.rr, 2.0)

    def test_plain_scale_in_risk_exact(self):
        # 1 at 25600 + 1 at 25590, stop 25580: $40 + $20 = $60 = 15 points from the average 25595 x $2 x 2
        self.assertEqual(om.risk_and_rr("MNQ", 25595.0, 25580.0, None, 2, 2)[0], 60.0)
        p = P(entries=(25600.0, 25590.0), qty=2, entry_ids=("e1", "e1b"))
        self.assertFound(self.one(p, [stop(25580, "10:00:01", qty=2)]), 25580.0, risk=60.0)

    def test_rr_equals_editor_auto_value(self):
        entry, stop_, target = 25600.25, 25580.0, 25633.0
        want = config.risk_reward(entry, stop_, target)[0]
        self.assertEqual(want, abs(target - entry) / abs(entry - stop_))
        self.assertNotEqual(want, round(want, 2))                       # the unrounded value, as the editor keeps it
        self.assertEqual(om.risk_and_rr("MNQ", entry, stop_, target, 1, 1)[2], want)
        g = self.one(P(entries=(entry,)), [stop(stop_, "10:00:01"), limit(target, "10:00:01")])
        self.assertEqual(g.rr, want)
        # nothing to divide by: no R:R, and never an exception
        self.assertIsNone(om.risk_and_rr("MNQ", entry, stop_, None, 1, 1)[2])
        self.assertIsNone(om.risk_and_rr("MNQ", entry, None, target, 1, 1)[2])


# ---- Stop loss / Take profit columns of a CSV row (the same matcher, row-bound records) --------------------------

def cell(kind: str, price, row: int, header: str, *, key: str | None = None, side: str = "sell",
         **more) -> om.OrderRecord:
    key = f"g#{row}" if key is None else key
    more.setdefault("bound_in", f"{key}|in")
    more.setdefault("bound_out", f"{key}|out")
    return O(side, kind, STATED, price, (), qty=None, line=row, label=f"the “{header}” column", **more)


def row_trade(ref: int, row: int, **more) -> om.Position:
    return P(ref, entry_keys=(f"g#{row}|in",), exit_keys=(f"g#{row}|out",), entry_ids=(), **more)


class TestColumns(Case):
    def test_stated_stop_and_targets_are_found(self):
        p = row_trade(1, 4, exits=((25640.0, ""),))
        g = self.run_match([p], [cell(STOP, 25580, 4, "SL"), cell(LIMIT, 25660, 4, "TP2"),
                                 cell(LIMIT, 25640, 4, "TP")], COLUMNS)[0]
        self.assertFound(g, 25580.0, risk=40.0)                         # a column has no quantity to fall short
        self.assertEqual(g.stop_note, "from the “SL” column, row 4")
        self.assertEqual(g.targets, (25640.0, 25660.0))
        self.assertEqual(g.target_note, "from the “TP” column, row 4, the “TP2” column, row 4")
        self.assertEqual((g.target_check, g.rr), ("", 3.0))                # the furthest, TP2 25660: 60 over 20

    def test_rows_keep_their_own_cells(self):
        p1, p2 = row_trade(1, 4), row_trade(2, 5, opened="11:00:00", closed="11:05:00")
        g1, g2 = self.run_match([p1, p2], [cell(STOP, 25580, 4, "SL"), cell(LIMIT, 25650, 5, "TP")], COLUMNS)
        self.assertFound(g1, 25580.0)
        self.assertEqual(g1.target_note, "no take profit for this trade in the file’s Stop loss / Take profit columns")
        self.assertBlank(g2, NONE)
        self.assertEqual(g2.targets, (25650.0,))

    def test_no_stop_cell_anywhere(self):
        p1, p2 = row_trade(1, 4), row_trade(2, 5, opened="11:00:00", closed="11:05:00")
        _g1, g2 = self.run_match([p1, p2], [cell(STOP, 25580, 4, "SL")], COLUMNS)
        self.assertBlank(g2, NONE)                      # (which column is empty on which row is said by trade_import)
        for g in self.run_match([p1, p2], [cell(LIMIT, 25650, 4, "TP")], COLUMNS):
            self.assertBlank(g, NONE)

    def test_stop_on_the_wrong_side_long_and_short(self):
        g = self.run_match([row_trade(1, 4)], [cell(STOP, 25610, 4, "SL")], COLUMNS)[0]
        self.assertBlank(g, MOVED)
        self.assertEqual(g.stop_note, "the stop loss 25610 (row 4) is above the entry 25600 of a long, so it can’t "
                                      "be the planned stop")
        g = self.run_match([row_trade(1, 4, long=False)], [cell(STOP, 25590, 4, "SL", side="buy")], COLUMNS)[0]
        self.assertBlank(g, MOVED)
        self.assertEqual(g.stop_note, "the stop loss 25590 (row 4) is below the entry 25600 of a short, so it "
                                      "can’t be the planned stop")
        g = self.run_match([row_trade(1, 4)], [cell(STOP, 25600, 4, "SL")], COLUMNS)[0]
        self.assertBlank(g, MOVED)
        self.assertEqual(g.stop_note, "the stop loss 25600 (the “SL” column, row 4) is at the entry 25600, so it "
                                      "can’t be the planned stop")

    def test_target_on_the_wrong_side_dropped_others_kept(self):
        g = self.run_match([row_trade(1, 4)], [cell(LIMIT, 25590, 4, "TP"), cell(LIMIT, 25650, 4, "TP2")],
                           COLUMNS)[0]
        self.assertEqual(g.targets, (25650.0,))
        self.assertIn("the take profit 25590 (the “TP” column, row 4) is below the entry 25600 of a long: not used",
                      g.target_note)
        g = self.run_match([row_trade(1, 4, long=False)], [cell(LIMIT, 25610, 4, "TP", side="buy")], COLUMNS)[0]
        self.assertEqual(g.targets, ())
        self.assertIn("the take profit 25610 (the “TP” column, row 4) is above the entry 25600 of a short: not used",
                      g.target_note)

    def test_target_between_the_entries(self):
        p = P(1, entries=(25600.0, 25590.0), qty=2, entry_ids=(), entry_keys=("g#4|in", "g#5|in"),
              exit_keys=("g#4|out", "g#5|out"))
        g = self.run_match([p], [cell(LIMIT, 25596, 5, "TP")], COLUMNS)[0]
        self.assertEqual(g.targets, ())
        self.assertIn("the take profit 25596 (the “TP” column, row 5) sits between your entry prices (25590 to "
                      "25600): not used", g.target_note)

    def test_stopped_out_row_with_slippage_keeps_its_stated_stop(self):
        p = row_trade(1, 4, exits=((25570.0, ""),))                     # a row can't say its exit was the stop
        g = self.run_match([p], [cell(STOP, 25580, 4, "SL")], COLUMNS)[0]
        self.assertFound(g, 25580.0, risk=40.0)

    def test_merged_rows_with_different_stops_are_several(self):
        p = P(1, entries=(25600.0, 25598.0), qty=2, entry_ids=(), entry_keys=("g#4|in", "g#5|in"),
              exit_keys=("g#4|out", "g#5|out"))
        g = self.run_match([p], [cell(STOP, 25580, 4, "SL"), cell(STOP, 25575, 5, "SL")], COLUMNS)[0]
        self.assertBlank(g, SEVERAL)
        g = self.run_match([p], [cell(STOP, 25580, 4, "SL"), cell(STOP, 25580, 5, "SL")], COLUMNS)[0]
        self.assertFound(g, 25580.0, risk=76.0)                         # average entry 25599: 19 points x $2 x 2

    def test_unreadable_cells(self):
        bad = cell(STOP, (), 4, "SL", error="can’t read the stop loss “abc” on row 4")
        p1, p2 = row_trade(1, 4), row_trade(2, 5, opened="11:00:00", closed="11:05:00")
        g1, g2 = self.run_match([p1, p2], [bad, cell(STOP, 25580, 5, "SL")], COLUMNS)
        self.assertBlank(g1, UNCLEAR)
        self.assertEqual(g1.stop_note, "row 4 of the file’s Stop loss / Take profit columns may be this trade’s "
                                       "stop but couldn’t be read (can’t read the stop loss “abc” on row 4)")
        self.assertFound(g2, 25580.0)                                   # only its own row is flagged
        bad_tp = cell(LIMIT, (), 4, "TP2", error="can’t read the take profit “x” on row 4")
        g = self.run_match([p1], [cell(STOP, 25580, 4, "SL"), cell(LIMIT, 25640, 4, "TP"), bad_tp], COLUMNS)[0]
        self.assertFound(g, 25580.0)
        self.assertEqual(g.targets, (25640.0,))
        self.assertIn("row 4 couldn’t be read", g.target_check)

    def test_rows_rebuilt_as_different_trades_are_unclear_for_both(self):
        """Rows 4 and 5 overlap in time, so their fills were rebuilt into trades that are not the rows."""
        first = P(1, entry_ids=(), entry_keys=("g#4|in",), exit_keys=("g#5|in",))
        second = P(2, "10:02:00", "10:06:00", long=False, entry_ids=(), entry_keys=("g#4|out",),
                   exit_keys=("g#5|out",))
        clean = row_trade(3, 6, opened="12:00:00", closed="12:05:00")
        cells = [cell(STOP, 25580, 4, "SL"), cell(LIMIT, 25640, 4, "TP"), cell(STOP, 25620, 5, "SL", side="buy"),
                 cell(STOP, 25585, 6, "SL")]
        g1, g2, g3 = self.run_match([first, second, clean], cells, COLUMNS)
        why = ("rows 4 and 5 overlap in time and were rebuilt as different trades, so their stop loss / take "
               "profit columns can’t be assigned")
        for g in (g1, g2):
            self.assertBlank(g, UNCLEAR)
            self.assertEqual((g.stop_note, g.target_note, g.targets), (why, why, ()))
        self.assertFound(g3, 25585.0)


# ---- through the importer: what only a report shows --------------------------------------------------------------

class TestOrdersReport(Case):
    HEAD = ("Order ID,Account,B/S,Contract,avgPrice,filledQty,Fill Time,Status,Timestamp,Quantity,Type,decimalLimit,"
            "decimalStop")

    def report(self, *orders) -> list[om.Protection]:
        """A made-up Tradovate Orders report, one order per (side, type, Timestamp, Fill Time, price): a filled order
        has a Fill Time, any other was cancelled. -> the protection of its trades, the earliest first."""
        rows = [self.HEAD]
        for n, (side, kind, stamp, done, price) in enumerate(orders, 101):
            fill = f"{price},1,12/04/2026 {done},Filled" if done else ",,,Canceled"
            levels = f"{price if kind == 'Limit' else ''},{price if kind == 'Stop' else ''}"
            rows.append(f"{n},A1,{side},MNQZ6,{fill},12/04/2026 {stamp},1,{kind},{levels}")
        table = ti.read_table("\n".join(rows) + "\n", name="orders.csv")
        pv = ti.preview(table, "tradovate_orders", pc_offset=660)
        return [c.protection for c in sorted(pv.candidates, key=lambda c: c.entry_at)]

    def test_trade_still_open_leaves_earlier_trades_alone(self):
        done = [("Buy", "Market", "01:30:00", "01:30:00", 25900), ("Sell", "Stop", "01:30:01", "", 25880),
                ("Sell", "Market", "01:40:00", "01:40:00", 25910)]
        g, running = self.report(*done, ("Buy", "Market", "15:00:10", "15:00:10", 25950))
        self.assertFound(g, 25880.0, risk=40.0)
        self.assertBlank(running, NONE, "still open")

    def test_quick_limit_entries_do_not_prove_last_change(self):
        """Timestamp = placement here; three limit entries at the market each filled 2 s after it."""
        orders = []
        for hour in ("01", "02", "03"):
            orders += [("Buy", "Limit", f"{hour}:10:00", f"{hour}:10:02", 25600),
                       ("Sell", "Stop", f"{hour}:10:00", "", 25580), ("Sell", "Limit", f"{hour}:10:00", "", 25640),
                       ("Sell", "Market", f"{hour}:15:00", f"{hour}:15:00", 25610)]
        for g in self.report(*orders):
            self.assertFound(g, 25580.0, risk=40.0)
            self.assertEqual((g.targets, g.rr), ((25640.0,), 2.0))

    def test_quick_limit_entries_never_hand_a_stop_to_the_trade_before(self):
        before, owner, _ = self.report(
            ("Buy", "Limit", "01:10:00", "01:10:01", 25600), ("Sell", "Market", "01:15:00", "01:15:00", 25605),
            ("Buy", "Limit", "01:15:10", "01:15:12", 25610), ("Sell", "Stop", "01:15:10", "", 25595),
            ("Sell", "Market", "01:20:00", "01:20:00", 25615),
            ("Buy", "Limit", "02:15:00", "02:15:01", 25600), ("Sell", "Market", "02:20:00", "02:20:00", 25605))
        for g in (before, owner):
            self.assertBlank(g, UNCLEAR, "a Sell Stop at 25595", "could belong to either")


if __name__ == "__main__":
    unittest.main()
