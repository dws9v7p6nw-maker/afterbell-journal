"""Stop loss and take profit from a Tradovate Orders report: the importers and what reaches the database.

Run (from anywhere):
    python -I -B -X utf8 -m unittest discover -s tests -p "test_import_sltp.py" -v

Every Orders file used here is SYNTHETIC (tests/make_samples.py, tests/samples_sltp): made up from Tradovate's
documented Orders columns; no real Orders export has been seen. The expected values are make_samples'
EXPECTED_PROTECTION / EXPECTED_LAST_CHANGE / EXPECTED_VERSIONS and hand arithmetic, never what trade_import.py
returns today. The journal is a temporary one (the harness of test_import_db.py); the live folder is never opened.
"""
from __future__ import annotations

import csv
import io
import sqlite3
import unittest
from datetime import datetime, timedelta
from unittest import mock

from test_import_db import (  # noqa: E402  (it points config at a temporary folder before anything is imported)
    DbCase, PC_OFFSET, SAMPLE_DIR, SAMPLES, candidate_key, make_preview)

import config  # noqa: E402
import trader  # noqa: E402, F401
import make_samples as ms  # noqa: E402
import order_match as om  # noqa: E402
import trade_import as ti  # noqa: E402
from db import TradeExit, TradeImage  # noqa: E402
from make_samples import A1, A2, EXPECTED  # noqa: E402

SLTP = ms.OUT_SLTP
BRACKETS = "tradovate_orders_brackets.csv"
LAST_CHANGE = "tradovate_orders_brackets_cancel_time.csv"
HEADERS = ms.ORDERS_HEAD.split(",")
CAVEAT = "if you tightened it while the trade was open, the file doesn’t show the first price"


def sltp(name: str, **kw):
    return ti.preview(ti.read_table(SLTP / name), "tradovate_orders", pc_offset=PC_OFFSET, **kw)


def by_trade(pv, expected: dict) -> dict:
    """EXPECTED key -> the candidate, found by account, contract and the second it was entered."""
    keys = {(e["account"], e["symbol"], e["entry"]): k for k, e in expected.items()}
    out = {}
    for c in pv.candidates:
        key = keys.get((c.account, c.symbol, c.entry_at.strftime("%Y-%m-%d %H:%M:%S")))
        assert key is not None and key not in out, (c.account, c.symbol, c.entry_at)
        out[key] = c
    return out


def read(c) -> tuple:
    p = c.protection
    return (c.direction, p.stop_state, p.stop, p.targets, tuple(sorted(p.targets_hit)), p.risk, bool(p.target_check))


def want(e: dict) -> tuple:
    return (e["direction"], e["state"], e["stop"], e["targets"], tuple(sorted(e["hit"])), e["risk"], e["check"])


def orders_table(*rows: dict, drop: tuple = ()):
    """A made-up Orders report: one dict of cells per row, written under the sample's header row."""
    headers = [h for h in HEADERS if h not in drop]
    text = io.StringIO()
    out = csv.writer(text, lineterminator="\r\n")
    out.writerow(headers)
    for cells in rows:
        unknown = set(cells) - set(HEADERS)
        assert not unknown, unknown
        out.writerow([cells.get(h, "") for h in headers])
    return ti.read_table(text.getvalue(), name="orders.csv")


def filled(number: int, side: str, when: str, price: float, stamp: str | None = None, kind: str = " Market",
           qty: int = 1, **cells) -> dict:
    """A filled order of MNQZ6 on the first account. `when` and `stamp` are clock times on 8 Dec 2026."""
    at = datetime.fromisoformat(f"2026-12-08 {when}")
    placed = datetime.fromisoformat(f"2026-12-08 {stamp}") if stamp else at - timedelta(seconds=1)
    return {"orderId": str(number), "Order ID": str(number), "Account": A1, "B/S": side, "Contract": "MNQZ6",
            "avgPrice": repr(price), "filledQty": str(qty), "Fill Time": at.strftime("%m/%d/%Y %H:%M:%S"),
            "Status": " Filled", "_tickSize": "0.25", "Timestamp": placed.strftime("%m/%d/%Y %H:%M:%S"),
            "Date": "12/8/26", "Quantity": str(qty), "Type": kind, **cells}


def resting(number: int, side: str, kind: str, status: str, stamp: str, qty: int = 1, **cells) -> dict:
    """An order of MNQZ6 that didn't fill, timed `stamp` on 8 Dec 2026; its prices go in `cells`."""
    return {"orderId": str(number), "Order ID": str(number), "Account": A1, "B/S": side, "Contract": "MNQZ6",
            "Status": status, "_tickSize": "0.25", "Timestamp": f"12/08/2026 {stamp}", "Date": "12/8/26",
            "Quantity": str(qty), "Type": kind, **cells}


def long_with(*extra: dict, drop: tuple = ()):
    """A long of 1 MNQZ6 at 25600 from 10:00:00 to 10:10:00 (out at 25610, at the market), plus `extra` rows."""
    return ti.preview(orders_table(filled(801, " Buy", "10:00:00", 25600.0), *extra,
                                   filled(899, " Sell", "10:10:00", 25610.0), drop=drop),
                      "tradovate_orders", pc_offset=PC_OFFSET)


def stop_row(**cells) -> dict:
    return resting(850, " Sell", " Stop", " Canceled", "10:00:00", **cells)


# ---- the made-up reports against what was worked out by hand ---------------------------------------------------

class Brackets(unittest.TestCase):
    maxDiff = None

    def test_the_samples_are_labelled_as_made_up(self):
        self.assertIs(ms.SYNTHETIC, True)
        self.assertIn("made up from Tradovate's documented Orders columns; no real Orders export has been seen",
                      " ".join(ms.__doc__.split()))
        for name in (BRACKETS, LAST_CHANGE, "tradovate_fills_brackets.csv", "tradovate_orders_versions.csv",
                     "tradovate_orders_utc_timestamp.csv"):
            self.assertTrue((SLTP / name).is_file(), f"{name} is missing: run tests/make_samples.py")

    def test_brackets_orders_alone_gives_every_trade_what_was_worked_out_by_hand(self):
        pv = sltp(BRACKETS)
        trades = by_trade(pv, ms.EXPECTED_PROTECTION)
        self.assertEqual(set(trades), set(ms.EXPECTED_PROTECTION))
        self.assertEqual(len(pv.candidates), 28)
        self.assertEqual({c.status for c in pv.candidates}, {ti.NEW})
        for key, e in ms.EXPECTED_PROTECTION.items():
            with self.subTest(trade=key):
                self.assertEqual(read(trades[key]), want(e))
                p = trades[key].protection
                self.assertTrue(p.stop_note and p.target_note and p.risk_note, "a trade without its reasons")
        source = pv.parsed.order_source
        self.assertEqual((source.kind, source.label, source.timing, source.own_rows),
                         ("orders", "the Orders file", om.T_UNKNOWN, True))

    def test_brackets_reasons_say_what_happened(self):
        t = by_trade(sltp(BRACKETS), ms.EXPECTED_PROTECTION)
        note = {k: c.protection.stop_note for k, c in t.items()}
        number = ms.FIRST_BRACKET_ORDER + 7   # B1's stop is the second order of the file
        self.assertEqual(note["B1"], f"from your Sell Stop order at 25580 (order {number}, timed 12:00:00 am). This is "
                                     "the price the order ended at: " + CAVEAT + ".")
        self.assertIn("filled: stopped out", note["B2"])
        self.assertIn("at 3655 ", note["B2"], "the stop price, not the price it filled at (3655.3)")
        self.assertEqual(note["B4"], "the stop order ended at 25800, at your entry: moved to break-even, so it isn’t "
                                     "the planned stop")
        self.assertIn("2 different stop prices for this trade (3655 / 3658)", note["B5"])
        self.assertIn("a trailing stop protected this trade", note["B6"])
        self.assertIn("(25890)", note["B6"])
        self.assertIn("status/type the journal doesn’t know (“Completed”)", note["B16"])
        for key, other in (("B18", "next one (20 s apart)"), ("B19", "previous one (20 s apart)")):
            self.assertIn("a Sell Stop at 26485 timed 12:05:20 am sits between this trade and the " + other, note[key])
            self.assertIn("could belong to either, so it wasn’t used", note[key])
        self.assertEqual(note["B23"], "no stop order for this trade in the Orders file")
        self.assertIn("an entry order that never filled sits beside this Sell Stop (4:06:10 am)", note["B25"])
        self.assertIn("no stop order for this trade in the Orders file. A Sell Stop at 3756 timed 5:06:00 am is near "
                      "this trade but outside it", note["B26"])
        self.assertIn("a Sell Stop at 3756 timed 5:06:00 am may be left over from the trade that ended 1 min earlier "
                      "(5:00:00 am), which has no stop of its own in the file, so it wasn’t used", note["B27"])
        # risk: blank with its reason, the stop itself kept
        self.assertIn("scaled in and out", t["B8"].protection.risk_note)
        self.assertEqual(t["B9"].protection.risk_note, "the stop order covered 1 of 3 contracts, so type the risk in")
        self.assertEqual(t["B7"].protection.risk_note, "7 ÷ 0.1 = 70 ticks × $1.00 × 2 contracts")
        self.assertEqual(t["B22"].protection.risk_note, "20 ÷ 0.25 = 80 ticks × $0.50 × 1 contract")
        # targets
        self.assertIn("filled: target hit", t["B1"].protection.target_note)
        self.assertIn("25720 (filled) · 25740 (filled) · 25760", t["B3"].protection.target_note)
        self.assertTrue(t["B3"].protection.target_note.endswith(
            "Each price is where that limit order ended; a target you moved shows only its last price."))
        self.assertEqual(t["B15"].protection.target_note, "a Sell Limit at 3720 timed 4:00:00 am was still working when "
                                                          "the file was downloaded, so it wasn’t counted")
        self.assertIn("an order of a type the journal doesn’t know (“MIT”) is near this trade and wasn’t counted",
                      t["B17"].protection.target_note)
        self.assertIn("an entry order that never filled sits beside this Sell Limit", t["B25"].protection.target_check)
        self.assertEqual(t["B28"].protection.target_check,
                         "the nearest (26810) was a limit order that was cancelled (timed 6:12:00 am); if it was only "
                         "an attempt to get out, it wasn’t a take profit (the Take profit is the furthest, 26840)")
        # planned R:R = the editor's own automatic value
        self.assertEqual(t["B1"].protection.rr, 2.0)                      # 40 points to the target, 20 to the stop
        self.assertAlmostEqual(t["B7"].protection.rr, 11 / 7, places=12)  # 3680 − 3669 over 3669 − 3662
        self.assertEqual(t["B7"].protection.rr, config.risk_reward(3669.0, 3662.0, 3680.0)[0])
        self.assertIsNone(t["B13"].protection.rr)                         # a stop but no target
        self.assertIsNone(t["B4"].protection.rr)

    def test_brackets_file_level_notes(self):
        parsed = sltp(BRACKETS).parsed
        n = ms.BRACKET_COUNTS
        self.assertEqual(parsed.order_notes, [
            f"Orders file: {n['orders']} orders ({n['orders']} rows) · {n['stops']} stop orders, {n['limits']} limit "
            f"orders, {n['not_understood']} not understood (“Completed”, “MIT”)",
            "When two trades are very close together, a stop or target that could belong to either is left blank.",
            "1 order still working when the file was downloaded wasn’t counted.",
        ])
        self.assertEqual(parsed.order_details, (
            "Order times: the file doesn’t settle whether Timestamp is when an order was placed or when it last "
            "changed, so an order timed where two trades meet is left unassigned. "
            f"({n['resting_filled']} resting orders show a Timestamp well before their fill)"))
        self.assertEqual(parsed.order_warnings, [])
        self.assertEqual(len(parsed.orders), n["orders"])
        self.assertEqual(parsed.problems, [])

    def test_timestamp_as_last_change_settles_five_more_trades(self):
        pv = sltp(LAST_CHANGE)
        self.assertEqual(pv.parsed.order_source.timing, om.T_LAST_CHANGE)
        self.assertEqual(pv.parsed.order_details, "Order times: Timestamp is each order’s last change (it equals "
                                                  "the fill time on 15 resting orders).")
        self.assertFalse([n for n in pv.parsed.order_notes if "Timestamp" in n], "about columns: only on hover")
        trades = by_trade(pv, ms.EXPECTED_LAST_CHANGE)
        for key, e in ms.EXPECTED_LAST_CHANGE.items():
            with self.subTest(trade=key):
                self.assertEqual(read(trades[key]), want(e))
        differ = {k for k in ms.EXPECTED_PROTECTION if ms.EXPECTED_PROTECTION[k] != ms.EXPECTED_LAST_CHANGE[k]}
        self.assertEqual(differ, {"B18", "B19", "B25", "B27", "B28"})
        self.assertIn("A Sell Stop at 26670 timed 4:07:10 am is near this trade but outside it",
                      trades["B25"].protection.stop_note)
        self.assertEqual(trades["B26"].protection.stop_note, "no stop order for this trade in the Orders file")

    def test_timestamp_on_another_clock_refuses_the_orders_but_imports_the_trades(self):
        pv = sltp("tradovate_orders_utc_timestamp.csv")
        why = ("The Orders report’s Timestamp and Fill Time columns are on different clocks (about 11 hours apart), so "
               "order times can’t be trusted. No stop loss or take profit was read.")
        self.assertEqual(pv.parsed.order_warnings, [why])
        self.assertEqual((pv.parsed.order_source.kind, pv.parsed.order_source.none_reason), ("none", why))
        self.assertEqual(pv.parsed.orders, [])
        self.assertFalse(any(note.startswith("Order times") for note in pv.parsed.order_notes))
        good = by_trade(sltp(BRACKETS), ms.EXPECTED_PROTECTION)
        trades = by_trade(pv, ms.EXPECTED_PROTECTION)
        self.assertEqual(len(trades), 28)
        for key, c in trades.items():
            p = c.protection
            self.assertEqual((p.stop_state, p.stop, p.targets, p.risk, p.rr), (om.NO_SOURCE, None, (), None, None), key)
            self.assertEqual((p.stop_note, p.target_note), (why, why), key)
            self.assertEqual((c.status, c.include, c.pnl, c.entry_at), (ti.NEW, True, good[key].pnl, good[key].entry_at))

    def test_clock_that_cannot_be_checked_is_refused(self):
        # no market order, and the only filled orders rested for 20 minutes or more: nothing ties the two columns
        table = orders_table(
            filled(801, " Buy", "10:20:00", 25600.0, stamp="10:00:00", kind=" Limit", **{"decimalLimit": "25600.0"}),
            resting(850, " Sell", " Stop", " Canceled", "10:00:00", **{"decimalStop": "25580.0"}),
            filled(899, " Sell", "10:45:00", 25640.0, stamp="10:00:00", kind=" Limit", **{"decimalLimit": "25640.0"}))
        pv = ti.preview(table, "tradovate_orders", pc_offset=PC_OFFSET)
        why = ("The Orders report’s Timestamp column couldn’t be checked against its Fill Time column (no order "
               "filled within 15 minutes of its Timestamp), so order times can’t be trusted. No stop loss or take "
               "profit was read.")
        self.assertEqual(pv.parsed.order_warnings, [why])
        (c,) = pv.candidates
        self.assertEqual((c.protection.stop_state, c.protection.stop_note, c.pnl), (om.NO_SOURCE, why, 80.0))


# ---- the importers -------------------------------------------------------------------------------------------

class Importers(unittest.TestCase):
    maxDiff = None

    def test_orders_alone_gives_t1_its_stop(self):
        pv = make_preview(None, "tradovate_orders.csv")
        trades = {candidate_key(c): c for c in pv.candidates if c.status != ti.OPEN}
        self.assertEqual(set(trades), set(EXPECTED))
        p = trades["T1"].protection
        self.assertEqual((p.stop_state, p.stop, p.targets, p.risk, p.rr), (om.FOUND, 25580.0, (), 80.0, None))
        self.assertEqual(p.stop_note, "from your Sell Stop order at 25580 (order 700000000050, timed 1:35:10 am). This "
                                      "is the price the order ended at: " + CAVEAT + ".")
        self.assertEqual(p.risk_note, "20 ÷ 0.25 = 80 ticks × $0.50 × 2 contracts")
        self.assertEqual(p.target_note, "no take-profit order for this trade in the Orders file")
        for key in set(EXPECTED) - {"T1"}:
            p = trades[key].protection
            self.assertEqual((p.stop_state, p.stop, p.targets, p.risk, p.rr), (om.NONE, None, (), None, None), key)
            self.assertEqual(p.stop_note, "no stop order for this trade in the Orders file", key)
        (still_open,) = [c for c in pv.candidates if c.status == ti.OPEN]
        self.assertEqual((still_open.protection.stop_state, still_open.protection.stop_note), (om.NONE, "still open"))
        self.assertEqual(pv.parsed.order_notes[0],
                         "Orders file: 24 orders (24 rows) · 1 stop order, 0 limit orders")
        self.assertEqual(pv.parsed.order_warnings, [])

    def test_orders_alone_fills_unchanged(self):
        # the existing sample: the trades make_samples.EXPECTED lists, under the order-number keys, as before
        pv = make_preview(None, "tradovate_orders.csv")
        self.assertEqual((pv.parsed.rows, pv.parsed.skipped, len(pv.parsed.problems), len(pv.parsed.fills)),
                         (24, 1, 1, 22))
        self.assertEqual(pv.summary(), "24 rows → 9 trades  ·  9 new  ·  1 still open  ·  1 row couldn’t be read")
        self.assertEqual(sorted(f.key for f in pv.parsed.fills),
                         sorted(f"csv:tradovate:order:{700000000100 + i * 7}" for i in range(len(ms.FILLS))))
        for c in pv.candidates:
            if c.status == ti.OPEN:
                continue
            e = EXPECTED[candidate_key(c)]
            self.assertEqual((c.account, c.symbol, c.direction, c.contracts, c.pnl, c.exit_time, c.status, c.include),
                             (e["account"], e["symbol"], e["direction"], e["contracts"], e["pnl"], e["exit_time"],
                              ti.NEW, True))
            self.assertAlmostEqual(c.entry_price, e["entry"], delta=0.0001)
            self.assertAlmostEqual(c.exit_price, e["exit"], delta=0.0001)
        # the brackets report: the very trades its Fills report gives (which holds no orders at all)
        orders = by_trade(sltp(BRACKETS), ms.EXPECTED_PROTECTION)
        fills = by_trade(ti.preview(ti.read_table(SLTP / "tradovate_fills_brackets.csv"), "tradovate_fills",
                                    pc_offset=PC_OFFSET), ms.EXPECTED_PROTECTION)
        self.assertEqual(set(fills), set(orders))
        for key, c in orders.items():
            f = fills[key]
            self.assertEqual((c.direction, c.contracts, c.traded, c.entry_price, c.exit_price, c.pnl, c.entry_at,
                              c.exit_at, [(x.side, x.qty, x.price, x.at, x.order_id) for x in c.fills]),
                             (f.direction, f.contracts, f.traded, f.entry_price, f.exit_price, f.pnl, f.entry_at,
                              f.exit_at, [(x.side, x.qty, x.price, x.at, x.order_id) for x in f.fills]), key)
            self.assertTrue(all(x.key.startswith("csv:tradovate:order:") for x in c.fills), key)
        self.assertEqual({k: c.pnl for k, c in orders.items() if k in ("B1", "B2", "B8", "B10", "B22")},
                         {"B1": 160.0, "B2": -53.0, "B8": 72.0, "B10": -83.0, "B22": -40.0})   # hand arithmetic

    def test_orders_alone_zone_box_moves_fills_and_orders_together(self):
        sydney = make_preview(None, "tradovate_orders.csv")
        table = ti.read_table(SAMPLE_DIR / "tradovate_orders.csv")
        chicago = ti.preview(table, "tradovate_orders", zone=ti.Zone("America/Chicago"), pc_offset=PC_OFFSET)
        moved = timedelta(hours=17)   # Chicago is UTC−6 and Sydney UTC+11 in December
        for a, b in zip(sydney.candidates, chicago.candidates):
            self.assertEqual(b.entry_at - a.entry_at, moved)
            self.assertEqual((b.protection.stop_state, b.protection.stop, b.protection.risk),
                             (a.protection.stop_state, a.protection.stop, a.protection.risk))
        stops = [next(o for o in pv.parsed.orders if o.order_id == "700000000050") for pv in (sydney, chicago)]
        self.assertEqual(stops[0].times, (datetime(2026, 12, 1, 1, 35, 10),))
        self.assertEqual(stops[1].times, (datetime(2026, 12, 1, 18, 35, 10),))
        self.assertEqual(chicago.candidates[0].entry_at, stops[1].times[0])   # as in the file: the same second
        self.assertEqual(chicago.candidates[0].protection.stop, 25580.0)
        self.assertIn("timed 6:35:10 pm", chicago.candidates[0].protection.stop_note)

    def test_fills_alone_unchanged_all_no_source(self):
        pv = make_preview(None, "tradovate_fills.csv")
        why = "the Fills report doesn’t list stop or target orders. Pick the Orders report together with it"
        self.assertEqual(ti.NO_ORDERS["tradovate_fills"], why)
        self.assertEqual((pv.parsed.order_source.kind, pv.parsed.order_source.none_reason), ("none", why))
        self.assertEqual((pv.parsed.orders, pv.parsed.order_notes, pv.parsed.order_warnings), ([], [], []))
        self.assertEqual({candidate_key(c) for c in pv.new}, set(EXPECTED))
        for c in pv.candidates:
            p = c.protection
            self.assertEqual((p.stop_state, p.stop, p.targets, p.risk, p.rr, p.stop_note, p.target_note),
                             (om.NO_SOURCE, None, (), None, None, why, why))
            if c.status == ti.OPEN:
                continue
            t = ti.to_trade(c, [], None, None)
            self.assertEqual((t.stop_price, t.target_price, t.risk_amount, t.rr, t.rr_manual), (None,) * 4 + (False,))
            self.assertAlmostEqual(t.pnl, EXPECTED[candidate_key(c)]["pnl"], places=2)

    def test_performance_alone_flagged_with_reason(self):
        why = ("this report doesn’t list stop or target orders. For stops and targets, import the Fills report "
               "together with the Orders report")
        for name in ("tradovate_performance.csv", "tradovate_position_history.csv"):
            with self.subTest(file=name):
                pv = make_preview(None, name)
                self.assertEqual(pv.parsed.order_source, om.OrderSource("none", none_reason=why))
                self.assertEqual({candidate_key(c) for c in pv.new}, SAMPLES[name][2])
                for c in pv.candidates:
                    self.assertEqual((c.protection.stop_state, c.protection.stop_note, c.protection.target_note),
                                     (om.NO_SOURCE, why, why))
                    self.assertEqual(ti.to_trade(c, [], None, None).stop_price, None)

    def test_orders_reader_spellings_and_leading_spaces(self):
        kinds = {" Stop": (om.STOP, False, False), "STOP": (om.STOP, False, False),
                 " Stop Limit": (om.STOP, False, True), "StopLimit": (om.STOP, False, True),
                 " Trailing Stop": (om.STOP, True, False), "TrailStop": (om.STOP, True, False),
                 " Trailing Stop Limit": (om.STOP, True, False), " Limit": (om.LIMIT, False, False),
                 "limit": (om.LIMIT, False, False), " Market": (om.MARKET, False, False),
                 " MIT": (om.OTHER, False, False), " Limit If Touched": (om.OTHER, False, False),
                 "": (om.OTHER, False, False)}
        statuses = {" Canceled": om.CANCELLED, "Cancelled": om.CANCELLED, " EXPIRED": om.CANCELLED,
                    " Rejected": om.REJECTED, " Working": om.WORKING, "pending": om.WORKING,
                    " Suspended": om.WORKING, " Completed": om.UNKNOWN, "": om.UNKNOWN}
        rows = [resting(900 + n, " Sell", kind, " Canceled", "10:00:00",
                        **{"decimalStop": "25580.0", "decimalLimit": "25640.0"}) for n, kind in enumerate(kinds)]
        rows += [resting(950 + n, "  SELL ", " Stop", status, "10:00:00", **{"Stop Price": "25580.00"})
                 for n, status in enumerate(statuses)]
        raw = ti._read_tradovate_orders(orders_table(*rows))
        records, counts = ti._order_records(raw, lambda stamp: (stamp.at, None))
        self.assertEqual([(r.kind, r.trailing, r.stop_limit) for r in records[:len(kinds)]], list(kinds.values()))
        self.assertEqual([r.status for r in records[len(kinds):]], list(statuses.values()))
        self.assertTrue(all(r.side == "sell" and r.symbol == "MNQZ6" and r.account == A1 and not r.error
                            for r in records), [r.error for r in records])
        by_kind = dict(zip(kinds, records))
        self.assertEqual(by_kind[" Stop Limit"].prices, (25580.0,), "a stop limit is read at its trigger price")
        self.assertEqual(by_kind[" Limit"].prices, (25640.0,))
        self.assertEqual(by_kind[" Market"].prices, ())
        self.assertEqual(by_kind[" MIT"].prices, (25580.0,), "an unknown type keeps the stop price it carries")
        self.assertEqual((by_kind[" Trailing Stop"].label, by_kind[" MIT"].type_text), ("Sell Trailing Stop order", "MIT"))
        self.assertEqual((counts.orders, counts.rows, counts.stops, counts.limits, counts.working),
                         (len(rows), len(rows), 7 + len(statuses), 2, 3))
        self.assertEqual(counts.odd, ["MIT", "Limit If Touched", "no type", "Completed", "no status"])
        # the header spelled the other way, and end to end
        pv = long_with(resting(850, " SELL", "STOP", "Cancelled", "10:00:00", **{"Stop Price": " 25580.00 "}),
                       drop=("Order ID",))
        (c,) = pv.candidates
        self.assertEqual((c.protection.stop_state, c.protection.stop, c.protection.risk), (om.FOUND, 25580.0, 40.0))   # 20 points = 80 ticks x $0.50
        self.assertIn("from your Sell STOP order at 25580 (order 850, timed 10:00:00 am)", c.protection.stop_note)

    def test_unreadable_order_rows_are_said_and_flag_the_trade(self):
        cases = (({"B/S": " Hold", "decimalStop": "25580.0"}, "the side isn’t Buy or Sell"),
                 ({"Contract": "", "decimalStop": "25580.0"}, "no contract"),
                 ({"Timestamp": "sometime", "decimalStop": "25580.0"}, "can’t read the time “sometime”"),
                 ({"Timestamp": "", "decimalStop": "25580.0"}, "no time"),
                 ({"Timestamp": "12/08/2026 10:00", "decimalStop": "25580.0"},
                  "the time “12/08/2026 10:00” has no seconds"),
                 ({}, "no stop price"),
                 ({"Stop Price": "abc"}, "can’t read the stop price “abc”"),
                 ({"decimalStop": "25,580.0"}, "can’t read the stop price “25,580.0”"),
                 ({"decimalStop": "0"}, "the stop price isn’t above zero"))
        for cells, error in cases:
            with self.subTest(error=error):
                pv = long_with(stop_row(**cells))
                (c,) = pv.candidates
                self.assertEqual((c.status, c.pnl), (ti.NEW, 20.0), "the trade itself imports as before")
                self.assertEqual(pv.parsed.problems, [], "an order row is never a preview problem row")
                self.assertEqual((c.protection.stop_state, c.protection.stop, c.protection.risk),
                                 (om.UNCLEAR, None, None))
                self.assertEqual(c.protection.stop_note, "row 3 of the Orders file may be this trade’s stop but "
                                                         f"couldn’t be read ({error})")
                self.assertEqual(pv.parsed.order_warnings,
                                 ["1 order couldn’t be read (row 3); the trades around it are flagged."])
        pv = long_with(resting(850, " Sell", " Limit", " Canceled", "10:00:00", **{"Limit Price": "n/a"}),
                       stop_row(**{"decimalStop": "25580.0"}) | {"orderId": "851", "Order ID": "851"})
        p = pv.candidates[0].protection
        self.assertEqual((p.stop_state, p.stop, p.targets), (om.FOUND, 25580.0, ()))
        self.assertEqual(p.target_check, "a limit order on row 3 couldn’t be read")

    def test_a_stop_that_never_counted_is_named_instead_of_no_stop_order(self):
        at = {"decimalStop": "25580.0"}
        for status, why in (("Working", "was still working when the file was downloaded, so it wasn’t counted"),
                            ("Rejected", "was rejected, so it was never in place")):
            (c,) = long_with(resting(850, " Sell", " Stop", f" {status}", "10:00:00", **at),
                             resting(851, " Sell", " Limit", f" {status}", "10:04:00", decimalLimit="25640.0")).candidates
            p = c.protection
            self.assertEqual((p.stop, p.stop_state, p.stop_note), (None, om.NONE, f"a Sell Stop at 25580 timed 10:00:00 am {why}"))
            self.assertEqual((p.targets, p.target_note), ((), f"a Sell Limit at 25640 timed 10:04:00 am {why}"))
        (c,) = long_with(resting(850, " Buy", " Stop", " Working", "10:00:00", **at),       # not a long's stop
                         resting(851, " Sell", " Stop", " Working", "13:00:00", **at)).candidates   # hours later
        self.assertEqual(c.protection.stop_note, "no stop order for this trade in the Orders file")

    def test_an_order_without_an_account_is_unreadable_when_others_have_one(self):
        pv = long_with(stop_row(decimalStop="25580.0", Account=""))
        self.assertEqual((pv.candidates[0].protection.stop_state, pv.candidates[0].protection.stop_note),
                         (om.UNCLEAR, "row 3 of the Orders file may be this trade’s stop but couldn’t be read (no account)"))
        self.assertEqual(pv.parsed.order_warnings, ["1 order couldn’t be read (row 3); the trades around it are flagged."])
        nameless = ti.preview(orders_table(*({**row, "Account": ""} for row in (
            filled(801, " Buy", "10:00:00", 25600.0), stop_row(decimalStop="25580.0"),
            filled(899, " Sell", "10:10:00", 25610.0)))), "tradovate_orders", pc_offset=PC_OFFSET)
        self.assertEqual(nameless.candidates[0].protection.stop, 25580.0, "a report without accounts still works")

    def test_stops_of_a_scale_in_were_not_moved_or_replaced(self):
        def scaled(size: int):
            (c,) = long_with(stop_row(decimalStop="25580.0"), filled(802, " Buy", "10:05:00", 25590.0),
                             resting(851, " Sell", " Stop", " Canceled", "10:05:00", qty=size, decimalStop="25570.0"),
                             filled(898, " Sell", "10:09:00", 25610.0)).candidates
            self.assertEqual((c.protection.stop, c.protection.stop_state, c.contracts), (None, om.SEVERAL, 2.0))
            return c.protection.stop_note

        self.assertEqual(scaled(1), "2 stop orders at different prices (25580 / 25570) protected this trade, so there is no "
                                    "single planned stop")
        self.assertIn("moved or replaced", scaled(2))   # for 3 contracts with 2 held: one took the other's place

    def test_version_rows_grouped_per_order_and_counted_per_order(self):
        pv = sltp("tradovate_orders_versions.csv")
        n = ms.VERSION_COUNTS
        self.assertEqual(len(pv.table.rows), n["rows"])
        self.assertEqual(len(pv.parsed.orders), n["orders"])
        self.assertEqual(pv.parsed.order_notes[0],
                         f"Orders file: {n['orders']} orders ({n['rows']} rows) · {n['stops']} stop orders, "
                         f"{n['limits']} limit order")
        self.assertFalse(any("still working" in note for note in pv.parsed.order_notes),
                         "a Working row of an order that was later cancelled or filled isn’t an order still working")
        self.assertEqual(pv.parsed.order_warnings, [])
        moved, kept, target = [o for o in pv.parsed.orders if o.kind != om.MARKET]
        self.assertEqual((moved.status, moved.prices, moved.line, len(moved.times), moved.qty),
                         (om.CANCELLED, (25580.0, 25595.0, 25599.0), 3, 3, 1.0))
        self.assertEqual(moved.times, (datetime(2026, 12, 11, 0, 0), datetime(2026, 12, 11, 0, 5),
                                       datetime(2026, 12, 11, 0, 12)))
        self.assertEqual((kept.status, kept.prices, len(kept.times)), (om.CANCELLED, (25700.0,), 2))
        self.assertEqual((target.status, target.prices, target.status_text), (om.FILLED, (25750.0,), "Filled"))
        trades = by_trade(pv, ms.EXPECTED_VERSIONS)
        for key, e in ms.EXPECTED_VERSIONS.items():
            self.assertEqual(read(trades[key]), want(e), key)
        self.assertIn("3 different stop prices for this trade (25580 / 25595 / 25599): the stop was moved or "
                      "replaced", trades["V1"].protection.stop_note)
        # the fills: one per filled order (4 of the 6), whatever the number of rows; 20 and 30 points x $2
        self.assertEqual((len(pv.parsed.fills), pv.parsed.skipped), (4, 6))
        self.assertEqual((trades["V1"].pnl, trades["V2"].pnl), (40.0, 60.0))
        # rows of one order that disagree, and rows that say both cancelled and rejected
        pv = long_with(stop_row(**{"decimalStop": "25580.0"}),
                       stop_row(**{"decimalStop": "25580.0", "B/S": " Buy", "Type": " Limit"}))
        self.assertEqual(pv.candidates[0].protection.stop_note, "row 3 of the Orders file may be this trade’s stop "
                                                                "but couldn’t be read (its rows disagree (side, type))")
        pv = long_with(stop_row(**{"decimalStop": "25580.0"}),
                       stop_row(**{"decimalStop": "25580.0", "Status": " Rejected"}))
        self.assertEqual(pv.candidates[0].protection.stop_state, om.UNCLEAR)
        self.assertIn("(“Canceled / Rejected”)", pv.candidates[0].protection.stop_note)
        # filled on one row: filled, whatever the other rows say and in whatever order
        pv = long_with(resting(899, " Sell", " Market", " Canceled", "10:10:05"))
        self.assertEqual([o.status for o in pv.parsed.orders], [om.FILLED, om.FILLED])
        self.assertEqual((len(pv.candidates), pv.candidates[0].pnl), (1, 20.0))

    def test_decimal_stop_wins_display_with_thousands_separator_no_error(self):
        pv = long_with(stop_row(**{"Stop Price": "25,580.00", "decimalStop": "25580.0"}))
        (c,) = pv.candidates
        (stop,) = [o for o in pv.parsed.orders if o.kind == om.STOP]
        self.assertEqual((stop.prices, stop.error), ((25580.0,), ""))
        self.assertEqual((c.protection.stop_state, c.protection.stop, c.protection.risk), (om.FOUND, 25580.0, 40.0))   # 20 points = 80 ticks x $0.50
        self.assertEqual(pv.parsed.order_warnings, [])
        # the displayed price alone, with its separator: read with parse_number
        pv = long_with(stop_row(**{"Stop Price": "25,580.00"}))
        self.assertEqual((pv.candidates[0].protection.stop, pv.parsed.order_warnings), (25580.0, []))
        # a display that isn't a plain number never overrules (or contradicts) the exact column
        pv = long_with(stop_row(**{"Stop Price": "25,575.00", "decimalStop": "25580.0"}))
        self.assertEqual((pv.candidates[0].protection.stop, pv.parsed.order_warnings), (25580.0, []))

    def test_stop_price_columns_disagree_only_beyond_half_a_tick(self):
        pv = long_with(stop_row(**{"Stop Price": "25580.00", "decimalStop": "25580.125"}))   # exactly half a tick
        self.assertEqual((pv.candidates[0].protection.stop_state, pv.candidates[0].protection.stop),
                         (om.FOUND, 25580.125))
        pv = long_with(stop_row(**{"Stop Price": "25580.00", "decimalStop": "25580.25"}))    # a whole tick
        p = pv.candidates[0].protection
        self.assertEqual((p.stop_state, p.stop), (om.UNCLEAR, None))
        self.assertEqual(p.stop_note, "row 3 of the Orders file may be this trade’s stop but couldn’t be read "
                                      "(Stop Price 25580.00 and decimalStop 25580.25 disagree)")
        # no readable tick size: any difference at all
        pv = long_with(stop_row(**{"Stop Price": "25580.00", "decimalStop": "25580.125", "_tickSize": ""}))
        self.assertIn("Stop Price 25580.00 and decimalStop 25580.125 disagree", pv.candidates[0].protection.stop_note)
        pv = long_with(stop_row(**{"Stop Price": "25580.00", "decimalStop": "25580.0", "_tickSize": "?"}))
        self.assertEqual(pv.candidates[0].protection.stop, 25580.0)
        # the same for a limit order's two columns
        pv = long_with(resting(850, " Sell", " Limit", " Canceled", "10:00:00",
                               **{"Limit Price": "25640.00", "decimalLimit": "25641.0"}))
        self.assertEqual(pv.candidates[0].protection.targets, ())
        self.assertEqual(pv.parsed.orders[1].error, "Limit Price 25640.00 and decimalLimit 25641.0 disagree")

    def test_no_type_column_refused(self):
        with_type = long_with(stop_row(**{"decimalStop": "25580.0"}))
        self.assertEqual(with_type.candidates[0].protection.stop, 25580.0)
        pv = long_with(stop_row(**{"decimalStop": "25580.0"}), drop=("Type",))
        why = "This Orders report has no Type column, so stops can’t be told from targets."
        self.assertEqual(pv.parsed.order_warnings, [why])
        self.assertEqual((pv.parsed.order_source.kind, pv.parsed.orders, pv.parsed.order_notes), ("none", [], []))
        (c,) = pv.candidates
        self.assertEqual((c.protection.stop_state, c.protection.stop, c.protection.stop_note), (om.NO_SOURCE, None, why))
        a = with_type.candidates[0]
        self.assertEqual((c.status, c.include, c.entry_price, c.exit_price, c.pnl, [f.key for f in c.fills]),
                         (ti.NEW, True, 25600.0, 25610.0, 20.0, [f.key for f in a.fills]))

    def test_damaged_order_numbers_are_not_covered(self):
        mangled = {"orderId": "8.01E+11", "Order ID": "8.01E+11"}
        pv = ti.preview(orders_table(filled(801, " Buy", "10:00:00", 25600.0) | mangled,
                                     stop_row(**{"decimalStop": "25580.0"}),
                                     filled(899, " Sell", "10:10:00", 25610.0)),
                        "tradovate_orders", pc_offset=PC_OFFSET)
        (c,) = pv.candidates
        self.assertEqual((c.protection.stop_state, c.protection.stop, c.pnl), (om.UNCOVERED, None, 20.0))
        self.assertEqual(c.protection.stop_note, "this trade’s order numbers were damaged in the file (re-saved in "
                                                 "a spreadsheet), so orders can’t be tied to it")

    def test_registries(self):
        self.assertEqual(ti.ORDER_READERS, {"tradovate_orders": ti._read_tradovate_orders})
        self.assertEqual(ti.ORDER_PARTNERS, {"tradovate_fills": "tradovate_orders"})
        self.assertEqual(set(ti.NO_ORDERS) | set(ti.ORDER_READERS), set(ti.FORMATS))
        self.assertFalse(set(ti.NO_ORDERS) & set(ti.ORDER_READERS))
        for reason in ti.NO_ORDERS.values():
            self.assertNotRegex(reason, r"['\"]", "typographic quotes only")


# ---- the Fills report together with its Orders report ----------------------------------------------------------

FILLS = "tradovate_fills_brackets.csv"
NOTHING = "No stop loss or take profit was read."
WRITTEN = "%m/%d/%Y %H:%M:%S"   # how an Orders report writes its times


def both(orders=BRACKETS, fills=FILLS, **kw):
    """The two reports together; each is a sample's name or a Table."""
    fills, orders = (t if isinstance(t, ti.Table) else ti.read_table(SLTP / t) for t in (fills, orders))
    return ti.preview(fills, "tradovate_fills", pc_offset=PC_OFFSET, orders_table=orders, **kw)


def changed(name: str, change) -> ti.Table:
    """A sample with `change(cells by header, row number)` applied to each of its rows (the header is row 1); a row it
    answers False for is left out."""
    rows = csv.DictReader(io.StringIO((SLTP / name).read_text("utf-8"), newline=""))
    text = io.StringIO()
    out = csv.DictWriter(text, rows.fieldnames, lineterminator="\r\n")
    out.writeheader()
    for n, cells in enumerate(rows, start=2):
        if change(cells, n) is not False:
            out.writerow(cells)
    return ti.read_table(text.getvalue(), name=name)


def later(cells: dict, minutes: int):
    for head in ("Fill Time", "Timestamp"):
        if cells[head]:
            at = datetime.strptime(cells[head], WRITTEN) + timedelta(minutes=minutes)
            cells[head] = at.strftime(WRITTEN)


def trade_facts(c) -> tuple:
    return (c.account, c.symbol, c.direction, c.contracts, c.traded, c.entry_price, c.exit_price, c.entry_at, c.exit_at,
            c.pnl, c.result, c.status, c.include, [(f.key, f.order_id, f.side, f.qty, f.price, f.at) for f in c.fills])


class FillsPlusOrders(unittest.TestCase):
    maxDiff = None

    def assert_refused(self, pv, why: str):
        """The Orders file isn't used, every trade says why, and the trades are those of the Fills file alone."""
        self.assertEqual(pv.parsed.order_warnings, [why])
        self.assertEqual(pv.parsed.order_source, om.OrderSource("none", none_reason=why))
        self.assertEqual(pv.parsed.orders, [])
        self.assertEqual(len(pv.candidates), 28)
        for c in pv.candidates:
            p = c.protection
            self.assertEqual((p.stop_state, p.stop, p.targets, p.risk, p.stop_note),
                             (om.NO_SOURCE, None, (), None, why))
            self.assertEqual(c.status, ti.NEW)

    def test_fills_plus_orders_same_candidates_as_fills_alone(self):
        alone = ti.preview(ti.read_table(SLTP / FILLS), "tradovate_fills", pc_offset=PC_OFFSET)
        self.assertEqual(len(alone.candidates), 28)
        for orders in (BRACKETS, LAST_CHANGE, "tradovate_orders_utc_minus_5.csv", "tradovate_orders_other_week.csv",
                       "tradovate_orders_utc_timestamp.csv"):
            with self.subTest(orders=orders):
                pv = both(orders)
                self.assertEqual([trade_facts(c) for c in pv.candidates], [trade_facts(c) for c in alone.candidates])
                self.assertEqual((pv.parsed.rows, pv.parsed.skipped, pv.parsed.problems, pv.parsed.notes, pv.summary()),
                                 (alone.parsed.rows, alone.parsed.skipped, [], [], alone.summary()))
                self.assertTrue(all(f.key.startswith("csv:tradovate:fill:") for f in pv.parsed.fills))
        # the first samples too: 9 trades, one still open, and fills that can't be read
        table = ti.read_table(SAMPLE_DIR / "tradovate_fills.csv")
        one = ti.preview(table, "tradovate_fills", pc_offset=PC_OFFSET)
        two = ti.preview(table, "tradovate_fills", pc_offset=PC_OFFSET,
                         orders_table=ti.read_table(SAMPLE_DIR / "tradovate_orders.csv"))
        self.assertEqual([trade_facts(c) for c in two.candidates], [trade_facts(c) for c in one.candidates])
        self.assertEqual(two.summary(), one.summary())
        stops = {candidate_key(c): c.protection.stop for c in two.candidates if c.status != ti.OPEN}
        self.assertEqual(stops, {k: 25580.0 if k == "T1" else None for k in EXPECTED})

    def test_brackets_come_out_as_worked_out_by_hand(self):
        for orders, expected in ((BRACKETS, ms.EXPECTED_PROTECTION), (LAST_CHANGE, ms.EXPECTED_LAST_CHANGE)):
            pv = both(orders)
            trades = by_trade(pv, expected)
            self.assertEqual(set(trades), set(expected))
            for key, e in expected.items():
                with self.subTest(orders=orders, trade=key):
                    self.assertEqual(read(trades[key]), want(e))
            self.assertEqual((pv.parsed.order_source.kind, pv.parsed.order_source.own_rows), ("orders", False))
            self.assertEqual((pv.parsed.order_warnings, pv.parsed.order_gaps), ([], {}))
            self.assertTrue(pv.parsed.order_details.startswith(
                "Orders report clock: UTC+11:00, worked out from 60 orders that are in both files. Order times: "))
            # a file that only shows each order's last change says so in the details, not in a note
            self.assertEqual(len(pv.parsed.order_notes), 2 if orders == LAST_CHANGE else 3)

    def test_offset_is_worked_out_from_the_shared_orders(self):
        # the report of a PC in UTC-5: 16 hours behind Sydney, and the very same answers
        pv = both("tradovate_orders_utc_minus_5.csv")
        for key, c in by_trade(pv, ms.EXPECTED_PROTECTION).items():
            self.assertEqual(read(c), want(ms.EXPECTED_PROTECTION[key]), key)
        self.assertIn("Orders report clock: UTC−5:00, worked out from 60 orders that are in both files.",
                      pv.parsed.order_details)
        stop = next(o for o in pv.parsed.orders if o.order_id == str(ms.FIRST_BRACKET_ORDER + 7))
        self.assertEqual((stop.times, stop.alt_times), ((datetime(2026, 12, 8, 0, 0),), ()))

    def test_pick_order_does_not_matter(self):
        fills, orders = ti.read_table(SLTP / FILLS), ti.read_table(SLTP / BRACKETS)
        self.assertEqual([t.name for t in ti.sort_files([fills, orders])], [FILLS, BRACKETS])
        self.assertEqual([t.name for t in ti.sort_files([orders, fills])], [FILLS, BRACKETS])
        fills.name, orders.name = orders.name, fills.name   # what is in them decides, not their names
        self.assertIs(ti.sort_files([orders, fills])[0], fills)
        for table in (fills, orders):
            self.assertEqual(ti.sort_files([table]), (table, None))

    def test_sort_files_every_refusal(self):
        def alone(report):
            return (f"The Orders report can only be combined with the Fills report. A {report} has no order numbers, so a "
                    "stop or target that filled can’t be tied to its trade and stopped-out trades would be misread. "
                    "Pick the Fills report with the Orders report.")

        def foreign(name):
            return (f"The Orders report is from Tradovate and {name} isn’t a Tradovate Fills report, so they can’t be "
                    "combined.")

        def separate(a, b):   # not known to be the same trades: two weeks of fills, or two brokers
            return f"These are two files of trades ({a} and {b}). Import them one at a time."

        for names, why in (
                ((FILLS, BRACKETS, "deepcharts.csv"),
                 "Pick one file, or the Tradovate Fills report together with its Orders report. You picked 3 files."),
                ((BRACKETS, "tradovate_orders.csv"),
                 "These are two Orders reports. Pick one, or one Orders report with its Fills report."),
                ((FILLS, "tradovate_performance.csv"),
                 "These are two reports of the same trades (Tradovate Fills report and Tradovate Performance report). "
                 "Pick just one (the Fills report is the most exact), plus the Orders report for stops and targets."),
                ((BRACKETS, "tradovate_performance.csv"), alone("Performance report")),
                (("tradovate_performance.csv", BRACKETS), alone("Performance report")),
                ((BRACKETS, "tradovate_position_history.csv"), alone("Position History report")),
                ((BRACKETS, "deepcharts.csv"), foreign("deepcharts.csv")),
                (("generic_trades.csv", BRACKETS), foreign("generic_trades.csv")),
                ((FILLS, "tradovate_fills.csv"), separate(FILLS, "tradovate_fills.csv")),
                (("deepcharts.csv", FILLS), separate("deepcharts.csv", FILLS)),
                (("generic_trades.csv", "wrong_format_bank_statement.csv"),
                 separate("generic_trades.csv", "wrong_format_bank_statement.csv"))):
            with self.subTest(files=names):
                with self.assertRaises(ti.CsvError) as e:
                    ti.sort_files([ti.read_table((SLTP if (SLTP / n).exists() else SAMPLE_DIR) / n) for n in names])
                self.assertEqual(str(e.exception), why)

    def test_no_shared_ids_drops_orders_file(self):
        self.assert_refused(both("tradovate_orders_other_week.csv"),
                            "None of the order numbers in the Fills file appear in the Orders file, so it covers other "
                            "dates or another account. No stop loss or take profit was read from it.")

    def test_shared_id_other_contract_drops_orders_file(self):
        number = str(ms.FIRST_BRACKET_ORDER)   # B1's entry: a buy of MNQZ6 on the first account

        def having(**cells):
            return both(changed(BRACKETS, lambda row, _n: row.update(cells) if row["Order ID"] == number else None))

        tail = f" in the other, so these two files don’t belong together. {NOTHING}"
        self.assert_refused(having(**{"Contract": "MGCG7", "B/S": " Sell"}),
                            f"Order {number} is a Buy of MNQZ6 in one file and a Sell of MGCG7{tail}")
        self.assert_refused(having(**{"B/S": " Sell"}),
                            f"Order {number} is a Buy of MNQZ6 in one file and a Sell of MNQZ6{tail}")
        self.assert_refused(having(Account=A2),
                            f"Order {number} is on account {A1} in one file and on account {A2}{tail}")
        self.assert_refused(having(Account=""),
                            f"Order {number} is on account {A1} in one file and on no account{tail}")

    def test_orders_clock_that_does_not_line_up_drops_orders_file(self):
        half = both(changed(BRACKETS, lambda row, n: later(row, 30 * (n % 2))))
        self.assert_refused(half, "The Orders file’s and the Fills file’s clocks don’t match. Download both again on the "
                                  f"same day. {NOTHING}")
        seven = both(changed(BRACKETS, lambda row, _n: later(row, 7)))
        self.assert_refused(seven, "The Orders file’s times don’t line up with the Fills file, so its orders can’t be "
                                   f"placed in time. {NOTHING}")

    def test_what_refuses_an_orders_file_alone_refuses_it_here(self):
        self.assert_refused(both("tradovate_orders_utc_timestamp.csv"),
                            "The Orders report’s Timestamp and Fill Time columns are on different clocks (about 11 "
                            f"hours apart), so order times can’t be trusted. {NOTHING}")
        table = ti.read_table((SLTP / BRACKETS).read_text("utf-8").replace(",Type,", ",Kind,", 1), name="orders.csv")
        self.assert_refused(both(table), "This Orders report has no Type column, so stops can’t be told from targets.")

    def assert_only_b1_uncovered(self, pv, why: str):
        trades = by_trade(pv, ms.EXPECTED_PROTECTION)
        p = trades.pop("B1").protection
        self.assertEqual((p.stop_state, p.stop, p.targets, p.risk, p.stop_note), (om.UNCOVERED, None, (), None, why))
        self.assertEqual(len(trades), 27)
        for key, c in trades.items():
            self.assertEqual(read(c), want(ms.EXPECTED_PROTECTION[key]), key)

    def test_trade_with_non_anchor_order_uncovered(self):
        number = str(ms.FIRST_BRACKET_ORDER)
        pv = both(changed(BRACKETS, lambda row, _n: later(row, 7) if row["Order ID"] == number else None))
        self.assert_only_b1_uncovered(pv, "the Orders file’s times for this trade’s own orders don’t line up with the "
                                          f"Fills file (order {number})")

    def test_trade_whose_own_orders_are_missing_or_unreadable_uncovered(self):
        number = str(ms.FIRST_BRACKET_ORDER)
        self.assert_only_b1_uncovered(both(changed(BRACKETS, lambda row, _n: row["Order ID"] != number)),
                                      "the Orders file doesn’t cover this trade (its order numbers aren’t in it)")
        hold = changed(BRACKETS, lambda row, _n: row.update({"B/S": " Hold"}) if row["Order ID"] == number else None)
        self.assert_only_b1_uncovered(both(hold), "one of this trade’s own orders couldn’t be read in the Orders file "
                                                  f"(order {number})")

    def test_fills_with_damaged_order_numbers_not_covered(self):
        number = str(ms.FIRST_BRACKET_ORDER)

        def damage(row):
            row.update({h: "7.1E+11" for h in ("Order ID", "_orderId", "orderId") if h in row})

        one = changed(FILLS, lambda row, _n: damage(row) if row["Order ID"] == number else None)
        self.assert_only_b1_uncovered(both(fills=one), "this trade’s order numbers were damaged in the file (re-saved in "
                                                       "a spreadsheet), so orders can’t be tied to it")
        why = ("The order numbers in the {} file are missing or damaged (was it re-saved in a spreadsheet?), so orders "
               f"can’t be tied to trades. {NOTHING}")
        self.assert_refused(both(fills=changed(FILLS, lambda row, _n: damage(row))), why.format("Fills"))
        self.assert_refused(both(changed(BRACKETS, lambda row, _n: damage(row))), why.format("Orders"))

    def test_fills_without_accounts_are_not_matched(self):
        pv = both(fills=changed(FILLS, lambda row, _n: row.update(Account="")))
        self.assertEqual(pv.parsed.order_warnings, [])
        why = "this file doesn’t say which account the trade is on, so orders can’t be matched to it"
        self.assertEqual({(c.protection.stop_state, c.protection.stop_note) for c in pv.candidates}, {(om.UNCOVERED, why)})

    def test_filled_orders_missing_from_the_fills_are_said_not_imported(self):
        b1 = {str(ms.FIRST_BRACKET_ORDER), str(ms.FIRST_BRACKET_ORDER + 14)}   # its entry and its target
        pv = both(fills=changed(FILLS, lambda row, _n: row["Order ID"] not in b1))
        self.assertEqual((len(pv.candidates), len(pv.parsed.fills)), (27, 58))
        self.assertEqual(pv.parsed.order_notes[-1],
                         "The Orders file also has 2 filled orders that aren’t in the Fills file. They aren’t imported "
                         "from here: only the Fills file creates trades.")

    def test_a_trade_only_the_orders_file_has_still_contests_its_neighbours(self):
        # however little of the file the Fills report covers, no trade gets a stop or target it doesn't get from all of it
        whole = {c.entry_at: c.protection for c in both().candidates}
        starts = {k: datetime.fromisoformat(e["entry"]) for k, e in ms.EXPECTED_PROTECTION.items()}

        def with_fills(wanted) -> dict:
            def keep(row, _n):
                at = datetime.strptime(row["_timestamp"][:19], "%Y-%m-%d %H:%M:%S") + timedelta(hours=11)
                return wanted(at)
            pv = both(fills=changed(FILLS, keep))
            return {k: c.protection for k, at in starts.items() for c in pv.candidates if c.entry_at == at}

        until_b18 = with_fills(lambda at: at < starts["B19"])
        self.assertEqual((until_b18["B18"].stop, until_b18["B18"].stop_state), (None, om.UNCLEAR))
        self.assertIn("a Sell Stop at 26485 timed 12:05:20 am sits between this trade and the next one (20 s apart)",
                      until_b18["B18"].stop_note)
        self.assertEqual(until_b18["B1"].stop, 25580.0)
        for key in ("B19", "B27"):   # the trade before it is missing: placed for this one, or left over from that one?
            later_on = with_fills(lambda at: at >= starts[key])
            self.assertEqual((later_on[key].stop, later_on[key].stop_state), (None, om.UNCLEAR), key)
            self.assertEqual(later_on[key].stop_note, whole[starts[key]].stop_note)
        self.assertEqual(later_on["B28"].stop, 26780.0)

    def test_rows_of_the_orders_file_that_are_cut_short_are_said(self):
        text = (SLTP / BRACKETS).read_text("utf-8") + "\n710000009999,DEMO-25K-01,cut short"
        pv = both(ti.read_table(text, name="orders.csv"))
        self.assertEqual(pv.parsed.problems, [], "it is no row of the Fills file")
        (said,) = pv.parsed.order_warnings
        self.assertRegex(said, r"^Row \d+ of the Orders file couldn’t be read, so any stop or target on it is missing "
                               r"below: check the stops against what you remember\.$")

    def test_dst_weekend_only_ambiguous_records_flagged(self):
        pv = both("tradovate_orders_dst_weekend.csv", "tradovate_fills_dst_weekend.csv")
        trades = by_trade(pv, ms.EXPECTED_DST)
        self.assertEqual(set(trades), set(ms.EXPECTED_DST))
        for key, e in ms.EXPECTED_DST.items():
            with self.subTest(trade=key):
                self.assertEqual(read(trades[key]), want(e))
        self.assertEqual(trades["D3"].protection.stop_note,
                         "the PC’s clock changed (daylight saving) around a Sell Stop at 25185 on row 9, so it can’t be "
                         "told whether it belongs to this trade")
        self.assertIn("Orders report clock: UTC−4:00 and UTC−5:00 (the clock changed in between), worked out from 8 "
                      "orders that are in both files.", pv.parsed.order_details)
        self.assertEqual(pv.parsed.order_warnings, [])
        doubtful = {o.line: (o.times, o.alt_times) for o in pv.parsed.orders if o.alt_times}
        self.assertEqual(doubtful, {   # what was placed on Sunday before the first fill of that day, and nothing else
            7: ((datetime(2026, 11, 2, 10, 5),), (datetime(2026, 11, 2, 9, 5),)),
            8: ((datetime(2026, 11, 2, 10, 28),), (datetime(2026, 11, 2, 9, 28),)),
            9: ((datetime(2026, 11, 2, 10, 28),), (datetime(2026, 11, 2, 9, 28),))})

    def test_dst_record_same_answer_both_ways_is_used(self):
        pv = both("tradovate_orders_dst_weekend.csv", "tradovate_fills_dst_weekend.csv")
        p = by_trade(pv, ms.EXPECTED_DST)["D2"].protection   # placed at 10:05 or 9:05: inside the trade either way
        self.assertEqual((p.targets, p.target_check), ((3630.0,), ""))

    def test_an_order_with_one_doubtful_row_keeps_the_others_in_both_readings(self):
        stop = {"decimalStop": "25580.0"}
        raw = ti._read_tradovate_orders(orders_table(stop_row(**stop), stop_row(**stop, Timestamp="12/08/2026 10:05:00")))
        sure, unsure = datetime(2026, 12, 8, 10), datetime(2026, 12, 8, 10, 5)
        other = unsure - timedelta(hours=1)
        (o,), _counts = ti._order_records(raw, lambda s: (s.at, other if s.at == unsure else None))
        self.assertEqual((o.times, o.alt_times), ((sure, unsure), (other, sure)))


# ---- a Generic CSV with its own Stop loss / Take profit columns -------------------------------------------------

NO_COLUMNS = "no Stop loss or Take profit column was chosen for this file (Back to columns to choose them)"
ONE_TRADE = "Symbol,Side,Qty,Entry Time,Exit Time,Entry Price,Exit Price"


def generic(source, cols: dict | None = None, **kw):
    """A sample's name, or rows under ONE_TRADE's header; `cols` changes the guessed columns ("" = none)."""
    table = ti.read_table(SLTP / source if source.endswith(".csv") else source, name="" if "\n" in source else source)
    mapping = ti.guess_mapping(table)
    mapping["cols"] = {k: v for k, v in (mapping["cols"] | (cols or {})).items() if v}
    return ti.preview(table, "generic", mapping=mapping, **kw)


def one_long(head: str, cells: str, cols: dict | None = None):
    """One long of 1 MNQZ6, 25600 to 25610, with extra columns: its Protection."""
    pv = generic(f"{ONE_TRADE},{head}\nMNQZ6,Long,1,2026-12-14 09:00:00,2026-12-14 09:10:00,25600,25610,{cells}\n", cols)
    (c,) = pv.candidates
    return c.protection


class GenericColumns(unittest.TestCase):
    maxDiff = None

    def assert_as_worked_out(self, pv, expected: dict) -> dict:
        trades = by_trade(pv, expected)
        self.assertEqual(set(trades), set(expected))
        for key, e in expected.items():
            with self.subTest(trade=key):
                p = trades[key].protection
                self.assertEqual(read(trades[key]), want(e))
                self.assertTrue(p.stop_note and p.target_note and p.risk_note)
                self.assertEqual(trades[key].status, ti.NEW, "the row always imports")
        return {key: c.protection for key, c in trades.items()}

    def test_sl_tp_columns_valid(self):
        pv = generic("generic_trades_sltp.csv")
        p = self.assert_as_worked_out(pv, ms.EXPECTED_GENERIC)
        self.assertEqual(pv.parsed.order_source,
                         om.OrderSource("columns", "the file’s Stop loss / Take profit columns"))
        self.assertEqual(p["G1"].stop_note, "from the “SL” column, row 2")
        self.assertEqual((p["G1"].rr, p["G2"].rr, p["G5"].rr), (10.0, 2.0, 2.0))   # each to its furthest TP
        self.assertEqual(p["G3"].stop_note, "no stop loss in the “SL” column on row 4")
        self.assertEqual(p["G3"].target_note, "from the “TP2” column, row 4")
        self.assertEqual(p["G4"].target_note, "no take profit in the “TP”, “TP2”, “TP3”, “TP4” columns on row 5")
        self.assertEqual(pv.protection_summary(),
                         "Stop loss found for 3 of 5 trades  ·  take profit for 4  ·  2 to fill in by hand")

    def test_four_tp_columns(self):
        p = one_long("SL,TP,TP2,TP3,TP4", "25580,25700,25640,25800,25660")
        self.assertEqual((p.target, p.targets), (25800.0, (25640.0, 25660.0, 25700.0, 25800.0)),
                         "nearest first; the furthest is the Take profit")

    def test_generic_stopped_out_with_slippage_keeps_stop(self):
        c = by_trade(generic("generic_trades_sltp.csv"), ms.EXPECTED_GENERIC)["G2"]
        self.assertEqual((c.exit_price, c.protection.stop, c.protection.risk, c.pnl), (3655.3, 3655.0, 50.0, -53.0))

    def test_cells_that_cannot_be_used_say_why(self):
        p = self.assert_as_worked_out(generic("generic_trades_sltp_bad.csv"), ms.EXPECTED_GENERIC_BAD)
        far = "is too far from the entry 25600 to be a price (is it a distance or an amount?)"
        overlap = ("rows 11 and 12 overlap in time and were rebuilt as different trades, so their stop loss / take profit "
                   "columns can’t be assigned")
        self.assertEqual({k: v.stop_note for k, v in p.items()}, {
            "X1": "the stop loss 25620 (row 2) is above the entry 25600 of a long, so it can’t be the planned stop",
            "X2": "the stop loss 25580 (row 3) is below the entry 25600 of a short, so it can’t be the planned stop",
            "X3": "can’t read the stop loss “none” on row 4",
            "X4": "the stop loss on row 5 is -25580: a price must be above zero",
            "X5": f"the stop loss 20 on row 6 {far}",
            "X6": "rows 7 and 8 are one trade but state different stop losses (25580 / 25590), so the planned stop isn’t "
                  "known",
            "X7": "from the “SL” column, row 9",
            "X8": overlap,
            "X9": overlap,
            "X10": "the stop loss 25600 (the “SL” column, row 13) is at the entry 25600, so it can’t be the planned stop"})
        self.assertEqual(p["X7"].risk_note, "row 10 of this trade states no stop loss, so type the risk in")
        self.assertEqual(p["X2"].target_note, "from the “TP2” column, row 3. the take profit 25620 (the “TP” column, row 3) "
                                              "is above the entry 25600 of a short: not used")
        self.assertEqual((p["X3"].target_note, p["X3"].target_check),
                         ("from the “TP2” column, row 4. can’t read the take profit “abc” on row 4",
                          "can’t read the take profit “abc” on row 4"))
        self.assertEqual((p["X5"].target_note, p["X5"].target_check), (f"the take profit 40 on row 6 {far}",) * 2)

    def test_tp_wrong_side_alone_gives_no_target_and_says_so_once(self):
        p = one_long("SL,TP", "25580,25590")
        self.assertEqual((p.targets, p.target_note), ((), "the take profit 25590 (the “TP” column, row 2) is below the entry "
                                                          "25600 of a long: not used"))

    def test_sl_zero_is_none(self):
        for cell in ("", "0", "0.00", "$0.00"):
            p = one_long("SL,TP", f"{cell},{cell}")
            self.assertEqual((p.stop_state, p.stop, p.targets, p.target_check), (om.NONE, None, (), ""), cell)
            self.assertEqual((p.stop_note, p.target_note), ("no stop loss in the “SL” column on row 2",
                                                            "no take profit in the “TP” column on row 2"))

    def test_decimal_comma_stop(self):
        table = ti.read_table("Symbol;Side;Qty;Entry Time;Exit Time;Entry Price;Exit Price;SL;TP\n"
                              "MNQZ6;Long;1;2026-12-14 09:00:00;2026-12-14 09:10:00;25600,25;25610,50;25580,25;25.640,25\n")
        (c,) = ti.preview(table, "generic").candidates
        self.assertEqual((c.protection.stop, c.protection.targets, c.protection.risk), (25580.25, (25640.25,), 40.0))

    def test_only_one_of_the_two_chosen(self):
        why = "no {} column was chosen for this file (Back to columns to choose one)"
        none = {"tp": "", "tp2": "", "tp3": "", "tp4": ""}
        for c in generic("generic_trades_sltp.csv", none).candidates:
            self.assertEqual((c.protection.targets, c.protection.target_note), ((), why.format("Take profit")))
        for key, c in by_trade(generic("generic_trades_sltp.csv", {"stop": ""}), ms.EXPECTED_GENERIC).items():
            p = c.protection
            self.assertEqual((p.stop_state, p.stop, p.risk, p.stop_note), (om.NO_SOURCE, None, None, why.format("Stop loss")))
            self.assertEqual(p.targets, ms.EXPECTED_GENERIC[key]["targets"])
            t = ti.to_trade(c, [], None, None)
            self.assertEqual((t.stop_price, t.target_price, t.risk_amount, t.rr), (None, p.target, None, None))

    def test_unmapped_imports_and_flags(self):
        nothing = dict.fromkeys(("stop", *ti.TARGET_FIELDS), "")
        for name, expected in (("generic_trades_sltp.csv", ms.EXPECTED_GENERIC),
                               ("generic_trades_sltp_bad.csv", ms.EXPECTED_GENERIC_BAD)):
            plain, mapped = generic(name, nothing), generic(name)
            self.assertEqual([trade_facts(c) for c in plain.candidates], [trade_facts(c) for c in mapped.candidates],
                             "choosing the columns changes no trade")
            self.assertEqual(plain.parsed.order_source, om.OrderSource("none", none_reason=NO_COLUMNS))
            self.assertEqual((plain.parsed.orders, plain.summary()), ([], mapped.summary()))
            for c in plain.candidates:
                p = c.protection
                self.assertEqual((p.stop_state, p.stop_note, p.target_note), (om.NO_SOURCE, NO_COLUMNS, NO_COLUMNS))
                t = ti.to_trade(c, [], None, None)
                self.assertEqual((t.stop_price, t.target_price, t.risk_amount, t.rr, t.rr_manual), (None,) * 4 + (False,))
        pv = make_preview(None, "generic_trades.csv")   # the first sample has no such columns
        self.assertEqual({candidate_key(c) for c in pv.new}, set(EXPECTED))
        self.assertEqual({c.protection.stop_note for c in pv.candidates}, {NO_COLUMNS})

    def test_fills_kind_offers_no_fields_and_says_why(self):
        why = ("a file with one fill per row has no stop-loss or take-profit column. If your file has one finished trade per "
               "row, choose that under “Each row is”")
        self.assertFalse({"stop", *ti.TARGET_FIELDS} & {f.key for f in ti.MAP_FIELDS[ti.KIND_FILLS]})
        table = ti.read_table("Symbol,Side,Qty,Time,Price,SL\nMNQZ6,Buy,1,2026-12-14 09:00:00,25600,25580\n"
                              "MNQZ6,Sell,1,2026-12-14 09:10:00,25610,\n")
        mapping = ti.guess_mapping(table)
        self.assertEqual(mapping["kind"], ti.KIND_FILLS)
        mapping["cols"]["stop"] = "SL"   # left over from another kind: never read
        (c,) = ti.preview(table, "generic", mapping=mapping).candidates
        self.assertEqual((c.protection.stop_state, c.protection.stop, c.protection.stop_note), (om.NO_SOURCE, None, why))

    def test_a_trade_in_doubt_is_not_looked_up(self):
        rows = "\n".join((ONE_TRADE + ",SL", "MNQZ6,Long,1,2026-12-14 09:00:00,2026-12-14 09:10:00,25600,25610,25580",
                          "MNQZ6,Long,1,2026-12-14 09:05:00,2026-12-14 09:20:00,abc,25610,25580"))
        (c,) = generic(rows + "\n").candidates
        self.assertEqual((c.status, c.protection.stop, c.protection.stop_note),
                         (ti.DOUBT, None, "not looked up: the trade itself may be wrong"))

    def test_guess_finds_sl_tp_headers(self):
        for head, found in (("SL,TP2,TP3", {"stop": "SL", "tp2": "TP2", "tp3": "TP3"}),
                            ("Stop Loss,Take Profit", {"stop": "Stop Loss", "tp": "Take Profit"}),
                            ("S/L,T/P", {"stop": "S/L", "tp": "T/P"}),
                            ("Initial Stop,Target 1,Target 2", {"stop": "Initial Stop", "tp": "Target 1", "tp2": "Target 2"}),
                            ("Stop,Notes", {})):   # "Stop" alone could be anything (the time it stopped, a yes or no)
            cols = ti.guess_mapping(ti.read_table(f"{ONE_TRADE},{head}\nMNQZ6,Long,1,,,,\n"))["cols"]
            self.assertEqual({k: v for k, v in cols.items() if k in ("stop", *ti.TARGET_FIELDS)}, found, head)

    def test_guess_mapping_of_existing_samples_unchanged(self):
        self.assertEqual(ti.guess_mapping(ti.read_table(SAMPLE_DIR / "generic_trades.csv"))["cols"], {
            "symbol": "Instrument", "date": "Opened", "side": "Direction", "qty": "Size", "entry_price": "Entry Price",
            "exit_price": "Exit Price", "exit_date": "Closed", "pnl": "Net P/L", "account": "Account"})


class DeepCharts(unittest.TestCase):
    WHY = "a DeepCharts Strategy Report has no stop-loss or take-profit columns, so they are left for you to type in"

    def test_deepcharts_trades_identical_to_before(self):
        pv = make_preview(None, "deepcharts.csv")
        trades = {candidate_key(c): c for c in pv.candidates}
        self.assertEqual(set(trades), SAMPLES["deepcharts.csv"][2])
        for key, c in trades.items():
            e = EXPECTED[key]
            self.assertEqual((c.symbol, c.direction, c.contracts, c.pnl, c.exit_time, c.status, c.include, c.account),
                             (e["symbol"][:3], e["direction"], e["contracts"], e["pnl"], e["exit_time"], ti.NEW, True,
                              ""), key)
            self.assertAlmostEqual(c.entry_price, e["entry"], delta=0.0001)
            self.assertAlmostEqual(c.exit_price, e["exit"], delta=0.0001)
            self.assertTrue(all(f.key.startswith("csv:deepcharts:") and not f.order_id for f in c.fills), key)
        self.assertEqual(pv.summary(), "12 rows → 8 trades  ·  8 new  ·  1 row couldn’t be read")
        self.assertEqual((pv.parsed.orders, pv.parsed.order_notes, pv.parsed.order_warnings), ([], [], []))

    def test_deepcharts_every_trade_flagged_with_reason(self):
        pv = make_preview(None, "deepcharts.csv")
        self.assertEqual(pv.parsed.order_source, om.OrderSource("none", none_reason=self.WHY))
        self.assertEqual(len(pv.candidates), 8)
        for c in pv.candidates:
            p = c.protection
            self.assertEqual((p.stop_state, p.stop, p.targets, p.risk, p.rr, p.stop_note, p.target_note),
                             (om.NO_SOURCE, None, (), None, None, self.WHY, self.WHY))
            t = ti.to_trade(c, [], None, None)
            self.assertEqual((t.stop_price, t.target_price, t.risk_amount, t.rr), (None,) * 4)

    def test_registry_has_no_deepcharts_reader_yet(self):
        self.assertNotIn("deepcharts", ti.ORDER_READERS)
        self.assertNotIn("deepcharts", ti.ORDER_PARTNERS)
        self.assertNotIn("deepcharts", ti.ORDER_PARTNERS.values())
        self.assertEqual(ti.NO_ORDERS["deepcharts"], self.WHY)


# ---- what reaches the database -------------------------------------------------------------------------------

class Saving(DbCase):
    def import_brackets(self):
        pv = sltp(BRACKETS, db=self.db)
        saved = ti.save(self.db, pv.candidates, self.j.account_ids)
        self.assertEqual((len(saved.trade_ids), saved.failed), (28, []))
        return pv, saved, by_trade(pv, ms.EXPECTED_PROTECTION)

    def test_import_sets_stop_target_risk_rr_leaves_amount(self):
        before = self.j.count()
        _pv, saved, cands = self.import_brackets()
        self.assertEqual(self.j.count(), before + 28)
        for key, e in ms.EXPECTED_PROTECTION.items():
            with self.subTest(trade=key):
                t = self.db.trade(cands[key].saved_id)
                target = e["targets"][-1] if e["targets"] else None
                self.assertEqual((t.stop_price, t.target_price, t.risk_amount), (e["stop"], target, e["risk"]))
                self.assertEqual(t.rr, config.risk_reward(t.entry_price, e["stop"], target)[0])
                self.assertEqual(t.take_profits, list(e["targets"]))
                self.assertEqual((t.rr_manual, t.pnl_override, t.needs_review), (False, bool(t.exit_outcome), False))
                self.assertEqual((t.strategy, t.notes, t.screenshot), ("", "", ""))
                self.assertEqual(t.account_id, self.j.acc_apex if e["account"] == A2 else self.j.acc25)
        # the P/L is still the broker's, worked out from the fill prices (hand arithmetic), not from stop and risk
        t = {k: self.db.trade(c.saved_id) for k, c in cands.items()}
        self.assertEqual({k: (t[k].outcome, t[k].amount) for k in ("B1", "B2", "B3", "B10", "B22")},
                         {"B1": ("win", 160.0),      # 2 x 40 points x $2
                          "B2": ("loss", 53.0),      # 5.3 points x $10: the fill, not the 5.0 of the stop price
                          "B3": ("win", 210.0),      # (20 + 40 + 45) points x $2
                          "B10": ("loss", 83.0),     # (20.5 + 21) points x $2
                          "B22": ("loss", 40.0)})    # 20 points x $2
        self.assertEqual((t["B1"].rr, t["B1"].r_multiple), (2.0, 2.0))          # +$160 on $80 at risk
        self.assertEqual(t["B2"].r_multiple, -53.0 / 50.0)
        self.assertEqual(t["B3"].take_profits, [25720.0, 25740.0, 25760.0])
        self.assertEqual((t["B4"].stop_price, t["B4"].take_profits), (None, []))
        # opening and saving one in the editor's own way changes none of it
        again = self.db.trade(t["B7"].id)
        self.db.save_trade(again)
        after = self.db.trade(again.id)
        self.assertEqual((after.stop_price, after.target_price, after.risk_amount, after.rr, after.take_profits),
                         (3662.0, 3680.0, 140.0, 11 / 7, [3680.0]))

    def test_two_files_save_the_same_trades_with_stops_and_no_order_keys(self):
        pv = both(db=self.db)
        saved = ti.save(self.db, pv.candidates, self.j.account_ids)
        self.assertEqual((len(saved.trade_ids), saved.failed), (28, []))
        trades = by_trade(pv, ms.EXPECTED_PROTECTION)
        for key, e in ms.EXPECTED_PROTECTION.items():
            t = self.db.trade(trades[key].saved_id)
            self.assertEqual((t.stop_price, t.risk_amount, t.take_profits), (e["stop"], e["risk"], list(e["targets"])),
                             key)
        keys = [r[0] for r in self.db.conn.execute("SELECT fill_key FROM trade_fills")]
        self.assertEqual(sum(k.startswith("csv:tradovate:fill:") for k in keys), 60 + 2,
                         "60 fills, two of which close one trade and open the next")
        self.assertFalse([k for k in keys if k.startswith("csv:tradovate:order:")], "orders are never stored as fills")
        for again in (sltp(BRACKETS, db=self.db), both(db=self.db)):   # from either file alone, or both: all known
            self.assertEqual({(c.status, c.certain) for c in again.candidates}, {(ti.DUPLICATE, True)})

    def test_generic_columns_are_saved(self):
        pv = generic("generic_trades_sltp.csv", db=self.db)
        saved = ti.save(self.db, pv.candidates, self.j.account_ids)
        self.assertEqual((len(saved.trade_ids), saved.failed), (5, []))
        for key, c in by_trade(pv, ms.EXPECTED_GENERIC).items():
            e, t = ms.EXPECTED_GENERIC[key], self.db.trade(c.saved_id)
            self.assertEqual((t.stop_price, t.target_price, t.risk_amount, t.take_profits, t.exit_outcome, t.pnl),
                             (e["stop"], e["targets"][-1] if e["targets"] else None, e["risk"], list(e["targets"]), "", c.pnl),
                             key)

    def test_old_saved_mapping_still_loads(self):
        table = ti.read_table(SLTP / "generic_trades_sltp.csv")
        old = ti.guess_mapping(table)
        for key in ("stop", *ti.TARGET_FIELDS):   # as it was remembered before these fields existed
            del old["cols"][key]
        ti.remember_mapping(self.db, table, old)
        found = ti.saved_mapping(self.db, table)
        self.assertEqual(found["cols"], old["cols"], "not mapped, and never guessed afterwards")
        pv = ti.preview(table, "generic", mapping=found)
        self.assertEqual((len(pv.candidates), pv.parsed.order_source.none_reason), (5, NO_COLUMNS))

    def test_new_mapping_round_trips_tp_columns(self):
        table = ti.read_table(SLTP / "generic_trades_sltp.csv")
        ti.remember_mapping(self.db, table, ti.guess_mapping(table))
        cols = ti.saved_mapping(self.db, table)["cols"]
        self.assertEqual({k: cols[k] for k in ("stop", *ti.TARGET_FIELDS)},
                         {"stop": "SL", "tp": "TP", "tp2": "TP2", "tp3": "TP3", "tp4": "TP4"})

    def test_existing_orders_sample_saves_t1_with_its_stop(self):
        pv = make_preview(self.db, "tradovate_orders.csv")
        saved = ti.save(self.db, pv.candidates, self.j.account_ids)
        trades = self.by_key(saved.trade_ids)
        t1 = trades.pop("T1")
        self.assertEqual((t1.stop_price, t1.target_price, t1.risk_amount, t1.rr, t1.take_profits),
                         (25580.0, None, 80.0, None, []))
        self.assertEqual((t1.outcome, t1.amount, t1.exit_outcome), ("win", 122.0, "manual"))
        for key, t in trades.items():
            self.assertEqual((t.stop_price, t.target_price, t.risk_amount, t.rr, t.take_profits), (None,) * 4 + ([],), key)

    def test_imported_tag_still_set_and_locked(self):
        _pv, saved, _cands = self.import_brackets()
        tag_id = ti.import_tag_id(self.db)
        self.assertEqual(self.db.setting(ti.TAG_SETTING), str(tag_id))
        tag = self.db.tags_by_id()[tag_id]
        # the editor locks every tag of the "Source" category: the import must still use that one
        self.assertEqual((tag.category, tag.name, tag.active), ("Source", "Imported", True))
        self.assertEqual(len(self.j.imported_tags()), 1)
        for trade_id in saved.trade_ids:
            self.assertEqual(self.db.trade(trade_id).tag_ids, {tag_id})
        for trade_id in self.j.old_ids:
            self.assertNotIn(tag_id, self.db.trade(trade_id).tag_ids)

    def test_unfinished_count_drops(self):
        # hand count from EXPECTED_PROTECTION: no stop for B4, B5, B6, B16, B18, B19, B23, B25, B26, B27; a stop
        # but no risk for B8 and B9
        missing = {k for k, e in ms.EXPECTED_PROTECTION.items() if e["stop"] is None or e["risk"] is None}
        self.assertEqual(missing, {"B4", "B5", "B6", "B8", "B9", "B16", "B18", "B19", "B23", "B25", "B26", "B27"})
        _pv, _saved, cands = self.import_brackets()
        self.assertEqual(ti.unfinished_count(self.db), 12)
        self.assertEqual({t.id for t in ti.unfinished(self.db)}, {cands[k].saved_id for k in missing})
        # against the reports that hold no orders: every imported trade is still to finish
        fills = self.journal()
        _pv, saved = self.import_file("tradovate_fills.csv", fills)
        self.assertEqual((len(saved.trade_ids), ti.unfinished_count(fills.db)), (9, 9))
        orders = self.journal()
        _pv, saved = self.import_file("tradovate_orders.csv", orders)
        self.assertEqual((len(saved.trade_ids), ti.unfinished_count(orders.db)), (9, 8))   # T1 has stop and risk


# ---- an Orders file for trades that are in the journal already -------------------------------------------------

def rows_of(conn) -> dict:
    """Every row of every table: {table: {row: {column: value}}} (trades and the tables with an id by that id). Not the
    record of each trade's orders: an Orders file adds to it beside the trade (test_tracking.py)."""
    out = {}
    for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"):
        if name in ("trade_orders", "trade_exit_fills", "trade_evidence"):
            continue
        rows = [dict(r) for r in conn.execute(f'SELECT * FROM "{name}"')]
        out[name] = {r.get("id", n): r for n, r in enumerate(sorted(rows, key=repr))}
    return out


def differences(before: dict, after: dict) -> dict:
    """{(table, row, column): (value before, value after)}"""
    assert {t: set(rows) for t, rows in before.items()} == {t: set(rows) for t, rows in after.items()}, "rows added or lost"
    return {(table, n, column): (value, after[table][n][column])
            for table, rows in before.items() for n, row in rows.items() for column, value in row.items()
            if value != after[table][n][column]}


class ExistingTrades(DbCase):
    """Trades imported from the Fills report alone (no stops), then the same trades with the Orders report."""

    def setUp(self):
        super().setUp()
        pv = ti.preview(ti.read_table(SLTP / FILLS), "tradovate_fills", self.db, pc_offset=PC_OFFSET)
        saved = ti.save(self.db, pv.candidates, self.j.account_ids, backup=False)
        self.assertEqual((len(saved.trade_ids), saved.failed), (28, []))
        self.ids = {k: c.saved_id for k, c in by_trade(pv, ms.EXPECTED_PROTECTION).items()}

    def edit(self, key: str, **values):
        t = self.db.trade(self.ids[key])
        for name, value in values.items():
            setattr(t, name, value)
        self.db.save_trade(t)

    def again(self, orders=BRACKETS, **kw) -> tuple:
        pv = both(orders, db=self.db, **kw)
        return pv, by_trade(pv, ms.EXPECTED_PROTECTION)

    def update(self, key: str, **kw) -> ti.Update:
        return self.again(**kw)[1][key].update

    def fill_in(self, pv, *only: str, **kw) -> ti.Saved:
        wanted = {self.ids[k] for k in only} if only else set(self.ids.values())
        return ti.save(self.db, pv.candidates, self.j.account_ids,
                       updates=[c.update for c in pv.candidates if c.update and c.update.trade_id in wanted], **kw)

    def prices(self, key: str) -> tuple:
        t = self.db.trade(self.ids[key])
        return t.stop_price, t.target_price, t.risk_amount, t.rr, t.take_profits

    def test_update_fills_only_empty_fields(self):
        pv, cands = self.again()
        self.assertEqual({c.status for c in pv.candidates}, {ti.DUPLICATE})
        before = rows_of(self.db.conn)
        saved = self.fill_in(pv)
        self.assertEqual((saved.trade_ids, saved.failed, saved.update_skipped), ([], [], []))
        found = {k for k, e in ms.EXPECTED_PROTECTION.items() if e["stop"] is not None}
        self.assertEqual(len(found), 18)
        self.assertEqual(set(saved.updated_ids), {self.ids[k] for k in found})
        # exactly these cells of the whole database have changed, and every one of them was blank
        want_cells = {}
        for key in found:
            e, t = ms.EXPECTED_PROTECTION[key], self.ids[key]
            target = e["targets"][-1] if e["targets"] else None
            entry = self.db.trade(t).entry_price
            for column, value in (("stop_price", e["stop"]), ("target_price", target), ("risk_amount", e["risk"]),
                                  ("rr", config.risk_reward(entry, e["stop"], target)[0])):
                if value is not None:
                    want_cells["trades", t, column] = (None, value)
            if e["targets"]:
                want_cells["trades", t, "take_profits"] = ("", str(list(e["targets"])))
        after = rows_of(self.db.conn)
        for rows in (before, after):
            del rows["trade_exits"]   # (the orders say how a runner ended that the fills couldn't)
        self.assertEqual(differences(before, after), want_cells)
        self.assertEqual(self.prices("B1"), (25580.0, 25640.0, 80.0, 2.0, [25640.0]))
        self.assertEqual(self.prices("B8")[:3], (25985.0, 26010.0, None))   # scaled in and out: no risk
        for c in self.again()[0].candidates:   # a second time there is nothing left to fill in
            self.assertFalse(c.update.adds, c.update)

    def test_tags_images_exits_checklist_notes_untouched(self):
        """Two trades are filled in: every other column and child row of theirs, and every row of everything else in
        the journal, is the same afterwards."""
        tag = next(t.id for t in self.db.tags())
        self.edit("B1", notes="Held it.\nWell.", strategy="Reversal", quality=4.5, other_reason="x", needs_review=True,
                  images=[TradeImage("a.png", "15m"), TradeImage("b.png", "4H")], rules_followed=True, rr=None,
                  checklist={"Reversal.level_held": 4}, amount=151.2, exit_price=25639.0,
                  tag_ids=self.db.trade(self.ids["B1"]).tag_ids | {tag})
        self.edit("B2", exit_outcome="sl", pnl_override=True, amount=55.0, notes="Typed by hand.")
        pv, _cands = self.again()
        before = rows_of(self.db.conn)
        saved = self.fill_in(pv, "B1", "B2")
        self.assertEqual(set(saved.updated_ids), {self.ids["B1"], self.ids["B2"]})
        changed_cells = differences(before, rows_of(self.db.conn))
        self.assertEqual(changed_cells, {
            ("trades", self.ids["B1"], "stop_price"): (None, 25580.0),
            ("trades", self.ids["B1"], "target_price"): (None, 25640.0),
            ("trades", self.ids["B1"], "risk_amount"): (None, 80.0),
            ("trades", self.ids["B1"], "rr"): (None, 2.0),
            ("trades", self.ids["B1"], "take_profits"): ("", "[25640.0]"),
            ("trades", self.ids["B2"], "stop_price"): (None, 3655.0),
            ("trades", self.ids["B2"], "target_price"): (None, 3640.0),
            ("trades", self.ids["B2"], "risk_amount"): (None, 50.0),
            ("trades", self.ids["B2"], "rr"): (None, 2.0),
            ("trades", self.ids["B2"], "take_profits"): ("", "[3640.0]"),
        })

    def test_typed_stop_target_risk_never_overwritten(self):
        self.edit("B1", stop_price=25590.0, target_price=25700.0, risk_amount=75.0, rr=10.0)
        pv, cands = self.again()
        u = cands["B1"].update
        self.assertEqual((u.sets, u.kept), ({}, ["your stop loss 25590 (the orders show 25580)",
                                                 "your take profit 25700 (the orders show 25640)", "your risk $75.00"]))
        self.assertEqual(u.added(), "a note of its take-profit order (25640)")
        self.fill_in(pv)
        self.assertEqual(self.prices("B1"), (25590.0, 25700.0, 75.0, 10.0, [25640.0]))
        self.edit("B2", stop_price=3655.0, target_price=3640.0, risk_amount=50.0)
        # (B2 was filled in above with the very same values: there is nothing left to say about it)
        self.assertEqual(self.update("B2").nothing, "it already has a stop loss, take profit and risk")

    def test_what_you_cleared_afterwards_stays_blank(self):
        self.fill_in(self.again()[0])
        self.edit("B1", target_price=None, risk_amount=None)
        self.edit("B2", stop_price=None)
        pv, cands = self.again()
        self.assertEqual(cands["B1"].update.sets, {})
        self.assertEqual(cands["B1"].update.blank, {
            "target_price": "you left the take profit blank, so it stays blank",
            "risk_amount": "you left the risk blank, so it stays blank"})
        self.assertNotIn("stop_price", cands["B2"].update.sets)
        self.fill_in(pv)
        self.assertEqual(self.prices("B1")[:3], (25580.0, None, None))
        self.assertIsNone(self.prices("B2")[0])

    def test_a_typed_zero_is_not_a_blank(self):
        self.edit("B1", risk_amount=0.0)
        pv, cands = self.again()
        self.assertNotIn("risk_amount", cands["B1"].update.sets)
        self.fill_in(pv)
        self.assertEqual(self.prices("B1")[2], 0.0)

    def test_risk_from_users_own_stop(self):
        self.edit("B1", stop_price=25590.0)                # 10 points x $2 x 2 contracts
        self.edit("B9", stop_price=3700.0)                 # the order covered 1 of 3; your own stop covers them all
        self.edit("B4", stop_price=25790.0)                # the orders give this one no stop at all
        self.edit("B5", stop_price=3665.0)                 # a long at 3660: this stop was moved into profit
        self.edit("B8", stop_price=25985.0)                # scaled in and out
        pv, cands = self.again()
        self.assertEqual(cands["B1"].update.sets["risk_amount"], 40.0)
        self.assertEqual(cands["B1"].update.risk_note, "10 ÷ 0.25 = 40 ticks × $0.50 × 2 contracts")
        self.assertEqual(cands["B9"].update.sets, {"risk_amount": 300.0})  # short at 3690: 10 points x $10 x 3
        self.assertEqual(cands["B4"].update.sets, {"risk_amount": 20.0})   # 10 points x $2 x 1
        self.assertEqual(cands["B5"].update.sets, {})
        self.assertEqual(cands["B5"].update.blank["risk_amount"], "your stop loss 3665 isn’t on the losing side of the "
                                                                  "entry, so the risk can’t be worked out")
        self.assertNotIn("risk_amount", cands["B8"].update.sets)
        self.assertIn("scaled in and out", cands["B8"].update.blank["risk_amount"])
        self.fill_in(pv)
        self.assertEqual(self.prices("B1"), (25590.0, 25640.0, 40.0, 4.0, [25640.0]))

    def test_a_partly_covering_stop_gives_no_risk_the_second_time_either(self):
        self.fill_in(self.again()[0])
        self.assertEqual(self.prices("B9")[:3], (3695.0, None, None))   # the order covered 1 of 3 contracts
        self.assertEqual(self.update("B9").blank["risk_amount"], "the stop order covered 1 of 3 contracts, so type the "
                                                                 "risk in")

    def test_rr_manual_left_alone(self):
        self.edit("B1", rr=3.5, rr_manual=True)
        self.edit("B2", rr=None, rr_manual=True)
        pv, _cands = self.again()
        self.fill_in(pv)
        self.assertEqual((self.prices("B1")[:4], self.prices("B2")[:4]),
                         ((25580.0, 25640.0, 80.0, 3.5), (3655.0, 3640.0, 50.0, None)))

    def test_trade_with_outcome_or_partial_exits_not_filled(self):
        self.edit("B1", exit_outcome="tp")
        self.edit("B2", exits=[TradeExit("partial", 3655.3, 1.0, -53.0, True, "sl")], pnl_override=True)
        pv, cands = self.again()
        before = rows_of(self.db.conn)
        for key in ("B1", "B2"):
            u = cands[key].update
            self.assertEqual((u.adds, u.blocked, u.nothing),
                             (False, True, "the P/L is worked out from the Outcome (or the partial exits), and adding "
                                           "the stop or risk would change it"))
        saved = self.fill_in(pv, "B1", "B2")
        self.assertEqual((saved, differences(before, rows_of(self.db.conn))), (ti.Saved(), {}))

    def test_edited_entry_or_contracts_fills_stop_but_not_risk(self):
        self.edit("B1", entry_price=25601.0)
        self.edit("B2", contracts=4.0)
        self.edit("B7", entry_price=None)
        self.edit("B11", entry_price=26170.0)   # below the stop the orders show (26180): it would turn into a short
        pv, cands = self.again()
        for key, why in (("B1", "entry price"), ("B2", "contracts"), ("B7", "entry price")):
            u, e = cands[key].update, ms.EXPECTED_PROTECTION[key]
            self.assertEqual(u.sets, {"stop_price": e["stop"], "target_price": e["targets"][-1]}, key)
            self.assertEqual(u.blank, {"risk_amount": f"risk not filled in: the {why} in your journal and in the fills "
                                                      "aren’t the same"})
        self.assertEqual(cands["B11"].update.sets, {"target_price": 26240.0})
        self.assertIn("on the wrong side of the entry in your journal (26170)", cands["B11"].update.blank["stop_price"])

    def test_trade_open_in_editor_with_unsaved_edits_not_touched(self):
        pv, cands = self.again(busy_id=self.ids["B1"])
        u = cands["B1"].update
        self.assertEqual((u.adds, u.blocked), (False, True))
        self.assertTrue(u.nothing.startswith("open in the editor with unsaved changes: not touched."))
        saved = self.fill_in(pv)
        self.assertNotIn(self.ids["B1"], saved.updated_ids)
        self.assertEqual(self.prices("B1"), (None, None, None, None, []))
        self.assertEqual(len(saved.updated_ids), 17)

    def test_lookalike_never_updated(self):
        with self.db.conn:   # B1 as if typed by hand: the same trade to the eye, without its fills
            self.db.conn.execute("DELETE FROM trade_fills WHERE trade_id = ?", (self.ids["B1"],))
        pv, cands = self.again()
        c = cands["B1"]
        self.assertEqual((c.status, c.duplicate_of, c.certain), (ti.DUPLICATE, self.ids["B1"], True))
        self.assertEqual((c.update.adds, c.update.blocked, c.update.nothing),
                         (False, True, "only a look-alike, not tied by order number"))
        self.fill_in(pv)
        self.assertEqual(self.prices("B1"), (None, None, None, None, []))

    def test_journal_trade_with_other_fills_or_quantities_not_updated(self):
        stored = self.db.trade_fills(self.ids["B1"])
        with self.db.conn:
            self.db.conn.execute("INSERT INTO trade_fills (trade_id, fill_key, symbol, side, qty, price, filled_at, "
                                 "order_id) VALUES (?, 'extra', 'MNQZ6', 'buy', 1, 25601, '2026-12-08 00:01:00', '99')",
                                 (self.ids["B1"],))
            self.db.conn.execute("UPDATE trade_fills SET qty = qty + 1 WHERE trade_id = ? AND side = 'buy'",
                                 (self.ids["B2"],))
            self.db.conn.execute("DELETE FROM trade_fills WHERE id = (SELECT MAX(id) FROM trade_fills WHERE trade_id = ?)",
                                 (self.ids["B7"],))
        self.assertEqual(len(stored), 2)
        _pv, cands = self.again()
        for key in ("B1", "B2", "B7"):
            self.assertEqual((cands[key].update.adds, cands[key].update.nothing),
                             (False, "its fills in this file and in your journal don’t match exactly"), key)

    def test_fills_split_over_two_journal_trades_not_updated(self):
        with self.db.conn:
            self.db.conn.execute("UPDATE trade_fills SET trade_id = ? WHERE id = (SELECT MAX(id) FROM trade_fills WHERE "
                                 "trade_id = ?)", (self.ids["B4"], self.ids["B1"]))
        _pv, cands = self.again()
        self.assertEqual((cands["B1"].status, cands["B1"].update.adds), (ti.DUPLICATE, False))
        self.assertFalse(cands["B4"].update.adds)

    def test_orders_alone_updates_by_order_number(self):
        pv = sltp(BRACKETS, db=self.db)   # its fills have keys of their own: only the order numbers tie them
        saved = self.fill_in(pv)
        self.assertEqual((len(saved.updated_ids), saved.update_skipped), (18, []))
        self.assertEqual(self.prices("B1"), (25580.0, 25640.0, 80.0, 2.0, [25640.0]))
        # a reversal: one order closes the one trade and opens the next, and each gets its own stop
        self.assertEqual((self.prices("B20")[:3], self.prices("B21")[:3]),
                         ((3714.0, 3732.0, 60.0), (3732.0, 3714.0, 60.0)))
        self.assertEqual(self.prices("B22")[0], 26580.0)
        self.assertIsNone(self.prices("B23")[0])

    def test_shot_trade_updated_by_order_number(self):
        with self.db.conn:   # as the screenshot import stores them: its own keys, the broker's order numbers
            self.db.conn.execute("UPDATE trade_fills SET fill_key = 'MNQ|' || side || '|order:' || order_id || '#' || id, "
                                 "symbol = 'MNQZ2026' WHERE trade_id = ?", (self.ids["B1"],))
        pv, cands = self.again()
        self.assertEqual(cands["B1"].update.sets,
                         {"stop_price": 25580.0, "target_price": 25640.0, "risk_amount": 80.0, "rr": 2.0})
        with self.db.conn:   # the same numbers on other fills, days apart, prove nothing
            self.db.conn.execute("UPDATE trade_fills SET filled_at = '2026-11-02 10:00:00' WHERE trade_id = ?",
                                 (self.ids["B1"],))
        u = self.update("B1")
        self.assertFalse(u is not None and u.adds)

    def test_only_an_orders_file_updates(self):
        for pv in (ti.preview(ti.read_table(SLTP / FILLS), "tradovate_fills", self.db, pc_offset=PC_OFFSET),
                   both("tradovate_orders_other_week.csv", db=self.db),
                   both("tradovate_orders_utc_timestamp.csv", db=self.db)):
            self.assertEqual({c.status for c in pv.candidates}, {ti.DUPLICATE})
            self.assertEqual({c.update for c in pv.candidates}, {None})

    def test_performance_import_not_updated(self):
        j = self.journal()
        _pv, saved = self.import_file("tradovate_performance.csv", j)   # its fills have no order numbers
        self.assertEqual(len(saved.trade_ids), 8)
        pv = make_preview(j.db, "tradovate_orders.csv")
        self.assertEqual([c.update for c in pv.candidates if c.update and c.update.adds], [])
        again = make_preview(j.db, "tradovate_performance.csv")         # and the report itself never updates anything
        self.assertEqual({c.update for c in again.candidates}, {None})

    def test_row_changed_meanwhile_skipped_and_reported(self):
        pv, cands = self.again()
        self.edit("B1", stop_price=25585.0)          # typed while the window was open
        self.edit("B2", notes="just a note")         # doesn't matter to the fill-in
        self.db.delete_trade(self.ids["B7"])
        saved = self.fill_in(pv, "B1", "B2", "B7")
        self.assertEqual(saved.updated_ids, [self.ids["B2"]])
        why = "changed while this window was open: not touched"
        self.assertEqual(saved.update_skipped, [(cands["B1"].update, why), (cands["B7"].update, why)])
        self.assertEqual(self.prices("B1"), (25585.0, None, None, None, []))

    def test_one_that_fails_does_not_stop_the_rest(self):
        pv, cands = self.again()
        real = self.db.fill_blanks, self.db.set_take_profits

        def fill_blanks(trade_id, sets, seen):
            if trade_id == self.ids["B1"]:
                raise RuntimeError("database is locked")
            return real[0](trade_id, sets, seen)

        def set_take_profits(trade_id, prices):
            if trade_id == self.ids["B2"]:
                raise RuntimeError("disk full")
            return real[1](trade_id, prices)

        with mock.patch.object(self.db, "fill_blanks", fill_blanks), \
                mock.patch.object(self.db, "set_take_profits", set_take_profits):
            saved = self.fill_in(pv, "B1", "B2", "B7")
        self.assertEqual(saved.updated_ids, [self.ids["B2"], self.ids["B7"]])
        self.assertEqual(saved.update_skipped, [
            (cands["B1"].update, "not touched: database is locked"),
            (cands["B2"].update, "only its list of take-profit orders is missing: disk full")])
        self.assertEqual((self.prices("B1")[0], self.prices("B2")[0], self.prices("B7")[0]), (None, 3655.0, 3662.0))

    def test_account_change_recomputes_updates(self):
        pv, cands = self.again()
        self.assertTrue(cands["B1"].update.adds)
        self.edit("B1", stop_price=25590.0)
        pv.mark(self.db, self.j.account_ids, self.ids["B2"])
        self.assertEqual(cands["B1"].update.sets["risk_amount"], 40.0)
        self.assertTrue(cands["B2"].update.blocked)
        self.db.delete_trade(self.ids["B1"])
        pv.mark(self.db)
        self.assertEqual((cands["B1"].status, cands["B1"].update), (ti.NEW, None))
        self.assertFalse(cands["B2"].update.blocked)

    def test_backup_made_first_also_for_update_only(self):
        pv, _cands = self.again()
        saved = self.fill_in(pv, "B1")
        self.assertEqual(self.safety_copies(), [saved.backup])
        copy = sqlite3.connect(saved.backup)
        self.addCleanup(copy.close)
        self.assertEqual(copy.execute("SELECT stop_price FROM trades WHERE id = ?", (self.ids["B1"],)).fetchone(), (None,))
        self.assertEqual(self.prices("B1")[0], 25580.0)

    def test_without_a_backup_nothing_in_the_journal_is_changed(self):
        pv, cands = self.again()
        before = rows_of(self.db.conn)
        with mock.patch.object(ti, "backup_before", return_value=None):
            saved = self.fill_in(pv, "B1")
        self.assertEqual((saved.updated_ids, saved.update_skipped), ([], [
            (cands["B1"].update, "no safety copy of your journal could be made first: not touched")]))
        self.assertEqual(differences(before, rows_of(self.db.conn)), {})

    def test_nothing_to_do_writes_nothing(self):
        pv, _cands = self.again()
        before = rows_of(self.db.conn)
        saved = ti.save(self.db, pv.candidates, self.j.account_ids, updates=[])
        self.assertEqual((saved, self.safety_copies()), (ti.Saved(), []))
        saved = self.fill_in(pv, "B4")   # an update that adds nothing
        self.assertEqual((saved, self.safety_copies()), (ti.Saved(), []))
        self.assertEqual(differences(before, rows_of(self.db.conn)), {})


if __name__ == "__main__":
    unittest.main()
