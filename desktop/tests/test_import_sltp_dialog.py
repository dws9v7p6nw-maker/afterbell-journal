"""Stop loss and take profit in the Import window: the Stop, Take profit, Risk and R columns, the line that counts
them, the notes about the file's orders, what is said after the import, and the take profits on the trade screen.

Run (from anywhere):
    python -I -B -X utf8 -m unittest discover -s tests -p "test_import_sltp_dialog.py" -v

The harness (temporary journal, stubbed message boxes and file chooser) is the one of test_import_dialog.py; the
Orders reports are the made-up ones of tests/samples_sltp, and the expected values are make_samples' EXPECTED_*.
"""
from __future__ import annotations

import re
import unittest

import test_import_dialog as base  # it points config at a temporary folder before anything is imported

from PySide6.QtCore import QPoint, Qt  # noqa: E402
from PySide6.QtGui import QColor  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import import_view as iv  # noqa: E402
import journal_view  # noqa: E402
import make_samples as ms  # noqa: E402
import order_match as om  # noqa: E402
import style  # noqa: E402
import trade_import as ti  # noqa: E402
from db import Trade, TradeExit  # noqa: E402
from import_view import C_DATE, C_PNL, C_R, C_RISK, C_STATUS, C_STOP, C_TIME, C_TP  # noqa: E402
from test_import_dialog import BOX, DialogCase, cell, pump, squash, tick_box, tick_rows  # noqa: E402

setUpModule, tearDownModule = base.setUpModule, base.tearDownModule

BRACKETS = "tradovate_orders_brackets.csv"
TODO = "tick “Imported, missing stop or risk” above the Journal list."
LAST_PRICE = "Each price is where that limit order ended; a target you moved shows only its last price."


class SltpCase(DialogCase):
    maxDiff = None

    def sltp(self, name: str = BRACKETS) -> iv.ImportDialog:
        dlg = self.open(ti.read_table(ms.OUT_SLTP / name), "tradovate")
        dlg.resize(1240, 780)   # its usual size (the screen of the PC running the tests may be smaller)
        pump()
        return dlg

    def rows_by_trade(self, dlg) -> dict[str, int]:
        """EXPECTED_PROTECTION key -> its row."""
        keys = {(e["account"], e["symbol"], e["entry"]): k for k, e in ms.EXPECTED_PROTECTION.items()}
        out = {keys[c.account, c.symbol, c.entry_at.strftime("%Y-%m-%d %H:%M:%S")]: r
               for r, c in enumerate(dlg.preview.candidates)}
        self.assertEqual(set(out), set(ms.EXPECTED_PROTECTION))
        return out

    def tip(self, dlg, row: int, column: int) -> str:
        return squash(dlg.rows.item(row, column).toolTip())


class Columns(SltpCase):
    def test_new_columns_and_alignment(self):
        dlg = self.sltp()
        heads = [dlg.rows.horizontalHeaderItem(c) for c in range(dlg.rows.columnCount())]
        self.assertEqual([h.text() for h in heads[C_PNL:]], ["P/L", "Stop", "Take profit", "Risk", "R", "Status"])
        for c in (C_STOP, C_TP, C_RISK, C_R):
            self.assertEqual(heads[c].textAlignment(), Qt.AlignRight | Qt.AlignVCenter)
            for r in range(dlg.rows.rowCount()):
                self.assertEqual(dlg.rows.item(r, c).textAlignment(), Qt.AlignRight | Qt.AlignVCenter)

    def test_the_four_cells_of_every_trade(self):
        dlg = self.sltp()
        shown = {k: tuple(cell(dlg, r, c) for c in (C_STOP, C_TP, C_RISK, C_R))
                 for k, r in self.rows_by_trade(dlg).items()}
        # stop, targets and risk from EXPECTED_PROTECTION; R = the P/L by hand over that risk
        self.assertEqual({k: shown[k] for k in ("B1", "B2", "B3", "B4", "B5", "B6", "B8", "B9", "B10", "B13", "B16",
                                                "B23", "B25", "B28")}, {
            "B1": ("25580", "25640", "$80.00", "+2.00R"),       # +160 / 80
            "B2": ("3655", "3640", "$50.00", "-1.06R"),         # -53 / 50
            "B3": ("25680", "25760 +2", "$120.00", "+1.75R"),   # +210 / 120 (the furthest TP shown)
            "B4": ("Moved", "—", "—", "—"),
            "B5": ("Unclear", "—", "—", "—"),                   # several stop prices
            "B6": ("Trailing", "—", "—", "—"),
            "B8": ("25985", "26010", "—", "—"),                 # scaled in and out: a stop, no risk
            "B9": ("3695", "—", "—", "—"),
            "B10": ("26080", "26140 +1", "$80.00", "-1.04R"),   # -83 / 80
            "B13": ("26285", "—", "$30.00", "+0.67R"),         # +20 / 30
            "B16": ("Unclear", "—", "—", "—"),
            "B23": ("No stop", "—", "—", "—"),
            "B25": ("Unclear", "— ?", "—", "—"),                # no target, and one that needs a look
            "B28": ("26780", "26840 +1 ?", "$40.00", "+0.30R"), # +12 / 40
        })
        words = {om.NONE: "No stop", om.MOVED: "Moved", om.SEVERAL: "Unclear", om.UNCLEAR: "Unclear",
                 om.TRAILING: "Trailing"}
        for key, e in ms.EXPECTED_PROTECTION.items():
            stop = words[e["state"]] if e["stop"] is None else f"{e['stop']:g}"
            risk = "—" if e["risk"] is None else f"${e['risk']:.2f}"
            self.assertEqual((shown[key][0], shown[key][2]), (stop, risk), key)
            self.assertEqual(shown[key][3] == "—", e["risk"] is None, key)

    def test_stop_cell_words_and_tooltips(self):
        dlg = self.sltp()
        rows = self.rows_by_trade(dlg)
        self.assertEqual(self.tip(dlg, rows["B4"], C_STOP), "The stop order ended at 25800, at your entry: moved to "
                                                            "break-even, so it isn’t the planned stop.")
        self.assertEqual(self.tip(dlg, rows["B23"], C_STOP), "No stop order for this trade in the Orders file.")
        self.assertEqual(self.tip(dlg, rows["B9"], C_RISK), "The stop order covered 1 of 3 contracts, so type the risk "
                                                            "in.")
        self.assertEqual(self.tip(dlg, rows["B9"], C_R), self.tip(dlg, rows["B9"], C_RISK))
        self.assertEqual(self.tip(dlg, rows["B1"], C_RISK), "20 ÷ 0.25 = 80 ticks × $0.50 × 2 contracts.")
        self.assertEqual(self.tip(dlg, rows["B1"], C_R), "P/L ÷ risk")
        # several targets: every price once, then what each one means
        self.assertEqual(self.tip(dlg, rows["B3"], C_TP),
                         "Take-profit orders: 25720 (filled) · 25740 (filled) · 25760. The furthest from the entry "
                         "is saved as the Take profit; all are kept on the trade. " + LAST_PRICE)
        self.assertEqual(self.tip(dlg, rows["B28"], C_TP),
                         "Take-profit orders: 26810 · 26840. The furthest from the entry is saved as the Take profit; "
                         "all are kept on the trade. " + LAST_PRICE + " The nearest (26810) was a limit order that was "
                         "cancelled (timed 6:12:00 am); if it was only an attempt to get out, it wasn’t a take profit "
                         "(the Take profit is the furthest, 26840).")
        self.assertEqual(self.tip(dlg, rows["B25"], C_TP),   # the reason it needs a look is said once
                         "No take-profit order for this trade in the Orders file. An entry order that never filled "
                         "sits beside this Sell Limit (4:06:10 am), so it can’t be told whether the limit order belonged "
                         "to this trade or to that order.")
        for r in rows.values():
            for c in (C_STOP, C_TP, C_RISK, C_R):
                text = dlg.rows.item(r, c).toolTip()
                self.assertTrue(text, (r, c))
                self.assertFalse(text.endswith(".."), text)
                self.assertLessEqual(max(map(len, text.splitlines())), 90, "a tooltip line runs off the screen")

    def test_a_damaged_order_number_is_not_covered(self):
        text = (ms.OUT_SLTP / BRACKETS).read_text("utf-8")
        number = str(ms.FIRST_BRACKET_ORDER)   # B1's entry order
        self.assertIn(number, text)
        dlg = self.open(ti.read_table(text.replace(number, "7.10E+11"), "resaved.csv"), "tradovate")
        self.assertEqual(cell(dlg, 0, C_STOP), "Not covered")
        self.assertEqual(self.tip(dlg, 0, C_STOP), "This trade’s order numbers were damaged in the file (re-saved in a "
                                                   "spreadsheet), so orders can’t be tied to it.")

    def test_a_trade_in_doubt_or_still_open_is_never_called_no_stop(self):
        dlg = self.open("tradovate_orders.csv", "tradovate")
        r = next(r for r, c in enumerate(dlg.preview.candidates) if c.status == ti.OPEN)
        self.assertEqual([cell(dlg, r, c) for c in (C_STOP, C_TP, C_RISK, C_R)], ["—"] * 4)
        self.assertEqual(self.tip(dlg, r, C_STOP), "Still open.")
        c = dlg.preview.candidates[0]   # as build() and the matcher leave a trade whose fills couldn't all be read
        c.status, c.include = ti.DOUBT, False
        c.protection = om.Protection(stop_note="not looked up: the trade itself may be wrong",
                                     target_note="not looked up: the trade itself may be wrong", risk_note=om.NO_RISK)
        dlg._fill_rows()
        self.assertEqual([cell(dlg, 0, c) for c in (C_STOP, C_TP, C_RISK, C_R)], ["Unclear", "—", "—", "—"])
        self.assertEqual(self.tip(dlg, 0, C_STOP), "Not looked up: the trade itself may be wrong.")

    def test_a_file_without_orders_shows_dashes_and_the_reason(self):
        dlg = self.open("tradovate_fills.csv", "tradovate")
        for r in range(len(dlg.preview.candidates)):
            for c in (C_STOP, C_TP, C_RISK, C_R):
                self.assertEqual(cell(dlg, r, c), "—")
                self.assertEqual(dlg.rows.item(r, c).foreground().color().name(), QColor(style.MUTED).name())
            self.assertEqual(self.tip(dlg, r, C_STOP), "The Fills report doesn’t list stop or target orders. Pick the "
                                                       "Orders report together with it.")
            self.assertEqual(self.tip(dlg, r, C_TP), self.tip(dlg, r, C_STOP))
        self.assertIsNone(dlg.rows.item(dlg.rows.rowCount() - 1, C_STOP), "an unreadable row has no such cells")

    def test_status_text_unchanged(self):
        dlg = self.sltp()
        self.assertEqual({cell(dlg, r, C_STATUS) for r in tick_rows(dlg)}, {"New"})
        self.assertEqual({dlg.rows.item(r, C_STATUS).toolTip() for r in tick_rows(dlg)}, {""})

    def test_only_pnl_coloured(self):
        dlg = self.sltp()
        muted = QColor(style.MUTED).name()
        for r in tick_rows(dlg):
            self.assertIn(dlg.rows.item(r, C_PNL).foreground().color().name(),
                          (QColor(style.WIN).name(), QColor(style.LOSS).name()))
            for c in (C_STOP, C_TP, C_RISK, C_R):
                item = dlg.rows.item(r, c)
                if item.text() == "—":
                    self.assertEqual(item.foreground().color().name(), muted)
                else:
                    self.assertEqual(item.foreground().style(), Qt.NoBrush, item.text())


class Widths(SltpCase):
    def status_edge(self, dlg) -> int:
        header = dlg.rows.horizontalHeader()
        return header.sectionViewportPosition(C_STATUS) + header.sectionSize(C_STATUS)

    def test_status_visible_at_default_width(self):
        dlg = self.sltp()
        self.assertEqual(dlg.width(), 1240)
        self.assertLessEqual(self.status_edge(dlg), dlg.rows.viewport().width())
        self.assertEqual(dlg.rows.horizontalScrollBar().maximum(), 0)
        self.assertFalse(dlg.rows.horizontalScrollBar().isVisible())
        self.assertGreaterEqual(dlg.rows.columnWidth(C_STATUS),
                                dlg.rows.fontMetrics().horizontalAdvance("Already in your journal") + 16)
        for c in range(C_DATE, C_STATUS):
            self.assertGreaterEqual(dlg.rows.columnWidth(c), dlg.rows.sizeHintForColumn(c), "nothing is cut short")

    def test_a_narrower_window_shortens_date_and_time_and_gives_them_back(self):
        dlg = self.sltp()
        usual = [dlg.rows.columnWidth(c) for c in range(len(iv.COLUMNS))]
        dlg.resize(1000, 780)
        pump()
        header = dlg.rows.horizontalHeader()
        self.assertEqual(dlg.rows.horizontalScrollBar().maximum(), 0)
        self.assertLessEqual(self.status_edge(dlg), dlg.rows.viewport().width())
        self.assertGreaterEqual(dlg.rows.columnWidth(C_STATUS), header.sectionSizeHint(C_STATUS))
        for c in range(C_DATE, C_STATUS):
            self.assertGreaterEqual(dlg.rows.columnWidth(c), header.sectionSizeHint(c), "never below its header")
            if c not in (C_DATE, C_TIME):
                self.assertGreaterEqual(dlg.rows.columnWidth(c), dlg.rows.sizeHintForColumn(c), "prices stay whole")
        dlg.resize(1240, 780)
        pump()
        self.assertEqual([dlg.rows.columnWidth(c) for c in range(len(iv.COLUMNS))], usual)

    def test_date_and_start_time_can_always_be_read(self):
        dlg = self.sltp()
        self.assertEqual((cell(dlg, 0, C_DATE), cell(dlg, 0, C_TIME)), ("Tue 8 Dec 2026", "12:00 am → 12:12 am"))
        for width in (1000, 800):
            dlg.resize(width, 780)
            pump()
            self.assertEqual(cell(dlg, 0, C_DATE), "8 Dec")
            for c in (C_DATE, C_TIME):
                self.assertGreaterEqual(dlg.rows.columnWidth(c), dlg.rows.sizeHintForColumn(c), (width, c))
        self.assertEqual(cell(dlg, 0, C_TIME), "12:00 am")
        self.assertGreater(dlg.rows.horizontalScrollBar().maximum(), 0)
        self.assertGreaterEqual(dlg.rows.columnWidth(C_STATUS), dlg.rows.sizeHintForColumn(C_STATUS))
        dlg.resize(1240, 780)
        pump()
        self.assertEqual((cell(dlg, 0, C_DATE), cell(dlg, 0, C_TIME)), ("Tue 8 Dec 2026", "12:00 am → 12:12 am"))

    def test_tab_goes_through_every_row_to_the_buttons(self):
        dlg = self.sltp(FILLS)
        dlg.select_all.setFocus()
        pump()
        rows, view = [], dlg.rows.viewport().rect()
        for _ in range(60):
            QApplication.setActiveWindow(dlg)   # keys only go to the active window, and another one can take that away
            QTest.keyClick(dlg.focusWidget(), Qt.Key_Tab)
            pump(1)
            at = next((r for r in tick_rows(dlg) if tick_box(dlg, r) is dlg.focusWidget()), None)
            if at is None:
                break
            rows.append(at)
            self.assertTrue(view.contains(dlg.rows.visualRect(dlg.rows.model().index(at, 0))), f"row {at} is out of sight")
        self.assertEqual(rows, list(range(28)))
        self.assertIs(dlg.focusWidget(), dlg.add_orders)
        QTest.keyClick(dlg.focusWidget(), Qt.Key_Tab)
        self.assertIs(dlg.focusWidget(), dlg.cancel)
        QTest.keyClick(dlg.focusWidget(), Qt.Key_Tab)
        self.assertIs(dlg.focusWidget(), dlg.go)

    def test_a_column_you_widened_stays_wide_in_a_wider_window(self):
        dlg = self.sltp()
        dlg.rows.setColumnWidth(C_TP, 200)
        dlg.resize(1700, 780)
        pump()
        self.assertEqual(dlg.rows.columnWidth(C_TP), 200)


class Words(SltpCase):
    def test_summary_line_counts(self):
        # by hand from EXPECTED_PROTECTION: 18 stops, 12 trades with a target; no stop on 10 and no risk on 2 more
        stops = sum(e["stop"] is not None for e in ms.EXPECTED_PROTECTION.values())
        targets = sum(bool(e["targets"]) for e in ms.EXPECTED_PROTECTION.values())
        self.assertEqual((stops, targets), (18, 12))
        dlg = self.sltp()
        self.assertEqual(dlg.protection.text(), "Stop loss found for 18 of 28 trades  ·  take profit for 12  ·  12 to "
                                                "fill in by hand  ·  2 take profits to check")
        self.assertEqual(dlg.protection.objectName(), "muted")
        self.assertFalse(dlg.protection.isHidden())
        self.assertEqual(dlg.summary.text(), "96 rows → 28 trades  ·  28 new")
        one = self.open("tradovate_orders.csv", "tradovate")   # 9 trades and one still open, which doesn't count
        self.assertEqual(one.protection.text(),
                         "Stop loss found for 1 of 9 trades  ·  take profit for 0  ·  8 to fill in by hand")

    def test_summary_line_without_orders_gives_the_reason_with_one_full_stop(self):
        dlg = self.open("tradovate_fills.csv", "tradovate")
        self.assertEqual(dlg.protection.text(), "No stops or targets: the Fills report doesn’t list stop or target "
                                                "orders. Pick the Orders report together with it.")
        why = ("The Orders report’s Timestamp and Fill Time columns are on different clocks (about 11 hours apart), so "
               "order times can’t be trusted. No stop loss or take profit was read.")
        refused = self.sltp("tradovate_orders_utc_timestamp.csv")   # this reason is a whole sentence already
        self.assertEqual(refused.protection.text(), "No stops or targets: " + why)
        self.assertTrue(refused.protection.isHidden(), "the same sentence twice")
        self.assertEqual(refused.warnings.text(), why)
        self.assertFalse(refused.warnings.isHidden())
        self.assertNotIn("were read for stop loss", refused.notes.text())
        self.assertEqual(self.tip(refused, 0, C_STOP), why)

    def test_a_file_without_trades_has_no_such_line(self):
        lines = (base.SAMPLES / "tradovate_orders.csv").read_text("utf-8").splitlines()
        cancelled = next(line for line in lines[1:] if " Canceled" in line)
        dlg = self.open(ti.read_table(f"{lines[0]}\r\n{cancelled}\r\n", "nothing-filled.csv"), "tradovate")
        self.assertEqual(dlg.protection.text(), "")
        self.assertTrue(dlg.protection.isHidden())

    def test_order_notes_and_warnings_are_shown(self):
        dlg = self.sltp()
        self.assertEqual(dlg.notes.text().splitlines(),
                         ["36 orders that never filled (cancelled or rejected) left out. Stop and limit orders among "
                          "them were read for stop loss / take profit."] + dlg.preview.parsed.order_notes)
        self.assertEqual(len(dlg.preview.parsed.order_notes), 3)
        self.assertIn("whether Timestamp is when an order was placed", squash(dlg.notes.toolTip()))
        self.assertTrue(dlg.warnings.isHidden())
        text = (ms.OUT_SLTP / BRACKETS).read_text("utf-8").splitlines()
        row = next(n for n, line in enumerate(text) if " Canceled" in line and " Sell" in line)
        text[row] = text[row].replace(" Sell", " Hold")
        bad = self.open(ti.read_table("\r\n".join(text), "one-bad-order.csv"), "tradovate")
        self.assertEqual(bad.warnings.text(),
                         f"1 order couldn’t be read (row {row + 1}); the trades around it are flagged.")

    def test_orders_listed_once_per_change_are_counted_as_orders(self):
        dlg = self.sltp("tradovate_orders_versions.csv")   # 6 orders, 4 of them filled
        self.assertTrue(dlg.notes.text().startswith("2 orders that never filled (cancelled or rejected) left out."),
                        dlg.notes.text())


FILLS = "tradovate_fills_brackets.csv"
FILLS_LABEL = "Tradovate · Fills report"


class TwoFiles(SltpCase):
    """The preview with a Fills report and its Orders report, and the button that adds the second one."""

    def choose(self, dlg, path):
        BOX.reset()
        BOX.file = str(path) if path else ""
        dlg.add_orders.click()
        pump()

    def test_add_orders_button_rebuilds_keeps_ticks(self):
        dlg = self.sltp(FILLS)
        self.assertFalse(dlg.add_orders.isHidden())
        self.assertEqual((dlg.add_orders.text(), dlg.add_orders.objectName()), ("Add Orders file…", ""))
        self.assertFalse(dlg.add_orders.isDefault() or dlg.add_orders.autoDefault(), "Enter still imports")
        self.assertEqual(dlg.file_line.full_text(), f"{FILLS}  ·  {FILLS_LABEL}")
        before = [tuple(cell(dlg, r, c) for c in range(1, C_STOP)) for r in tick_rows(dlg)]
        tick_box(dlg, 3).click()
        box = next(iter(dlg._account_boxes.values()))
        box.setCurrentIndex(box.count() - 1)
        account = box.currentData()

        self.choose(dlg, ms.OUT_SLTP / BRACKETS)
        self.assertEqual([k for k, _ in BOX.calls], ["file"])
        self.assertEqual(BOX.of("file")[0][1:4], ("Import trades · choose the Tradovate Orders report",
                                                  str(iv.downloads_folder()), iv.FILE_FILTER))
        self.assertEqual(dlg.file_line.full_text(),
                         f"{FILLS} + {BRACKETS}  ·  {FILLS_LABEL} + Orders report (stops and targets only)")
        self.assertEqual(dlg.add_orders.text(), "Use a different Orders file…")
        self.assertEqual([r for r in tick_rows(dlg) if not tick_box(dlg, r).isChecked()], [3])
        self.assertEqual(next(iter(dlg._account_boxes.values())).currentData(), account)
        self.assertEqual(dlg.go.text(), "Import 27 trades")
        self.assertEqual([tuple(cell(dlg, r, c) for c in range(1, C_STOP)) for r in tick_rows(dlg)], before,
                         "the trades themselves are exactly those of the Fills file")
        self.assertEqual(dlg.protection.text(), "Stop loss found for 18 of 28 trades  ·  take profit for 12  ·  12 to "
                                                "fill in by hand  ·  2 take profits to check")
        rows = self.rows_by_trade(dlg)
        self.assertEqual([cell(dlg, rows["B1"], c) for c in (C_STOP, C_TP, C_RISK, C_R)],
                         ["25580", "25640", "$80.00", "+2.00R"])
        self.assertFalse(dlg.zone_box.isVisible(), "the two files prove the Orders report's clock: nothing to choose")
        self.assertEqual(dlg.notes.text().splitlines(), dlg.preview.parsed.order_notes)

        # another file instead, which doesn't belong to this one; then the chooser cancelled
        self.choose(dlg, ms.OUT_SLTP / "tradovate_orders_other_week.csv")
        self.assertIn("None of the order numbers in the Fills file appear in the Orders file", dlg.warnings.text())
        self.assertEqual({cell(dlg, r, C_STOP) for r in tick_rows(dlg)}, {"—"})
        self.choose(dlg, None)
        self.assertIn("tradovate_orders_other_week.csv", dlg.file_line.full_text())

    def test_the_button_is_only_there_for_a_fills_report(self):
        for name, source in (("tradovate_orders.csv", "tradovate"), ("tradovate_performance.csv", "tradovate"),
                             ("deepcharts.csv", "deepcharts"), ("generic_trades.csv", "generic")):
            self.assertTrue(self.open(name, source).add_orders.isHidden(), name)

    def test_wrong_file_as_orders_message(self):
        dlg = self.sltp(FILLS)
        shown = dlg.preview
        for name, what in (("tradovate_performance.csv", "it’s the Tradovate Performance report"),
                           ("tradovate_fills.csv", "it’s the Tradovate Fills report"),
                           ("tradovate_cash_history.csv", "it’s Tradovate’s Cash History report"),
                           ("generic_trades.csv", "the journal doesn’t know its columns")):
            with self.subTest(file=name):
                self.choose(dlg, base.SAMPLES / name)
                self.assertEqual(BOX.text("warning"),
                                 f"{name}\n\nThat isn’t a Tradovate Orders report ({what}). In Tradovate: Account > "
                                 "Reports > Orders, then Download CSV.")
                self.assertIs(dlg.preview, shown)
        self.choose(dlg, base.SAMPLES / "empty.csv")
        self.assertIn("The file is empty", BOX.text("warning"))
        self.assertIs(dlg.preview, shown)
        self.assertIsNone(dlg.orders_table)

    def test_a_preview_that_can_t_be_rebuilt_leaves_the_one_on_screen(self):
        dlg = self.sltp(FILLS)
        real, shown = ti.preview, dlg.preview

        def broken(*_args, **_kwargs):
            raise ti.CsvError("the times can’t be converted")

        ti.preview = broken
        self.addCleanup(setattr, ti, "preview", real)
        self.choose(dlg, ms.OUT_SLTP / BRACKETS)
        self.assertEqual(BOX.text("warning"), "the times can’t be converted")
        self.assertIs(dlg.preview, shown)
        self.assertIsNone(dlg.orders_table)
        self.assertEqual(dlg.file_line.full_text(), f"{FILLS}  ·  {FILLS_LABEL}")

    def test_inactive_fills_keep_their_own_note(self):
        dlg = self.open("tradovate_fills.csv", "tradovate")
        self.choose(dlg, base.SAMPLES / "tradovate_orders.csv")
        self.assertEqual(dlg.notes.text().splitlines()[0], "1 row that isn’t a live fill (inactive or repeated) left out.")
        self.assertNotIn("never filled", dlg.notes.text())


class GenericMapping(SltpCase):
    """Which column is which: the Stop loss and Take profit rows, and the preview made from them."""

    def mapping(self, head: str, cells: str) -> iv.ImportDialog:
        return self.open(ti.read_table(
            f"Symbol,Side,Qty,Entry Time,Exit Time,Entry Price,Exit Price,{head}\n"
            f"MNQZ6,Long,1,2026-12-14 09:00:00,2026-12-14 09:10:00,25600,25610,{cells}\n", "mine.csv"), "generic")

    def targets(self, dlg) -> list[str]:
        """The Take profit rows on screen; a row's name, box and example come and go together."""
        shown = []
        for key in ti.TARGET_FIELDS:
            (hidden,) = {w.isHidden() for w in (dlg._field_names[key], dlg._field_boxes[key], dlg._samples[key])}
            shown += [key] * (not hidden)
        return shown

    def test_tp_rows_appear_progressively(self):
        dlg = self.mapping("A,B,C,D,E", "25580,25640,25660,25700,25800")
        self.assertFalse(dlg._field_boxes["stop"].isHidden())
        self.assertEqual(self.targets(dlg), ["tp"])
        for n, key in enumerate(ti.TARGET_FIELDS):
            base.choose(dlg._field_boxes[key], "BCDE"[n])
            self.assertEqual(self.targets(dlg), list(ti.TARGET_FIELDS[:n + 2]))
        dlg._field_boxes["tp3"].setCurrentIndex(0)   # the one after it is still chosen, so it stays, and so does its value
        self.assertEqual(self.targets(dlg), list(ti.TARGET_FIELDS))
        self.assertEqual(dlg._field_boxes["tp4"].currentData(), "E")
        dlg._field_boxes["tp4"].setCurrentIndex(0)
        self.assertEqual(self.targets(dlg), ["tp", "tp2", "tp3"])
        dlg.kind.setCurrentIndex(dlg.kind.findData(ti.KIND_FILLS))
        self.assertNotIn("stop", dlg._field_boxes)

    def test_tp2_without_tp_row_is_visible_and_used(self):
        dlg = self.mapping("SL,TP2,TP3", "25580,25640,25660")
        self.assertEqual(self.targets(dlg), list(ti.TARGET_FIELDS))
        dlg.to_preview.click()
        pump()
        self.assertEqual([cell(dlg, 0, c) for c in (C_STOP, C_TP, C_RISK, C_R)], ["25580", "25660 +1", "$40.00", "+0.50R"])
        self.assertEqual(self.tip(dlg, 0, C_TP), "Take profits: 25640 · 25660. The furthest from the entry is saved as the Take "
                                                 "profit; all are kept on the trade. From the “TP2” column, row 2, the “TP3” "
                                                 "column, row 2.")

    def test_a_stop_that_was_not_chosen_is_a_dash_not_no_stop(self):
        dlg = self.mapping("SL,TP", ",25640")
        dlg.to_preview.click()
        pump()
        self.assertEqual((cell(dlg, 0, C_STOP), self.tip(dlg, 0, C_STOP)),
                         ("No stop", "No stop loss in the “SL” column on row 2."))
        dlg.back.click()
        dlg._field_boxes["stop"].setCurrentIndex(0)
        dlg.to_preview.click()
        pump()
        self.assertEqual((cell(dlg, 0, C_STOP), cell(dlg, 0, C_TP)), ("—", "25640"))
        self.assertEqual(self.tip(dlg, 0, C_STOP),
                         "No Stop loss column was chosen for this file (Back to columns to choose one).")
        dlg.back.click()
        dlg._field_boxes["tp"].setCurrentIndex(0)
        dlg.to_preview.click()
        pump()
        self.assertEqual(dlg.protection.text(), "No stops or targets: no Stop loss or Take profit column was chosen for this "
                                                "file (Back to columns to choose them).")

    def test_deepcharts_never_shows_a_stop_or_target(self):
        dlg = self.open("deepcharts.csv", "deepcharts")
        for r in tick_rows(dlg):
            self.assertEqual([cell(dlg, r, c) for c in (C_STOP, C_TP, C_RISK, C_R)], ["—"] * 4)
        self.assertEqual(dlg.protection.text(), "No stops or targets: a DeepCharts Strategy Report has no stop-loss or "
                                                "take-profit columns, so they are left for you to type in.")


class Chooser(SltpCase):
    """run_import with several files; the window is the real one, its exec() replaced by keeping hold of it."""

    def setUp(self):
        super().setUp()
        self.windows: list[iv.ImportDialog] = []
        iv.ImportDialog.exec = lambda dlg: self.windows.append(dlg) or 0
        self.addCleanup(lambda: delattr(iv.ImportDialog, "exec"))

    def pick(self, *paths, source="tradovate"):
        BOX.reset()
        BOX.file = [str(p) for p in paths]
        self.assertIsNone(iv.run_import(None, self.db, source))

    def test_chooser_opens_in_downloads_and_allows_two_files(self):
        fills, orders = ms.OUT_SLTP / FILLS, ms.OUT_SLTP / BRACKETS
        for paths in ((fills, orders), (orders, fills)):
            self.pick(*paths)
            self.assertEqual([k for k, _ in BOX.calls], ["file"])
            self.assertEqual(BOX.of("file")[0], (
                None, "Import trades · choose the Tradovate file (hold Ctrl to pick Fills and Orders together)",
                str(iv.downloads_folder()), iv.FILE_FILTER))
            dlg = self.windows.pop()
            self.assertEqual((dlg.table.name, dlg.orders_table.name), (fills.name, orders.name))
            self.assertEqual((dlg.go.text(), dlg.add_orders.text()), ("Import 28 trades", "Use a different Orders file…"))
        self.pick(source="deepcharts")
        self.assertEqual(BOX.of("file")[0][1], "Import trades · choose the DeepCharts file")
        self.assertEqual(self.windows, [])
        self.assertIsNone(iv.run_import(None, self.db, "tradovate", [str(orders), str(fills)]))   # given, not picked
        self.assertEqual(self.windows.pop().orders_table.name, orders.name)

    def test_files_that_don_t_go_together_are_one_warning_and_no_window(self):
        orders, samples = ms.OUT_SLTP / BRACKETS, base.SAMPLES
        for paths, start in (
                ((orders, samples / "tradovate_performance.csv"),
                 f"{BRACKETS} + tradovate_performance.csv\n\nThe Orders report can only be combined with the Fills report."),
                ((orders, orders, orders), "Pick one file, or the Tradovate Fills report together with its Orders report. "
                                           "You picked 3 files."),
                # a file that can't be used at all is named by itself
                ((orders, samples / "tradovate_cash_history.csv"), "tradovate_cash_history.csv\n\nThis is Tradovate's Cash"),
                ((samples / "empty.csv", orders), "empty.csv\n\nThe file is empty")):
            with self.subTest(files=[p.name for p in paths]):
                self.pick(*paths)
                self.assertEqual([k for k, _ in BOX.calls], ["file", "warning"])
                self.assertEqual(BOX.text("warning")[:len(start)], start)
                self.assertEqual(self.windows, [])


class AfterTheImport(SltpCase):
    def said(self, dlg) -> list[str]:
        BOX.reset()
        dlg.go.click()
        pump()
        self.assertEqual(BOX.of("warning") + BOX.of("question"), [])
        return BOX.text("information").splitlines()

    def only(self, *keys: str) -> iv.ImportDialog:
        dlg = self.sltp()
        rows = self.rows_by_trade(dlg)
        dlg.select_all.click()
        for key in keys:
            tick_box(dlg, rows[key]).click()
        return dlg

    def test_after_import_message_counts(self):
        blank = " Strategy and notes are blank for you to add."
        self.assertEqual(self.said(self.sltp()), [
            "Imported 28 trades, tagged “Imported”.",
            f"Stop loss and risk were filled in on 16; 12 still need them: {TODO}{blank}"])
        self.assertEqual(ti.unfinished_count(self.db), 12, "the tick box lists exactly that many")

    def test_after_import_message_for_a_few_trades(self):
        blank = " Strategy and notes are blank for you to add."
        for keys, text in (
                (("B1",), "Stop loss and risk were filled in."),
                (("B2", "B3"), "Stop loss and risk were filled in on all 2."),
                (("B7", "B4"), f"Stop loss and risk were filled in on 1; 1 still needs them: {TODO}"),
                (("B8",), f"1 still needs a stop loss or risk: {TODO}"),        # a stop, but no risk
                (("B5", "B9"), f"2 still need a stop loss or risk: {TODO}")):
            with self.subTest(trades=keys):
                self.assertEqual(self.said(self.only(*keys))[1:], [text + blank])

    def test_after_import_message_when_nothing_was_found_is_as_before(self):
        before = ("Stop loss, take profit, risk, strategy and notes are blank. To find them, tick “Imported, missing "
                  "stop or risk” above the Journal list.")
        self.assertEqual(self.said(self.open("tradovate_fills.csv", "tradovate")),
                         ["Imported 9 trades, tagged “Imported”.", before])
        self.assertEqual(self.said(self.only("B23")), ["Imported 1 trade, tagged “Imported”.", before])


class FillIn(SltpCase):
    """The tick box that fills in trades already in the journal, its cells, the button and the result."""

    BOX_TEXT = ("Fill in what’s missing on {} already in your journal (stop loss, take profit, risk). Nothing already "
                "there is changed.")

    def setUp(self):
        super().setUp()
        pv = ti.preview(ti.read_table(ms.OUT_SLTP / FILLS), "tradovate_fills", self.db, pc_offset=base.PC_OFFSET)
        for c in pv.candidates[24:]:   # the last four aren't in the journal yet
            c.include = False
        self.assertEqual(len(ti.save(self.db, pv.candidates, {}, backup=False).trade_ids), 24)
        self.ids = [c.saved_id for c in pv.candidates]

    def edit(self, n: int, **values):
        t = self.db.trade(self.ids[n])
        for name, value in values.items():
            setattr(t, name, value)
        self.db.save_trade(t)

    def both(self, busy_id=None) -> iv.ImportDialog:
        dlg = iv.ImportDialog(self.db, ti.read_table(ms.OUT_SLTP / FILLS), "tradovate",
                              orders_table=ti.read_table(ms.OUT_SLTP / BRACKETS), busy_id=busy_id)
        dlg.setAttribute(Qt.WA_DontShowOnScreen)
        dlg.show()
        dlg.resize(1240, 780)
        pump()
        self.addCleanup(self._discard, dlg)
        return dlg

    def cells(self, dlg, row: int) -> list[str]:
        return [cell(dlg, row, c) for c in (C_STOP, C_TP, C_RISK, C_R)]

    def test_fill_in_tick_box_and_button_text(self):
        # B1 to B24 are in the journal, and the Orders file has a stop for 17 of them
        box_text = self.BOX_TEXT.replace("risk)", "risk, partials)")   # (it also says what closed the exits of two)
        dlg = self.both()
        self.assertEqual((dlg.fill_in.text(), dlg.fill_in.isChecked(), dlg.fill_in.isHidden()),
                         (box_text.format("17 trades"), True, False))
        self.assertEqual((dlg.go.text(), dlg.go.isEnabled()), ("Import 4 trades, fill in 17", True))
        self.assertTrue(dlg.left_alone.isHidden())
        dlg.fill_in.click()
        self.assertEqual(dlg.go.text(), "Import 4 trades")
        dlg.select_all.click()
        self.assertEqual((dlg.go.text(), dlg.go.isEnabled()), ("Import 0 trades", False))
        dlg.fill_in.click()
        self.assertEqual((dlg.go.text(), dlg.go.isEnabled()), ("Fill in 17 trades", True))
        tick_box(dlg, 0).click()   # imported a second time instead: then it isn't filled in
        self.assertEqual((dlg.go.text(), dlg.fill_in.text()),
                         ("Import 1 trade, fill in 16", box_text.format("16 trades")))

    def test_there_is_no_box_when_there_is_nothing_to_fill_in(self):
        for dlg in (self.open(ti.read_table(ms.OUT_SLTP / FILLS), "tradovate"), self.open("deepcharts.csv", "deepcharts")):
            self.assertTrue(dlg.fill_in.isHidden() and dlg.left_alone.isHidden())
            self.assertFalse(re.search("fill in", dlg.go.text(), re.I))

    def test_cells_show_what_the_trade_will_have(self):
        self.edit(0, stop_price=25590.0)
        self.edit(1, exit_outcome="sl")
        dlg = self.both()
        muted = QColor(style.MUTED).name()
        self.assertEqual(self.cells(dlg, 0), ["25590", "25640", "$40.00", "+4.00R"])
        self.assertEqual(dlg.rows.item(0, C_STOP).foreground().color().name(), muted)
        self.assertEqual(self.tip(dlg, 0, C_STOP), "Already in your journal: kept.")
        self.assertEqual(dlg.rows.item(0, C_TP).foreground().style(), Qt.NoBrush)
        self.assertEqual(self.tip(dlg, 0, C_RISK), "10 ÷ 0.25 = 40 ticks × $0.50 × 2 contracts.")
        self.assertEqual(self.tip(dlg, 0, C_STATUS), "Already in your journal: the trade of 8 Dec 2026, 12:00 am has "
                         "these exact fills. To fill in: take profit 25640, risk $40.00. Kept: your stop loss 25590 (the "
                         "orders show 25580).")
        self.assertEqual(cell(dlg, 0, C_STATUS), "Already in your journal")
        self.assertEqual(self.cells(dlg, 1), ["—"] * 4, "nothing is filled in on this one")
        self.assertEqual(dlg.left_alone.text(), "Not filled in on 8 Dec 2026, 1:00 am: the P/L is worked out from the "
                                                "Outcome (or the partial exits), and adding the stop or risk would "
                                                "change it.")
        dlg.fill_in.click()
        self.assertEqual(self.cells(dlg, 0), ["25590", "—", "—", "—"])
        dlg.fill_in.click()
        tick_box(dlg, 0).click()
        self.assertEqual(self.cells(dlg, 0), ["25580", "25640", "$80.00", "+2.00R"], "a second copy: as the file says")

    def test_ticking_the_last_trade_to_fill_in_does_not_move_the_list(self):
        for n in range(1, 24):   # only B1 is left to fill in, and B2 is left alone
            self.edit(n, stop_price=1.0, target_price=1.0, risk_amount=1.0,
                      exits=[TradeExit("runner", 1.0, 1.0, 1.0, True, "manual")])
            self.db.set_take_profits(self.ids[n], [1.0])
        self.edit(1, stop_price=None, exit_outcome="sl", exits=[])
        dlg = self.both()
        self.assertEqual(dlg.fill_in.text(), self.BOX_TEXT.format("1 trade"))
        self.assertFalse(dlg.left_alone.isHidden())
        top = dlg.rows.mapTo(dlg, QPoint(0, 0)).y()
        for row in (0, 1):
            tick_box(dlg, row).click()
            pump()
            self.assertEqual(dlg.rows.mapTo(dlg, QPoint(0, 0)).y(), top, "the rows moved away under the mouse")
        self.assertEqual((dlg.fill_in.isEnabled(), dlg.fill_in.text()), (False, self.BOX_TEXT.format("0 trades")))
        tick_box(dlg, 0).click()
        self.assertTrue(dlg.fill_in.isEnabled() and dlg.fill_in.isChecked())

    def test_counts_leave_out_what_the_journal_has(self):
        for n in range(24):
            self.edit(n, stop_price=1.0, target_price=1.0, risk_amount=1.0)
        # of the four new trades, B25 and B27 have no stop and B26 neither; B25 and B28 have a target to check
        self.assertEqual(self.both().protection.text(),
                         "Stop loss found for 18 of 28 trades  ·  take profit for 12  ·  3 to fill in by hand  ·  2 take "
                         "profits to check")
        self.edit(0, stop_price=None, exit_outcome="sl")   # left alone, so this one is yours to do
        self.assertIn("4 to fill in by hand", self.both().protection.text())

    def test_status_tooltip_follows_the_tick_boxes(self):
        dlg = self.both()
        flagged = "Already in your journal: the trade of 8 Dec 2026, 12:00 am has these exact fills."
        to_do = flagged + " To fill in: stop loss 25580, take profit 25640, risk $80.00."
        self.assertEqual(self.tip(dlg, 0, C_STATUS), to_do)
        dlg.fill_in.click()
        self.assertEqual(self.tip(dlg, 0, C_STATUS), flagged + " Not filled in: the box above the list is unticked.")
        dlg.fill_in.click()
        tick_box(dlg, 0).click()
        self.assertEqual(self.tip(dlg, 0, C_STATUS), flagged)
        tick_box(dlg, 0).click()
        self.assertEqual(self.tip(dlg, 0, C_STATUS), to_do)

    def test_update_only_run(self):
        self.edit(0, stop_price=25590.0)
        self.edit(1, exit_outcome="sl")
        dlg = self.both(busy_id=self.ids[2])
        dlg.select_all.click()
        self.assertEqual(dlg.go.text(), "Fill in 15 trades")
        copies, remembered = base.safety_copies(), self.db.setting(ti.ACCOUNTS_SETTING)
        dlg.go.click()
        pump()
        self.assertEqual([k for k, _ in BOX.calls], ["information"])
        lines = BOX.text("information").splitlines()
        self.assertEqual(lines[0], "Filled in on 15 trades already in your journal: stop loss on 14, take profit on 9, "
                                   "risk on 13. 2 of them still need a stop loss or risk.")
        self.assertEqual(lines[1:3], ["", "Not filled in:"])
        self.assertEqual(lines[3], "•  8 Dec 2026, 1:00 am: the P/L is worked out from the Outcome (or the partial "
                                   "exits), and adding the stop or risk would change it.")
        self.assertEqual(lines[4], "•  8 Dec 2026, 2:00 am: open in the editor with unsaved changes: not touched. Save "
                                   "or discard it, then import the Orders file again.")
        self.assertEqual(lines[5:], [   # B4, B5, B6, then B16, B18 and B19, then B23: a few words that need no hovering
            "•  8 Dec 2026, 3:00 am: the stop was moved, so the planned one isn’t known.",
            "•  8 Dec 2026, 4:00 am: it had stops at different prices, so the planned one isn’t known.",
            "•  8 Dec 2026, 5:00 am: a trailing stop, so the planned one isn’t known.",
            "•  9 Dec 2026, 5:00 am · 10 Dec 2026, 12:00 am · 10 Dec 2026, 12:05 am: it isn’t certain which stop order, if "
            "any, was this trade’s.",
            "•  10 Dec 2026, 2:09 am: no stop order that can be used in the Orders file."])
        self.assertEqual((dlg.saved.trade_ids, len(dlg.saved.updated_ids)), ([], 15))
        self.assertEqual(len(base.safety_copies() - copies), 1)
        self.assertEqual(self.db.setting(ti.ACCOUNTS_SETTING), remembered)
        self.assertEqual(dlg.result(), iv.QDialog.Accepted)
        self.assertEqual(len(self.db.trades()), 24)
        t = self.db.trade(self.ids[0])
        self.assertEqual((t.stop_price, t.target_price, t.risk_amount, t.pnl), (25590.0, 25640.0, 40.0, 160.0))

    def test_import_and_fill_in_together_and_one_changed_meanwhile(self):
        dlg = self.both()
        self.edit(0, stop_price=25585.0)   # while the window is open
        dlg.go.click()
        pump()
        lines = BOX.text("warning").splitlines()
        self.assertEqual(lines[0], "Imported 4 trades, tagged “Imported”.")
        self.assertTrue(lines[2].startswith("Filled in on 16 trades already in your journal: stop loss on 16,"), lines[2])
        self.assertIn("•  8 Dec 2026, 12:00 am: changed while this window was open: not touched.", lines)
        self.assertEqual((len(dlg.saved.trade_ids), len(dlg.saved.updated_ids)), (4, 16))
        self.assertEqual(self.db.trade(self.ids[0]).stop_price, 25585.0)
        self.assertIsNone(self.db.trade(self.ids[0]).risk_amount)


class EditorCaption(DialogCase):
    """The line under Take profit on the trade screen."""

    def editor(self, target: float | None, found: list[float]) -> journal_view.TradeEditor:
        self.id = self.db.save_trade(Trade(
            account_id=self.db.accounts()[0].id, symbol="MNQ", trade_date="2026-11-10", trade_time="01:35",
            strategy="Reversal", outcome="win", amount=122.0, entry_price=25600.0, stop_price=25580.0, target_price=target))
        self.db.set_take_profits(self.id, found)
        ed = journal_view.TradeEditor(self.db)
        ed.setAttribute(Qt.WA_DontShowOnScreen)
        ed.resize(1300, 1500)
        ed.show()
        self.addCleanup(self._discard, ed)
        ed.load(self.db.trade(self.id))
        pump()
        return ed

    def caption(self, ed) -> str | None:
        note = ed.take_profits_note
        return note.text().replace("\u00a0", " ") if note.isVisible() else None

    def test_editor_caption_hidden_for_one_target_shown_for_empty_box(self):
        ed = self.editor(25630.5, [25630.5])
        self.assertIsNone(self.caption(ed))
        tops = [b.mapTo(ed, QPoint(0, 0)).y() for b in (ed.entry, ed.stop, ed.target, ed.rr)]
        self.assertEqual(len(set(tops)), 1)
        empty = self.editor(None, [25630.5])
        self.assertEqual(self.caption(empty), "TP orders in the file: 25630.5")
        self.assertEqual([b.mapTo(empty, QPoint(0, 0)).y() for b in (empty.entry, empty.stop, empty.target, empty.rr)],
                         tops, "the caption moved the boxes of its row")
        several = self.editor(25630.5, [25630.5, 25650.0, 25700.0])
        self.assertEqual(self.caption(several), "TP orders in the file: 25630.5 · 25650 · 25700")
        several.load(Trade())
        self.assertIsNone(self.caption(several), "a new trade shows the last trade's list")
        self.assertIsNone(self.caption(self.editor(25630.5, [])))
        self.assertIsNone(self.caption(self.editor(None, [])))

    def test_editor_caption_follows_the_take_profit_box(self):
        ed = self.editor(25630.5, [25630.5])
        self.assertFalse(ed.dirty)
        for typed, shown in (("25640", True), ("25630.50", False), ("", True), ("25630.5", False)):
            ed.target.setText(typed)
            self.assertEqual(self.caption(ed), "TP orders in the file: 25630.5" if shown else None, typed)

    def test_editor_save_keeps_take_profits(self):
        ed = self.editor(25630.5, [25630.5, 25650.0])
        ed.target.setText("25640")
        self.assertEqual(ed.collect().take_profits, [25630.5, 25650.0])
        self.assertTrue(ed.save(), BOX.calls)
        t = self.db.trade(self.id)
        self.assertEqual((t.target_price, t.take_profits), (25640.0, [25630.5, 25650.0]))
        self.assertEqual(self.caption(ed), "TP orders in the file: 25630.5 · 25650")


if __name__ == "__main__":
    unittest.main()
