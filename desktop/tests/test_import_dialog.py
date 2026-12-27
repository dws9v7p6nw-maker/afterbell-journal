"""The Qt layer of the CSV import, driven without showing anything on screen:

  ImportDialog   (import_view.py)  the preview, the tick boxes, Import / Cancel, the Generic CSV mapping step
  run_import     (import_view.py)  files that can't be imported: one warning, no window
  JournalView / MainWindow         the Import button and its menu, File > Import, the list after an import,
                                   the "Imported, missing stop or risk (N)" filter, manual entry afterwards

Nothing here touches the live journal: the data folder is a fresh temp folder (set before any app module is
imported), every database is a new file inside it, message boxes and the file chooser are stubs that record what they were asked, and
exec() is never called on a real dialog, menu or application.

Run:  python -I -B -X utf8 -m unittest discover -s tests -p "test_import_dialog.py" -v
"""
from __future__ import annotations

import atexit
import itertools
import os
import re
import shutil
import sys
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

CODE = Path(__file__).resolve().parents[1]
TESTS = CODE / "tests"
SAMPLES = TESTS / "samples"

# ---- the environment, BEFORE any app module is imported -----------------------------------------------------
_TEMP_ROOT = Path(tempfile.gettempdir()).resolve()
if "config" in sys.modules:
    # Another test file in the same run imported the app first, so the data folder is already decided. That is
    # only acceptable when it is a throwaway folder; this file then keeps to its own sub-folder of the temp dir.
    _DATA = Path(sys.modules["config"].DATA_DIR).resolve()
    if _TEMP_ROOT not in _DATA.parents:
        raise RuntimeError(f"refusing to run: the journal's data folder is {_DATA}, not a temp folder")
    WORK = Path(tempfile.mkdtemp(prefix="tj-import-dialog-")).resolve()
    _OWN_DATA_DIR = False
else:
    WORK = Path(tempfile.mkdtemp(prefix="tj-import-dialog-")).resolve()
    os.environ["AFTERBELL_JOURNAL_DIR"] = str(WORK)
    _OWN_DATA_DIR = True
atexit.register(shutil.rmtree, str(WORK), True)

for _p in (str(TESTS), str(CODE)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import config  # noqa: E402
import trader  # noqa: E402, F401

_DATA = Path(config.DATA_DIR).resolve()
if _OWN_DATA_DIR:
    assert _DATA == WORK or WORK in _DATA.parents, f"config.DATA_DIR is {_DATA}, expected inside {WORK}"
assert _TEMP_ROOT in _DATA.parents, f"config.DATA_DIR is {_DATA}: not a temp folder, refusing to run"
_DATA.mkdir(parents=True, exist_ok=True)   # (a temp folder: another test file may have removed it already)

from PySide6.QtCore import QDate, QPoint, QRect, Qt  # noqa: E402
from PySide6.QtGui import QAction, QColor, QFont, QGuiApplication, QPixmap, QShortcut  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog, QFileDialog, QLabel, QMenu, QMessageBox,
    QPushButton,
)

APP = QApplication.instance() or QApplication(["test_import_dialog"])   # the one QApplication of this module
APP.setFont(QFont("Segoe UI", 10))

import chart_link  # noqa: E402
import fill_review_view  # noqa: E402
import style  # noqa: E402

style.apply_theme(APP)

import import_view  # noqa: E402
import main as tj_main  # noqa: E402
import trade_import as ti  # noqa: E402
from db import Database, Trade  # noqa: E402
from import_view import (  # noqa: E402
    C_DATE, C_ENTRY, C_EXIT, C_PNL, C_SIDE, C_SIZE, C_STATUS, C_SYMBOL, C_TICK, C_TIME, ImportDialog, run_import,
)
from make_samples import A1, A2, EXPECTED, PC_OFFSET  # noqa: E402
from widgets import ElidedLabel  # noqa: E402

FOLDER_SETTING = "import_last_folder"   # what the import used to remember for the file chooser: never written now


# The trades of the samples in the order the preview must list them (by entry time).
ORDERED = sorted(EXPECTED, key=lambda k: (EXPECTED[k]["date"], EXPECTED[k]["time"]))
ONE_ACCOUNT = [k for k in ORDERED if EXPECTED[k]["account"] == A1]   # files without an Account column


# ---- stubs --------------------------------------------------------------------------------------------------

class Recorder:
    """Stands in for QMessageBox.information / warning / question and QFileDialog.getOpenFileName(s)."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.calls: list[tuple[str, tuple]] = []
        self.answer = QMessageBox.No       # what question() returns
        self.file = ""                     # what the file chooser returns (a list: several files)
        self.charts: list[str] = []        # URLs "View on chart" would have opened

    def of(self, kind: str) -> list[tuple]:
        return [args for k, args in self.calls if k == kind]

    def text(self, kind: str) -> str:
        """The message of the only box of this kind (args are parent, title, text, ...)."""
        boxes = self.of(kind)
        assert len(boxes) == 1, f"expected one {kind} box, got {len(boxes)}: {self.calls}"
        return str(boxes[0][2])


BOX = Recorder()
_originals: list[tuple[object, str, object]] = []


def _patch(owner, name: str, value):
    _originals.append((owner, name, owner.__dict__[name] if isinstance(owner, type) else getattr(owner, name)))
    setattr(owner, name, value)


def setUpModule():
    def box(kind, result):
        def call(*args, **_kwargs):
            BOX.calls.append((kind, args))
            return result() if callable(result) else result
        return staticmethod(call)

    _patch(QMessageBox, "information", box("information", QMessageBox.Ok))
    _patch(QMessageBox, "warning", box("warning", QMessageBox.Ok))
    _patch(QMessageBox, "critical", box("critical", QMessageBox.Ok))
    _patch(QMessageBox, "question", box("question", lambda: BOX.answer))
    _patch(QFileDialog, "getOpenFileName", box("file", lambda: (BOX.file, "")))
    _patch(QFileDialog, "getOpenFileNames", box("file", lambda: (
        BOX.file if isinstance(BOX.file, list) else [BOX.file] if BOX.file else [], "")))
    _patch(chart_link, "open_chart", lambda url, parent=None: BOX.charts.append(url))
    # Tradovate's local-time reports are read on "this PC's clock": always Sydney daylight time here
    _patch(ti, "pc_offset_minutes", lambda moment=None: PC_OFFSET)


def tearDownModule():
    pump()
    while _originals:
        owner, name, value = _originals.pop()
        setattr(owner, name, value)


# ---- helpers ------------------------------------------------------------------------------------------------

def pump(times: int = 4):
    for _ in range(times):
        APP.processEvents()


_db_numbers = itertools.count(1)


def new_db() -> Database:
    """A fresh, empty journal in its own file (never the default path)."""
    return Database(WORK / f"journal-{next(_db_numbers)}.db")


def snapshot(db: Database) -> dict:
    """Every row of every table."""
    out = {}
    names = [r[0] for r in db.conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    for name in names:
        out[name] = sorted((tuple(r) for r in db.conn.execute(f'SELECT * FROM "{name}"')), key=repr)
    return out


def safety_copies() -> set[str]:
    folder = Path(config.DATA_DIR) / "backups"
    return {p.name for p in folder.glob("before-import-*")} if folder.is_dir() else set()


def clock12(hhmm: str) -> str:
    """'01:35' -> '1:35 am', the way the journal writes a time everywhere."""
    h, m = map(int, hhmm.split(":"))
    return f"{h % 12 or 12}:{m:02d} {'am' if h < 12 else 'pm'}"


def day_text(iso: str) -> str:
    d = date.fromisoformat(iso)
    return f"{d.day} {('Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec')[d.month - 1]} {d.year}"


def number(text: str) -> float:
    """'25,700.4167' / '+$122.00' / '−$126.00' / 'BE' -> float."""
    t = text.strip()
    if t.upper() == "BE":
        return 0.0
    negative = t.startswith(("−", "-"))
    return float(t.lstrip("+−-").replace("$", "").replace(",", "")) * (-1 if negative else 1)


def squash(text: str) -> str:
    return " ".join(str(text).split())


def cell(dlg: ImportDialog, row: int, col: int) -> str:
    item = dlg.rows.item(row, col)
    return item.text() if item is not None else ""


def tick_box(dlg: ImportDialog, row: int) -> QCheckBox | None:
    holder = dlg.rows.cellWidget(row, C_TICK)
    return holder.findChild(QCheckBox) if holder is not None else None


def tick_rows(dlg: ImportDialog) -> list[int]:
    return [r for r in range(dlg.rows.rowCount()) if tick_box(dlg, r) is not None]


def ticked(dlg: ImportDialog) -> list[int]:
    return [r for r in tick_rows(dlg) if tick_box(dlg, r).isChecked()]


def account_rows(dlg: ImportDialog) -> list[tuple[str, QComboBox]]:
    """(label text, the account box) for each "save to account" row on the preview."""
    out = []
    grid = dlg.options   # the time zone on row 0, then one row per account, in the file's order
    boxes = list(dlg._account_boxes.values())
    for r in range(grid.rowCount()):
        label, box = grid.itemAtPosition(r, 0), grid.itemAtPosition(r, 1)
        if label is not None and box is not None and box.widget() in boxes:
            name = label.widget()
            out.append((name.full_text() if hasattr(name, "full_text") else name.text(), box.widget()))
    assert len(out) == len(boxes), f"{len(boxes)} account boxes, but {len(out)} of them are on the form"
    return out


def candidate_at(dlg: ImportDialog, row: int) -> ti.Candidate:
    """The trade behind a row that has a tick box."""
    box = tick_box(dlg, row)
    return next(c for tick, c in dlg._ticks if tick is box)


def journal_label(db: Database, trade_id: int) -> str:
    """How a flag names a journal trade: '1 Dec 2026, 1:35 am'."""
    t = db.trade(trade_id)
    return f"{day_text(t.trade_date)}, {clock12(t.trade_time)}"


def notes_on(page) -> str:
    """The notes showing on a page of the dialog: the amber warnings, the routine remarks under them (the preview's
    `notes` line) and the note on the mapping page saying how the file was read."""
    dlg = page.window()
    shown = []
    for w in page.findChildren(QLabel):
        if w.isHidden() or not w.text():
            continue
        if (w.objectName() == "overrideMark" or w is getattr(dlg, "notes", None)
                or (getattr(dlg, "fallback_note", "") and w.text() == dlg.fallback_note)):
            shown.append(w.text())
    return " | ".join(shown)


def field_box(dlg: ImportDialog, key: str) -> QComboBox:
    return dlg._field_boxes[key]


def choose(box: QComboBox, header: str):
    i = box.findText(header)
    assert i >= 0, f"no column {header!r} in {[box.itemText(n) for n in range(box.count())]}"
    box.setCurrentIndex(i)


def by_key(db: Database) -> dict[str, Trade]:
    """The journal's trades under the sample's names (T1...), matched on date, entry time and size."""
    out = {}
    for t in db.trades():
        for key, e in EXPECTED.items():
            if (t.trade_date, t.trade_time, t.contracts) == (e["date"], e["time"], e["contracts"]):
                out[key] = t
    return out


def import_tag(db: Database) -> int | None:
    row = db.conn.execute("SELECT id FROM tags WHERE name = 'Imported'").fetchone()
    return row[0] if row else None


class DialogCase(unittest.TestCase):
    def setUp(self):
        BOX.reset()
        self.db = new_db()
        self.addCleanup(self.db.close)

    def open(self, file, source: str, db: Database | None = None) -> ImportDialog:
        """`file`: the name of a sample, or a trade_import.Table made in the test."""
        table = file if isinstance(file, ti.Table) else ti.read_table(SAMPLES / file)
        dlg = ImportDialog(db or self.db, table, source)
        dlg.setAttribute(Qt.WA_DontShowOnScreen)
        dlg.show()
        pump()
        self.addCleanup(self._discard, dlg)
        return dlg

    @staticmethod
    def _discard(dlg):
        dlg.hide()
        dlg.deleteLater()
        pump(2)

    def import_file(self, file: str, source: str) -> ti.Saved:
        """Opens the file and presses Import with everything as it arrives."""
        dlg = self.open(file, source)
        dlg.go.click()
        pump()
        self.assertIsNotNone(dlg.saved, f"importing {file} saved nothing: {BOX.calls}")
        BOX.reset()
        return dlg.saved

    def assert_row(self, dlg: ImportDialog, row: int, key: str, symbol: str | None = None):
        e = EXPECTED[key]
        self.assertIn(day_text(e["date"]), cell(dlg, row, C_DATE), f"{key}: date")
        times = cell(dlg, row, C_TIME)
        self.assertIn(clock12(e["time"]), times, f"{key}: entry time")
        self.assertIn(clock12(e["exit_time"]), times, f"{key}: exit time")
        self.assertLess(times.index(clock12(e["time"])), times.rindex(clock12(e["exit_time"])), f"{key}: {times}")
        self.assertEqual(cell(dlg, row, C_SYMBOL), symbol or e["symbol"], f"{key}: symbol")
        self.assertEqual(cell(dlg, row, C_SIDE).lower(), e["direction"], f"{key}: direction")
        self.assertEqual(number(cell(dlg, row, C_SIZE)), e["contracts"], f"{key}: contracts")
        self.assertAlmostEqual(number(cell(dlg, row, C_ENTRY)), e["entry"], delta=0.001, msg=f"{key}: entry")
        self.assertAlmostEqual(number(cell(dlg, row, C_EXIT)), e["exit"], delta=0.001, msg=f"{key}: exit")
        self.assertAlmostEqual(number(cell(dlg, row, C_PNL)), e["pnl"], delta=0.005, msg=f"{key}: P/L")


# ==== the preview ============================================================================================

class TradovatePreview(DialogCase):
    def test_fills_report_opens_straight_on_the_preview(self):
        dlg = self.open("tradovate_fills.csv", "tradovate")
        self.assertIs(dlg.stack.currentWidget(), dlg.preview_page)
        self.assertIsNone(dlg.map_page, "a Tradovate file needs no column mapping")
        self.assertTrue(dlg.back.isHidden(), "no mapping step, so nothing to go back to")
        self.assertIn("Tradovate", dlg.windowTitle())
        self.assertEqual(dlg.go.text(), "Import 9 trades")
        self.assertTrue(dlg.go.isEnabled())
        self.assertEqual(BOX.calls, [], "opening the preview asks nothing")
        self.assertIsNone(dlg.saved)

    def test_summary_line(self):
        dlg = self.open("tradovate_fills.csv", "tradovate")
        text = squash(dlg.summary.text())
        # 9 closed trades, none in the journal yet, the MGCG7 buy left open, and two rows that can't be read
        # (the fill with no quantity and the row cut short)
        self.assertIn("9 trades", text)
        self.assertIn("9 new", text)
        self.assertIn("1 still open", text)
        self.assertIn("2 rows", text)
        self.assertNotIn("duplicate", text.lower())
        self.assertNotIn("already", text.lower())
        self.assertIn("tradovate_fills.csv", dlg.file_line.text())

    def test_every_trade_is_listed_as_the_spec_says(self):
        dlg = self.open("tradovate_fills.csv", "tradovate")
        rows = tick_rows(dlg)
        self.assertEqual(len(rows), 9)
        self.assertEqual(rows, list(range(9)), "the trades come first, in time order")
        for row, key in zip(rows, ORDERED):
            self.assert_row(dlg, row, key)
            self.assertEqual(cell(dlg, row, C_STATUS), "New")
            self.assertTrue(tick_box(dlg, row).isChecked(), f"{key} is new, so it arrives ticked")
        t6 = ORDERED.index("T6")   # 11:50 pm to 12:20 am: the exit is on the next day
        self.assertIn("+1 day", cell(dlg, t6, C_TIME))
        for row, key in zip(rows, ORDERED):
            if key != "T6":
                self.assertNotIn("day", cell(dlg, row, C_TIME), key)

    def test_open_and_unreadable_rows_have_no_tick_box(self):
        dlg = self.open("tradovate_fills.csv", "tradovate")
        self.assertEqual(dlg.rows.rowCount(), 12, "9 trades + 1 still open + 2 unreadable rows")
        loose = [r for r in range(dlg.rows.rowCount()) if tick_box(dlg, r) is None]
        self.assertEqual(len(loose), 3)
        open_row = [r for r in loose if "open" in cell(dlg, r, C_STATUS).lower()]
        self.assertEqual(len(open_row), 1, [cell(dlg, r, C_STATUS) for r in loose])
        self.assertEqual(cell(dlg, open_row[0], C_SYMBOL), "MGCG7")
        self.assertEqual(cell(dlg, open_row[0], C_SIDE).lower(), "long")
        self.assertIn(day_text("2026-12-04"), cell(dlg, open_row[0], C_DATE))   # 01:00 UTC = 12:00 pm Sydney
        self.assertIn("12:00 pm", cell(dlg, open_row[0], C_TIME))
        bad = [r for r in loose if r not in open_row]
        said = {cell(dlg, r, C_DATE): cell(dlg, r, C_TIME) for r in bad}
        # line 1 is the header, then 22 fills + the empty row + the inactive fill = line 25; the two bad rows follow
        self.assertEqual(set(said), {"Row 26", "Row 27"})
        self.assertIn("quantity", said["Row 26"])
        self.assertIn("column", said["Row 27"])
        for r in bad:
            self.assertIn("not imported", cell(dlg, r, C_STATUS).lower())
        # none of the three can be imported, whatever is pressed
        dlg.select_all.click()
        dlg.select_all.click()
        self.assertEqual(dlg.go.text(), "Import 9 trades")

    def test_zone_box_is_fixed_for_fills_and_a_choice_for_orders(self):
        fills = self.open("tradovate_fills.csv", "tradovate")
        self.assertFalse(fills.zone_box.isEnabled(), "the Fills report states UTC itself: nothing to choose")
        self.assertEqual(fills.zone_box.count(), 1)
        self.assertIn("UTC", fills.zone_box.currentText())
        self.assertIn("Sydney", fills.zone_note.text(), "the preview says which zone the shown times are in")

        orders = self.open("tradovate_orders.csv", "tradovate")
        self.assertTrue(orders.zone_box.isEnabled(), "the Orders report has local times: the zone can be corrected")
        self.assertGreater(orders.zone_box.count(), 1)
        self.assertIn("11:00", orders.zone_box.currentText(), "this PC's offset (+11:00), as detected")
        self.assertEqual(orders.zone_box.currentIndex(), 0)
        self.assertIn("Sydney", orders.zone_note.text())
        self.assertEqual(orders.go.text(), "Import 9 trades")
        for row, key in zip(tick_rows(orders), ORDERED):
            self.assert_row(orders, row, key)

    def test_orders_report_says_what_it_left_out(self):
        dlg = self.open("tradovate_orders.csv", "tradovate")
        self.assertIn("1 order", squash(dlg.notes.text()), "the cancelled stop order is mentioned")
        self.assertIn("never filled", squash(dlg.notes.text()))
        self.assertFalse(dlg.notes.isHidden())
        bad = [r for r in range(dlg.rows.rowCount()) if cell(dlg, r, C_DATE).startswith("Row ")]
        self.assertEqual(len(bad), 1, "the order whose side is 'Hold'")
        self.assertEqual(cell(dlg, bad[0], C_DATE), "Row 25")   # header + 22 orders + the cancelled one, then this
        self.assertIn("Buy or Sell", cell(dlg, bad[0], C_TIME))

    def test_one_account_row_per_account_in_the_file(self):
        dlg = self.open("tradovate_fills.csv", "tradovate")
        rows = account_rows(dlg)
        self.assertEqual(len(rows), 2)
        self.assertIn(A1, rows[0][0])
        self.assertIn(A2, rows[1][0])
        journal_accounts = [a.id for a in self.db.accounts()]
        self.assertEqual(len(journal_accounts), 2)
        for _label, box in rows:
            self.assertEqual([box.itemData(i) for i in range(box.count())], journal_accounts)
            self.assertEqual(box.currentData(), self.db.sticky_account_id())

        one = self.open("tradovate_performance.csv", "tradovate")   # no Account column
        self.assertEqual(len(account_rows(one)), 1)
        self.assertNotIn(A1, account_rows(one)[0][0])
        self.assertEqual(one.go.text(), "Import 8 trades")
        for row, key in zip(tick_rows(one), ONE_ACCOUNT):
            self.assert_row(one, row, key)

    def test_position_history_report(self):
        dlg = self.open("tradovate_position_history.csv", "tradovate")
        self.assertEqual(dlg.go.text(), "Import 9 trades")
        self.assertEqual(len(account_rows(dlg)), 2)
        for row, key in zip(tick_rows(dlg), ORDERED):
            self.assert_row(dlg, row, key)

    def test_unticking_a_row_changes_the_count(self):
        dlg = self.open("tradovate_fills.csv", "tradovate")
        tick_box(dlg, 2).click()
        self.assertEqual(dlg.go.text(), "Import 8 trades")
        tick_box(dlg, 5).click()
        self.assertEqual(dlg.go.text(), "Import 7 trades")
        tick_box(dlg, 2).click()
        self.assertEqual(dlg.go.text(), "Import 8 trades")
        for r in tick_rows(dlg):
            if tick_box(dlg, r).isChecked():
                tick_box(dlg, r).click()
        self.assertEqual(dlg.go.text(), "Import 0 trades")
        self.assertFalse(dlg.go.isEnabled(), "nothing ticked: nothing to import")
        tick_box(dlg, 0).click()
        self.assertEqual(dlg.go.text(), "Import 1 trade")
        self.assertTrue(dlg.go.isEnabled())

    def test_select_all_none_and_the_partial_state(self):
        dlg = self.open("tradovate_fills.csv", "tradovate")
        box = dlg.select_all
        self.assertFalse(box.isTristate(), "Select all is ticked or not: there is no 'partly' state")
        self.assertEqual(box.checkState(), Qt.Checked, "everything arrives ticked")
        self.assertIn("9 of 9", box.text())
        box.click()                                             # all -> none
        self.assertEqual(ticked(dlg), [])
        self.assertEqual(box.checkState(), Qt.Unchecked)
        self.assertEqual(dlg.go.text(), "Import 0 trades")
        self.assertFalse(dlg.go.isEnabled())
        box.click()                                             # none -> all
        self.assertEqual(ticked(dlg), tick_rows(dlg))
        self.assertEqual(box.checkState(), Qt.Checked)
        self.assertEqual(dlg.go.text(), "Import 9 trades")
        tick_box(dlg, 3).click()                                # one off: no longer "all"
        self.assertEqual(box.checkState(), Qt.Unchecked)
        self.assertIn("8 of 9", box.text(), "the label says how many are ticked")
        box.click()                                             # some -> all
        self.assertEqual(ticked(dlg), tick_rows(dlg))
        self.assertEqual(box.checkState(), Qt.Checked)
        self.assertEqual(dlg.go.text(), "Import 9 trades")
        box.click()                                             # all -> none again
        self.assertEqual(ticked(dlg), [])
        tick_box(dlg, 0).click()                                # one on: still not "all"
        self.assertEqual(box.checkState(), Qt.Unchecked)
        self.assertIn("1 of 9", box.text())
        self.assertEqual(dlg.go.text(), "Import 1 trade")
        tick_box(dlg, 0).click()
        self.assertEqual(box.checkState(), Qt.Unchecked)
        self.assertEqual(dlg.go.text(), "Import 0 trades")
        for r in tick_rows(dlg)[:-1]:                           # ticking every row one by one makes it "all"
            tick_box(dlg, r).click()
        self.assertEqual(box.checkState(), Qt.Unchecked)
        tick_box(dlg, tick_rows(dlg)[-1]).click()
        self.assertEqual(box.checkState(), Qt.Checked)

    def test_changing_the_zone_shifts_the_shown_times(self):
        dlg = self.open("tradovate_orders.csv", "tradovate")
        self.assertIn("1:35 am", cell(dlg, 0, C_TIME))          # T1 as written: 01:35 on a Sydney clock
        self.assertIn(day_text("2026-12-01"), cell(dlg, 0, C_DATE))
        utc = next(i for i in range(dlg.zone_box.count()) if dlg.zone_box.itemText(i).strip() == "UTC")
        dlg.zone_box.setCurrentIndex(utc)
        pump()
        # the same 01:35, read as UTC, is 12:35 pm in Sydney (UTC+11 in December)
        self.assertIn("12:35 pm", cell(dlg, 0, C_TIME))
        self.assertIn("12:52 pm", cell(dlg, 0, C_TIME))
        self.assertIn(day_text("2026-12-01"), cell(dlg, 0, C_DATE))
        self.assertEqual(dlg.zone_box.currentText().strip(), "UTC", "the box keeps showing what was chosen")
        self.assertTrue(dlg.zone_box.isEnabled())
        self.assertEqual(dlg.go.text(), "Import 9 trades")
        t6 = ORDERED.index("T6")   # written 23:50 -> 10:50 am the next day, exit 11:20 am: no longer over midnight
        self.assertIn("10:50 am", cell(dlg, t6, C_TIME))
        self.assertIn(day_text("2026-12-03"), cell(dlg, t6, C_DATE))
        self.assertNotIn("day", cell(dlg, t6, C_TIME))
        ny = next(i for i in range(dlg.zone_box.count()) if "New York" in dlg.zone_box.itemText(i))
        dlg.zone_box.setCurrentIndex(ny)
        pump()
        # 01:35 in New York (UTC-5 in December) = 06:35 UTC = 5:35 pm in Sydney
        self.assertIn("5:35 pm", cell(dlg, 0, C_TIME))
        back = next(i for i in range(dlg.zone_box.count()) if "11:00" in dlg.zone_box.itemText(i))
        dlg.zone_box.setCurrentIndex(back)
        pump()
        for row, key in zip(tick_rows(dlg), ORDERED):
            self.assert_row(dlg, row, key)
        self.assertEqual(snapshot(self.db)["trades"], [], "choosing a zone saves nothing")

    def test_the_chosen_zone_is_what_gets_saved(self):
        dlg = self.open("tradovate_orders.csv", "tradovate")
        utc = next(i for i in range(dlg.zone_box.count()) if dlg.zone_box.itemText(i).strip() == "UTC")
        dlg.zone_box.setCurrentIndex(utc)
        pump()
        dlg.go.click()
        pump()
        times = sorted((t.trade_date, t.trade_time) for t in self.db.trades())
        self.assertEqual(len(times), 9)
        self.assertEqual(times[0], ("2026-12-01", "12:35"))     # T1: 01:35 UTC -> 12:35 Sydney


class DuplicatesInThePreview(DialogCase):
    def test_duplicates_arrive_flagged_and_unticked(self):
        first = self.import_file("tradovate_fills_first_two_days.csv", "tradovate")   # T1, T9, T2, T3
        self.assertEqual(len(first.trade_ids), 4)
        dlg = self.open("tradovate_fills.csv", "tradovate")
        self.assertEqual(len(tick_rows(dlg)), 9)
        flagged = [r for r in tick_rows(dlg) if "New" != cell(dlg, r, C_STATUS)]
        self.assertEqual([ORDERED[r] for r in flagged], ["T1", "T9", "T2", "T3"])
        for r in tick_rows(dlg):
            self.assertEqual(tick_box(dlg, r).isChecked(), r not in flagged, ORDERED[r])
        for r in flagged:
            self.assertEqual(cell(dlg, r, C_STATUS), "Already in your journal")
            self.assertTrue(dlg.rows.item(r, C_STATUS).toolTip(), "the reason is there when the mouse rests on it")
            self.assertNotIn("#", cell(dlg, r, C_STATUS) + dlg.rows.item(r, C_STATUS).toolTip(),
                             "journal trade numbers are shown nowhere else, so a flag doesn't use them")
        ids = {candidate_at(dlg, r).duplicate_of for r in flagged}
        self.assertEqual(ids, set(first.trade_ids), "each one is matched to a different journal trade of the first file")
        for r in flagged:   # and the reason names that trade by its date and time
            self.assertIn(journal_label(self.db, candidate_at(dlg, r).duplicate_of),
                          dlg.rows.item(r, C_STATUS).toolTip(), ORDERED[r])
        self.assertEqual(dlg.go.text(), "Import 5 trades")
        self.assertEqual(dlg.select_all.checkState(), Qt.Checked, "every new trade is ticked; duplicates don't count")
        self.assertIn("5 of 9", dlg.select_all.text())
        summary = squash(dlg.summary.text())
        self.assertIn("5 new", summary)
        self.assertIn("4 already in your journal", summary)

    def test_the_same_file_twice_flags_everything(self):
        self.assertEqual(len(self.import_file("tradovate_fills.csv", "tradovate").trade_ids), 9)
        before = snapshot(self.db)
        dlg = self.open("tradovate_fills.csv", "tradovate")
        self.assertEqual(ticked(dlg), [])
        self.assertEqual(len(tick_rows(dlg)), 9)
        for r in tick_rows(dlg):
            self.assertIn("already", cell(dlg, r, C_STATUS).lower(), ORDERED[r])
        self.assertEqual(dlg.go.text(), "Import 0 trades")
        self.assertFalse(dlg.go.isEnabled())
        self.assertEqual(dlg.select_all.checkState(), Qt.Unchecked)
        self.assertIn("0 new", squash(dlg.summary.text()))
        self.assertIn("9 already in your journal", squash(dlg.summary.text()))
        dlg.go.click()   # disabled: nothing happens
        pump()
        self.assertEqual(BOX.calls, [])
        self.assertEqual(snapshot(self.db), before)

    def test_every_report_of_the_same_trades_is_flagged_after_the_fills_report(self):
        self.import_file("tradovate_fills.csv", "tradovate")
        for file, count in (("tradovate_orders.csv", 9), ("tradovate_position_history.csv", 9),
                            ("tradovate_performance.csv", 8)):
            with self.subTest(file=file):
                dlg = self.open(file, "tradovate")
                self.assertEqual(len(tick_rows(dlg)), count)
                self.assertEqual(ticked(dlg), [], "the same trades from another report are duplicates too")
                # the Orders report shows T1's stop, which the trade in the journal doesn't have yet
                self.assertEqual(dlg.go.text(), "Fill in 1 trade" if file == "tradovate_orders.csv" else
                                 "Import 0 trades")

    def test_a_ticked_duplicate_is_asked_about_and_no_saves_nothing(self):
        self.import_file("tradovate_fills_first_two_days.csv", "tradovate")
        before = snapshot(self.db)
        copies = safety_copies()
        dlg = self.open("tradovate_fills.csv", "tradovate")
        dlg.select_all.click()   # all new ones -> none
        dlg.select_all.click()   # none -> every new one: Select all never ticks a duplicate
        self.assertEqual(dlg.go.text(), "Import 5 trades")
        flagged = [r for r in tick_rows(dlg) if not tick_box(dlg, r).isChecked()]
        self.assertEqual(len(flagged), 4)
        for r in flagged:        # the four duplicates, ticked one by one
            tick_box(dlg, r).click()
        self.assertEqual(dlg.go.text(), "Import 9 trades")
        BOX.answer = QMessageBox.No
        dlg.go.click()
        pump()
        self.assertEqual(len(BOX.of("question")), 1)
        self.assertIn("4", BOX.text("question"), "it says how many of the ticked trades are already there")
        self.assertEqual(BOX.of("information") + BOX.of("warning"), [])
        self.assertIsNone(dlg.saved)
        self.assertNotEqual(dlg.result(), QDialog.Accepted, "the window stays open to change the ticks")
        self.assertFalse(dlg.isHidden())
        self.assertEqual(snapshot(self.db), before, "answering No saves nothing at all")
        self.assertEqual(safety_copies(), copies)
        self.assertEqual(dlg.go.text(), "Import 9 trades", "the ticks are left as they were")
        self.assertTrue(dlg.go.isEnabled())

    def test_one_ticked_duplicate_is_asked_about_in_the_singular(self):
        self.import_file("tradovate_fills_first_two_days.csv", "tradovate")
        dlg = self.open("tradovate_fills.csv", "tradovate")
        tick_box(dlg, 0).click()   # T1, already in the journal
        self.assertEqual(dlg.go.text(), "Import 6 trades")
        dlg.go.click()
        pump()
        self.assertIn("1 of the ticked trades", BOX.text("question"))
        self.assertEqual(len(self.db.trades()), 4)

    def test_a_ticked_duplicate_is_imported_after_yes(self):
        self.import_file("tradovate_fills_first_two_days.csv", "tradovate")
        dlg = self.open("tradovate_fills.csv", "tradovate")
        tick_box(dlg, 0).click()   # T1 again, on purpose
        BOX.answer = QMessageBox.Yes
        dlg.go.click()
        pump()
        self.assertEqual(len(BOX.of("question")), 1)
        self.assertIsNotNone(dlg.saved)
        self.assertEqual(len(dlg.saved.trade_ids), 6)
        self.assertEqual(dlg.saved.failed, [])
        self.assertEqual(len(self.db.trades()), 10)
        self.assertEqual(dlg.result(), QDialog.Accepted)


class ImportingFromThePreview(DialogCase):
    def test_import_saves_exactly_the_ticked_rows(self):
        dlg = self.open("tradovate_fills.csv", "tradovate")
        left_out = {"T2", "T5"}
        for key in left_out:
            tick_box(dlg, ORDERED.index(key)).click()
        self.assertEqual(dlg.go.text(), "Import 7 trades")
        dlg.go.click()
        pump()
        self.assertEqual(BOX.of("question") + BOX.of("warning"), [])
        self.assertIn("7 trades", BOX.text("information"))
        self.assertEqual(dlg.result(), QDialog.Accepted)
        self.assertTrue(dlg.isHidden(), "the window closes after the import")
        self.assertEqual(len(dlg.saved.trade_ids), 7)
        self.assertEqual(dlg.saved.failed, [])
        saved = by_key(self.db)
        self.assertEqual(set(saved), set(EXPECTED) - left_out)
        self.assertEqual(len(self.db.trades()), 7)
        self.assertEqual({t.id for t in saved.values()}, set(dlg.saved.trade_ids))
        tag = import_tag(self.db)
        self.assertIsNotNone(tag, "the Imported tag exists after an import")
        for key, t in saved.items():
            e = EXPECTED[key]
            with self.subTest(trade=key):
                self.assertEqual(t.exit_time, e["exit_time"])
                self.assertAlmostEqual(t.entry_price, e["entry"], delta=0.001)
                self.assertAlmostEqual(t.exit_price, e["exit"], delta=0.001)
                self.assertAlmostEqual(t.pnl, e["pnl"], delta=0.005)
                self.assertEqual(t.is_breakeven, e["pnl"] == 0)
                self.assertEqual(t.contract, "MNQZ2026" if e["symbol"] == "MNQZ6" else "MGCG2027")
                self.assertEqual(t.tag_ids, {tag})
                # what a CSV can't know stays blank
                self.assertEqual((t.strategy, t.strategy_other, t.notes, t.other_reason), ("", "", "", ""))
                self.assertEqual((t.stop_price, t.target_price, t.risk_amount), (None, None, None))
                self.assertEqual((t.images, t.screenshot, t.exits), ([], "", []))
                self.assertTrue(self.db.trade_fills(t.id), "its fills are kept with it")

    def test_only_one_ticked(self):
        dlg = self.open("tradovate_fills.csv", "tradovate")
        dlg.select_all.click()
        tick_box(dlg, ORDERED.index("T4")).click()
        self.assertEqual(dlg.go.text(), "Import 1 trade")
        dlg.go.click()
        pump()
        self.assertEqual(set(by_key(self.db)), {"T4"})
        self.assertEqual(len(self.db.trades()), 1)
        self.assertEqual(len(self.db.trade_fills(by_key(self.db)["T4"].id)), 5, "T4 was five fills")
        self.assertIn("1 trade", BOX.text("information"))
        self.assertNotIn("1 trades", BOX.text("information"))

    def test_the_rest_can_be_imported_later(self):
        dlg = self.open("tradovate_fills.csv", "tradovate")
        for key in ("T2", "T5"):
            tick_box(dlg, ORDERED.index(key)).click()
        dlg.go.click()
        pump()
        BOX.reset()
        again = self.open("tradovate_fills.csv", "tradovate")
        self.assertEqual([ORDERED[r] for r in ticked(again)], ["T2", "T5"], "only what was left out is still new")
        self.assertEqual(again.go.text(), "Import 2 trades")
        again.go.click()
        pump()
        self.assertEqual(BOX.of("question"), [])
        self.assertEqual(set(by_key(self.db)), set(EXPECTED))
        self.assertEqual(len(self.db.trades()), 9)

    def test_account_choice_is_used_and_remembered(self):
        first, second = [a.id for a in self.db.accounts()]
        dlg = self.open("tradovate_fills.csv", "tradovate")
        rows = account_rows(dlg)
        rows[1][1].setCurrentIndex(rows[1][1].findData(second))   # the second account in the file -> "50K"
        dlg.go.click()
        pump()
        saved = by_key(self.db)
        for key, t in saved.items():
            self.assertEqual(t.account_id, second if EXPECTED[key]["account"] == A2 else first, key)
        again = self.open("tradovate_fills_first_two_days.csv", "tradovate")
        boxes = dict(account_rows(again))
        self.assertEqual(next(b for label, b in boxes.items() if A2 in label).currentData(), second)
        self.assertEqual(next(b for label, b in boxes.items() if A1 in label).currentData(), first)

    def test_pressing_import_twice_cannot_save_twice(self):
        dlg = self.open("tradovate_fills.csv", "tradovate")
        dlg.go.click()
        pump()
        dlg.go.click()
        pump()
        self.assertEqual(len(self.db.trades()), 9)


class CancellingSavesNothing(DialogCase):
    def _busy(self, dlg: ImportDialog):
        """Everything a user might touch before changing their mind."""
        tick_box(dlg, 1).click()
        dlg.select_all.click()
        dlg.select_all.click()
        for _label, box in account_rows(dlg):
            box.setCurrentIndex(box.count() - 1)
        if dlg.zone_box.isEnabled() and dlg.zone_box.count() > 1:
            dlg.zone_box.setCurrentIndex(1)
        pump()

    def _check(self, file: str, source: str, leave, prepare=None):
        before, copies = snapshot(self.db), safety_copies()
        dlg = self.open(file, source)
        if prepare:
            prepare(dlg)
        self._busy(dlg)
        leave(dlg)
        pump()
        self.assertIsNone(dlg.saved)
        self.assertNotEqual(dlg.result(), QDialog.Accepted)
        self.assertTrue(dlg.isHidden())
        self.assertEqual(BOX.calls, [], "cancelling asks nothing and reports nothing")
        after = snapshot(self.db)
        for table in before:
            self.assertEqual(after[table], before[table], f"{table} changed although the import was cancelled")
        self.assertEqual(set(after), set(before))
        self.assertEqual(safety_copies(), copies, "no safety copy is made for an import that never happened")

    def test_reject_on_an_empty_journal(self):
        self._check("tradovate_fills.csv", "tradovate", lambda d: d.reject())

    def test_cancel_button(self):
        def press_cancel(dlg):
            cancel = [b for b in dlg.preview_page.findChildren(QPushButton) if b.text() == "Cancel"]
            self.assertEqual(len(cancel), 1)
            cancel[0].click()
        self._check("tradovate_orders.csv", "tradovate", press_cancel)

    def test_closing_the_window(self):
        self._check("deepcharts.csv", "deepcharts", lambda d: d.close())

    def test_escape_key(self):
        self._check("tradovate_fills.csv", "tradovate", lambda d: QTest.keyClick(d, Qt.Key_Escape))

    def test_reject_with_trades_already_in_the_journal(self):
        self.import_file("tradovate_fills_first_two_days.csv", "tradovate")
        self._check("tradovate_fills.csv", "tradovate", lambda d: d.reject())

    def test_reject_generic_after_mapping_and_preview(self):
        def through_the_mapping(dlg):
            dlg.to_preview.click()
            pump()
            self.assertIs(dlg.stack.currentWidget(), dlg.preview_page)
        self._check("generic_trades.csv", "generic", lambda d: d.reject(), through_the_mapping)
        self.assertIsNone(self.db.setting(ti.MAPPINGS_SETTING), "a mapping is only remembered by an import")

    def test_cancel_on_the_mapping_page(self):
        before = snapshot(self.db)
        dlg = self.open("generic_trades.csv", "generic")
        choose(field_box(dlg, "symbol"), "Comment")
        cancel = [b for b in dlg.map_page.findChildren(QPushButton) if b.text() == "Cancel"]
        self.assertEqual(len(cancel), 1)
        cancel[0].click()
        pump()
        self.assertIsNone(dlg.saved)
        self.assertTrue(dlg.isHidden())
        self.assertEqual(snapshot(self.db), before)


# ==== Generic CSV: the mapping step ==========================================================================

GERMAN = {"symbol": "Symbol", "date": "Datum", "time": "Uhrzeit", "side": "Seite", "qty": "Menge", "price": "Kurs",
          "order_id": "Ordernummer", "account": "Konto"}


# ==== more of the preview ====================================================================================

def zone_index(dlg: ImportDialog, name: str) -> int:
    """The row of the "times in the file" box that says exactly `name` ('UTC'), or contains it ('New York')."""
    texts = [dlg.zone_box.itemText(i).replace("(detected)", "").strip() for i in range(dlg.zone_box.count())]
    exact = [i for i, t in enumerate(texts) if t == name]
    return exact[0] if exact else next(i for i, t in enumerate(texts) if name in t)


class PreviewDetails(DialogCase):
    def test_columns_are_the_ones_the_spec_lists(self):
        dlg = self.open("tradovate_fills.csv", "tradovate")
        heads = [dlg.rows.horizontalHeaderItem(c).text() for c in range(dlg.rows.columnCount())]
        for name in ("Date", "Symbol", "Side", "Contracts", "Entry", "Exit", "P/L"):
            self.assertIn(name, heads)
        self.assertIn("Time", heads, "the entry and exit times")
        self.assertEqual(heads, ["", "Date", "Time", "Symbol", "Side", "Contracts", "Entry", "Exit", "P/L", "Stop",
                                 "Take profit", "Risk", "R", "Status"])
        e = EXPECTED[ORDERED[0]]   # one Time column holds both: entry → exit
        self.assertRegex(cell(dlg, 0, C_TIME), rf"^{re.escape(clock12(e['time']))}\s*→\s*{re.escape(clock12(e['exit_time']))}$")
        self.assertEqual(dlg.rows.editTriggers(), QAbstractItemView.NoEditTriggers, "the preview can't be typed in")

    def test_summary_counts_every_row_of_the_file(self):   # (was a bug: the row cut short was left out of the count)
        # tradovate_fills.csv: 22 fills, 1 inactive fill, 1 fill with no quantity and 1 row cut short = 25 rows
        # under the header (the empty line is not a row)
        lines = (SAMPLES / "tradovate_fills.csv").read_text("utf-8").splitlines()
        self.assertEqual(len([line for line in lines[1:] if line.strip()]), 25)
        dlg = self.open("tradovate_fills.csv", "tradovate")
        self.assertIn("25 rows", squash(dlg.summary.text()))

    def test_profit_is_green_loss_is_red_and_breakeven_is_plain(self):
        dlg = self.open("tradovate_fills.csv", "tradovate")
        win, loss = QColor(style.WIN).name(), QColor(style.LOSS).name()
        self.assertNotEqual(win, loss)
        for row, key in zip(tick_rows(dlg), ORDERED):
            item, pnl = dlg.rows.item(row, C_PNL), EXPECTED[key]["pnl"]
            with self.subTest(trade=key):
                if pnl == 0:
                    self.assertEqual(item.text(), "BE")
                    self.assertEqual(item.foreground().style(), Qt.NoBrush, "breakeven has no colour of its own")
                else:
                    self.assertEqual(item.foreground().color().name(), win if pnl > 0 else loss)
                for col in (C_DATE, C_TIME, C_SYMBOL, C_SIDE, C_SIZE, C_ENTRY, C_EXIT):   # colour is for P/L only
                    self.assertEqual(dlg.rows.item(row, col).foreground().style(), Qt.NoBrush, col)

    def test_symbol_tip_names_the_exact_contract(self):
        dlg = self.open("tradovate_fills.csv", "tradovate")
        self.assertIn("MNQZ2026", dlg.rows.item(ORDERED.index("T1"), C_SYMBOL).toolTip())   # the file says MNQZ6
        self.assertIn("MGCG2027", dlg.rows.item(ORDERED.index("T2"), C_SYMBOL).toolTip())   # the file says MGCG7

    def test_scaled_trade_says_how_much_was_traded_in_all(self):
        dlg = self.open("tradovate_fills.csv", "tradovate")
        t4 = ORDERED.index("T4")   # 2, +2, -2, +1, -3: never more than 4 held, 5 bought in all
        self.assertEqual(number(cell(dlg, t4, C_SIZE)), 4)
        self.assertRegex(dlg.rows.item(t4, C_SIZE).toolTip(), r"\b5\b")
        for key in ("T1", "T2", "T3", "T7", "T8"):   # never scaled out and back in: nothing to add
            self.assertEqual(dlg.rows.item(ORDERED.index(key), C_SIZE).toolTip(), "", key)

    def test_fills_of_a_trade_are_listed_when_the_mouse_rests_on_it(self):
        dlg = self.open("tradovate_fills.csv", "tradovate")

        def fills(key: str) -> list[tuple[str, float, float]]:
            out = []
            for line in dlg.rows.item(ORDERED.index(key), C_DATE).toolTip().replace(",", "").splitlines():
                m = re.match(r"(Buy|Sell) ([\d.]+) @ ([\d.]+)\s", line)
                self.assertIsNotNone(m, line)
                out.append((m.group(1), float(m.group(2)), float(m.group(3))))
            return out

        self.assertEqual(fills("T3"), [("Buy", 1, 25700.25), ("Buy", 2, 25700.5), ("Sell", 3, 25712.0)])
        self.assertEqual(fills("T4"), [("Buy", 2, 3660.0), ("Buy", 2, 3657.0), ("Sell", 2, 3662.0), ("Buy", 1, 3659.0),
                                       ("Sell", 3, 3665.0)])
        # the sell of 4 closed the long 2 and opened the short 2: each trade shows its own half
        self.assertEqual(fills("T7"), [("Buy", 2, 25900.0), ("Sell", 2, 25910.0)])
        self.assertEqual(fills("T8"), [("Sell", 2, 25910.0), ("Buy", 2, 25895.0)])
        tip = dlg.rows.item(ORDERED.index("T3"), C_DATE).toolTip()
        for clock in ("1:31:02 am", "1:31:03 am", "1:40:00 am"):   # 14:31:02 UTC and so on, in Sydney
            self.assertIn(clock, tip)

    def test_fills_report_says_its_times_are_utc(self):
        dlg = self.open("tradovate_fills.csv", "tradovate")
        self.assertIn("UTC", dlg.zone_note.text())
        self.assertIn("Sydney", dlg.zone_note.text())

    def test_changing_the_zone_keeps_the_account_choice(self):
        dlg = self.open("tradovate_orders.csv", "tradovate")
        box = account_rows(dlg)[1][1]
        other = next(box.itemData(i) for i in range(box.count()) if box.itemData(i) != box.currentData())
        box.setCurrentIndex(box.findData(other))
        dlg.zone_box.setCurrentIndex(zone_index(dlg, "UTC"))
        pump()
        self.assertEqual(account_rows(dlg)[1][1].currentData(), other,
                         "the account chosen for the second account in the file was silently put back")

    def test_changing_the_zone_keeps_rows_unticked(self):
        dlg = self.open("tradovate_orders.csv", "tradovate")
        tick_box(dlg, ORDERED.index("T2")).click()
        self.assertEqual(dlg.go.text(), "Import 8 trades")
        dlg.zone_box.setCurrentIndex(zone_index(dlg, "UTC"))
        pump()
        self.assertFalse(tick_box(dlg, ORDERED.index("T2")).isChecked(), "the row that was unticked is ticked again")
        self.assertEqual(dlg.go.text(), "Import 8 trades")

    def test_a_report_with_no_filled_orders_says_no_trades_were_found(self):
        lines = (SAMPLES / "tradovate_orders.csv").read_text("utf-8").splitlines()
        cancelled = [line for line in lines[1:] if " Canceled" in line]
        self.assertEqual(len(cancelled), 1)
        text = "\r\n".join([lines[0], cancelled[0], cancelled[0].replace("700000000050", "700000000051")]) + "\r\n"
        dlg = self.open(ti.read_table(text, "nothing-filled.csv"), "tradovate")
        self.assertIs(dlg.stack.currentWidget(), dlg.preview_page)
        self.assertTrue(dlg.rows.isHidden())
        self.assertFalse(dlg.empty.isHidden())
        self.assertIn("No trades", dlg.empty.text())
        self.assertEqual(dlg.go.text(), "Import 0 trades")
        self.assertFalse(dlg.go.isEnabled())
        self.assertFalse(dlg.select_all.isEnabled())
        self.assertIn("2 orders", squash(dlg.notes.text()), "it says why: the orders never filled")
        self.assertIn("never filled", squash(dlg.notes.text()))
        self.assertFalse(dlg.notes.isHidden())
        dlg.go.click()
        pump()
        self.assertEqual(BOX.calls, [])
        self.assertEqual(snapshot(self.db)["trades"], [])

    def test_a_file_of_only_unreadable_rows(self):
        head = (SAMPLES / "tradovate_fills.csv").read_text("utf-8").splitlines()[0]
        dlg = self.open(ti.read_table(head + "\r\n700000007777,this row,is cut short\r\n", "cut-short.csv"), "tradovate")
        self.assertEqual(dlg.rows.rowCount(), 1)
        self.assertEqual(tick_rows(dlg), [])
        self.assertEqual(cell(dlg, 0, C_DATE), "Row 2")
        self.assertIn("column", cell(dlg, 0, C_TIME))
        self.assertIn("not imported", cell(dlg, 0, C_STATUS).lower())
        self.assertEqual(dlg.go.text(), "Import 0 trades")
        self.assertFalse(dlg.go.isEnabled())
        self.assertFalse(dlg.select_all.isEnabled())
        self.assertIn("0 trades", squash(dlg.summary.text()))
        self.assertIn("1 row couldn", squash(dlg.summary.text()))

    def test_a_trade_that_cannot_be_saved_is_reported_and_the_rest_are_imported(self):
        dlg = self.open("tradovate_fills.csv", "tradovate")
        real, t2 = self.db.save_trade, EXPECTED["T2"]

        def save_trade(trade, *args, **kwargs):
            if (trade.trade_date, trade.trade_time) == (t2["date"], t2["time"]):
                raise RuntimeError("disk full")
            return real(trade, *args, **kwargs)

        self.db.save_trade = save_trade
        self.addCleanup(self.db.__dict__.pop, "save_trade", None)
        dlg.go.click()
        pump()
        self.assertEqual(BOX.of("information"), [], "not reported as a clean import")
        text = BOX.text("warning")
        self.assertIn("8 trades", text)
        self.assertIn("disk full", text)
        self.assertIn("MGCG7", text, "it says which trade")
        self.assertEqual(len(dlg.saved.trade_ids), 8)
        self.assertEqual(len(dlg.saved.failed), 1)
        self.assertEqual(set(by_key(self.db)), set(EXPECTED) - {"T2"})
        self.assertEqual(len(self.db.trades()), 8)
        self.assertEqual(dlg.result(), QDialog.Accepted)

    def test_the_result_message_names_the_tag(self):
        dlg = self.open("tradovate_fills.csv", "tradovate")
        dlg.go.click()
        pump()
        self.assertIn("9 trades", BOX.text("information"))
        self.assertIn("Imported", BOX.text("information"))


class DuplicatesFromOtherPlaces(DialogCase):
    def manual(self, **fields) -> int:
        """A trade typed by hand on the journal's own Nasdaq symbol."""
        symbol = ti.journal_symbol("MNQ", self.db.symbols(active_only=False))
        return self.db.save_trade(Trade(symbol=symbol, strategy="Pullback", **fields))

    def test_a_trade_typed_by_hand_is_recognised(self):
        e = EXPECTED["T1"]
        typed = self.manual(trade_date=e["date"], trade_time=e["time"], entry_price=e["entry"],
                            contracts=e["contracts"], exit_price=e["exit"])
        dlg = self.open("tradovate_fills.csv", "tradovate")
        flagged = [r for r in tick_rows(dlg) if cell(dlg, r, C_STATUS) != "New"]
        self.assertEqual([ORDERED[r] for r in flagged], ["T1"], "only T1; T9 a minute later is another trade")
        self.assertFalse(tick_box(dlg, flagged[0]).isChecked())
        self.assertEqual(candidate_at(dlg, flagged[0]).duplicate_of, typed, "matched to the trade typed by hand")
        self.assertIn(journal_label(self.db, typed), dlg.rows.item(flagged[0], C_STATUS).toolTip())
        self.assertIn("already", cell(dlg, flagged[0], C_STATUS).lower())
        self.assertEqual(dlg.go.text(), "Import 8 trades")
        dlg.go.click()
        pump()
        self.assertEqual(BOX.of("question"), [])
        self.assertEqual(len(self.db.trades()), 9, "the 8 new ones beside the one typed by hand")
        self.assertEqual(self.db.trade(typed).tag_ids, set(), "the hand-typed trade is not touched")

    def test_a_hand_typed_trade_a_few_minutes_off_is_flagged_as_a_look_alike(self):
        typed = self.manual(trade_date="2026-12-01", trade_time="01:33")   # no prices typed in
        dlg = self.open("tradovate_fills.csv", "tradovate")
        flagged = [r for r in tick_rows(dlg) if cell(dlg, r, C_STATUS) != "New"]
        self.assertEqual([ORDERED[r] for r in flagged], ["T1"], "the closest one (1:35), and only that one")
        self.assertFalse(tick_box(dlg, flagged[0]).isChecked())
        self.assertEqual(candidate_at(dlg, flagged[0]).duplicate_of, typed, "matched to the trade typed by hand")
        self.assertFalse(candidate_at(dlg, flagged[0]).certain)
        tip = dlg.rows.item(flagged[0], C_STATUS).toolTip()
        self.assertIn("1 Dec 2026, 1:33 am", tip, "the reason names the hand-typed trade by its date and time")
        self.assertIn("looks like", tip.lower())
        self.assertEqual(cell(dlg, flagged[0], C_STATUS), "Looks like one you have")
        self.assertNotIn("already", cell(dlg, flagged[0], C_STATUS).lower(), "a look-alike is not called certain")
        self.assertIn("duplicate", squash(dlg.summary.text()).lower())
        self.assertEqual(dlg.go.text(), "Import 8 trades")

    def test_tradovate_file_after_the_same_trades_came_from_deepcharts(self):
        self.assertEqual(len(self.import_file("deepcharts.csv", "deepcharts").trade_ids), 8)
        dlg = self.open("tradovate_fills.csv", "tradovate")
        self.assertEqual(len(tick_rows(dlg)), 9)
        self.assertEqual([ORDERED[r] for r in ticked(dlg)], ["T9"], "only the second account's trade is new")
        self.assertEqual(dlg.go.text(), "Import 1 trade")

    def test_fills_report_after_the_performance_report(self):
        self.assertEqual(len(self.import_file("tradovate_performance.csv", "tradovate").trade_ids), 8)
        dlg = self.open("tradovate_fills.csv", "tradovate")
        self.assertEqual([ORDERED[r] for r in ticked(dlg)], ["T9"])
        self.assertEqual(dlg.go.text(), "Import 1 trade")

    def test_orders_report_again_is_all_duplicates_whatever_zone_it_was_imported_with(self):
        dlg = self.open("tradovate_orders.csv", "tradovate")
        dlg.zone_box.setCurrentIndex(zone_index(dlg, "UTC"))
        pump()
        dlg.go.click()
        pump()
        self.assertEqual(len(self.db.trades()), 9)
        BOX.reset()
        again = self.open("tradovate_orders.csv", "tradovate")   # read with the detected zone this time
        self.assertEqual(len(tick_rows(again)), 9)
        self.assertEqual(ticked(again), [], "the same file is the same trades, whatever zone was chosen before")
        self.assertEqual(again.go.text(), "Import 0 trades")

    def test_generic_file_again_is_all_duplicates_after_a_zone_change(self):
        dlg = self.open("generic_trades.csv", "generic")
        dlg.to_preview.click()
        pump()
        dlg.zone_box.setCurrentIndex(zone_index(dlg, "UTC"))
        pump()
        dlg.go.click()
        pump()
        self.assertEqual(len(self.db.trades()), 9)
        self.assertEqual(min((t.trade_date, t.trade_time) for t in self.db.trades()), ("2026-12-01", "12:35"))
        BOX.reset()
        again = self.open("generic_trades.csv", "generic")
        again.to_preview.click()
        pump()
        self.assertEqual(len(tick_rows(again)), 9)
        self.assertEqual(ticked(again), [])
        self.assertEqual(again.go.text(), "Import 0 trades")


class DatesWithoutTimes(DialogCase):
    TEXT = "Symbol,Side,Qty,Date,Entry Price,Exit Price\nMNQZ6,Long,1,2026-11-10,25000,25010\n"

    def test_a_date_with_no_time_is_shown_and_saved_without_one(self):
        dlg = self.open(ti.read_table(self.TEXT, "dates-only.csv"), "generic")
        self.assertIs(dlg.stack.currentWidget(), dlg.map_page)
        self.assertEqual({k: b.currentData() for k, b in dlg._field_boxes.items() if b.currentData()},
                         {"symbol": "Symbol", "date": "Date", "side": "Side", "qty": "Qty",
                          "entry_price": "Entry Price", "exit_price": "Exit Price"})
        self.assertTrue(dlg.to_preview.isEnabled())
        dlg.to_preview.click()
        pump()
        self.assertEqual(dlg.go.text(), "Import 1 trade")
        self.assertIn(day_text("2026-11-10"), cell(dlg, 0, C_DATE))
        self.assertIn("no time", cell(dlg, 0, C_TIME).lower())
        self.assertAlmostEqual(number(cell(dlg, 0, C_PNL)), 20.0, delta=0.005)   # 10 points x 1 x $2 a point
        # a bare date is not a moment: no choice of zone may move it to another day
        for zone in ("New York", "UTC", "Tokyo"):
            dlg.zone_box.setCurrentIndex(zone_index(dlg, zone))
            pump()
            self.assertIn(day_text("2026-11-10"), cell(dlg, 0, C_DATE), zone)
            self.assertIn("no time", cell(dlg, 0, C_TIME).lower(), zone)
        dlg.go.click()
        pump()
        (t,) = self.db.trades()
        self.assertEqual((t.trade_date, t.trade_time, t.exit_time), ("2026-11-10", "", ""))
        self.assertEqual((t.entry_price, t.exit_price, t.contracts), (25000.0, 25010.0, 1))
        self.assertAlmostEqual(t.pnl, 20.0, delta=0.005)
        self.assertEqual(t.contract, "MNQZ2026")


class GenericMapping(DialogCase):
    def map_german_fills(self, dlg: ImportDialog):
        dlg.kind.setCurrentIndex(dlg.kind.findData(ti.KIND_FILLS))
        for key, header in GERMAN.items():
            choose(field_box(dlg, key), header)

    def test_opens_on_the_mapping_page_with_guessed_columns(self):
        dlg = self.open("generic_trades.csv", "generic")
        self.assertIsNotNone(dlg.map_page)
        self.assertIs(dlg.stack.currentWidget(), dlg.map_page)
        self.assertIn("Generic CSV", dlg.windowTitle())
        self.assertEqual(dlg.kind.currentData(), ti.KIND_TRADES, "a file with entry and exit columns is one trade per row")
        guessed = {key: box.currentData() for key, box in dlg._field_boxes.items()}
        self.assertEqual(guessed, {
            "symbol": "Instrument", "date": "Opened", "time": "", "side": "Direction", "qty": "Size",
            "entry_price": "Entry Price", "exit_price": "Exit Price", "exit_date": "Closed", "exit_time": "",
            "pnl": "Net P/L", "account": "Account", "stop": "", "tp": "", "tp2": "", "tp3": "", "tp4": ""})
        for box in dlg._field_boxes.values():   # every column of the file can be picked for every field
            self.assertEqual([box.itemText(i) for i in range(1, box.count())], dlg.table.headers)
        self.assertTrue(dlg.to_preview.isEnabled(), "every required field was guessed")
        self.assertTrue(dlg.map_missing.isHidden())
        self.assertEqual(BOX.calls, [])
        self.assertEqual(snapshot(self.db)["trades"], [])

    def test_a_file_that_cant_be_read_reliably_stays_on_the_mapping_page_with_the_reason(self):
        def no_zones(name):
            raise ZoneInfoNotFoundError(f"No time zone found with key {name}")

        mixed = ti.read_table("Symbol,Side,Qty,Entry Time,Exit Time,Entry Price,Exit Price\n"
                              "MNQZ6,Long,1,25/04/2026 10:00:00,25/04/2026 10:30:00,25000,25010\n"
                              "MNQZ6,Long,1,04/26/2026 10:00:00,04/26/2026 10:30:00,25000,25010\n", "mixed.csv")
        for label, file, zones, said in (
                ("dates both ways round", mixed, ZoneInfo,
                 "This file mixes day/month/year and month/day/year dates, so its dates can’t be read reliably: "
                 "row 2 has “25/04/2026 10:00:00” (day first) and row 3 has “04/26/2026 10:00:00” (month first). "
                 "Export it again with every date written the same way."),
                ("no time-zone data", "generic_trades.csv", no_zones,
                 "The times in this file can’t be converted, so it can’t be imported: the time zone “Sydney time” "
                 "can’t be loaded (it is unknown, or this PC’s time-zone data is missing). The file itself is fine. "
                 "If you chose this zone in the “Times in the file” box, choose another one there; if not, the "
                 "journal’s time-zone data has to be repaired before any file can be imported.")):
            with self.subTest(label), mock.patch.object(ti, "ZoneInfo", zones):
                BOX.reset()
                before = snapshot(self.db)
                dlg = self.open(file, "generic")
                self.assertTrue(dlg.to_preview.isEnabled())
                dlg.to_preview.click()
                pump()
                self.assertEqual(BOX.text("warning"), said)
                self.assertIs(dlg.stack.currentWidget(), dlg.map_page, "no preview of trades that may be wrong")
                self.assertIsNone(dlg.preview)
                self.assertIsNone(dlg.saved)
                self.assertEqual(snapshot(self.db), before)

    def test_preview_of_a_trades_file(self):
        dlg = self.open("generic_trades.csv", "generic")
        dlg.to_preview.click()
        pump()
        self.assertIs(dlg.stack.currentWidget(), dlg.preview_page)
        self.assertEqual(dlg.go.text(), "Import 9 trades")
        self.assertFalse(dlg.back.isHidden())
        for row, key in zip(tick_rows(dlg), ORDERED):
            self.assert_row(dlg, row, key)
            self.assertTrue(tick_box(dlg, row).isChecked())
        self.assertEqual(len(account_rows(dlg)), 2)
        bad = [r for r in range(dlg.rows.rowCount()) if tick_box(dlg, r) is None]
        self.assertEqual(len(bad), 1, "the row dated 31/31/2026")
        self.assertEqual(cell(dlg, bad[0], C_DATE), "Row 12")   # header, 9 trades and one empty row come before it
        self.assertIn("31/31/2026", cell(dlg, bad[0], C_TIME), "the reason quotes what couldn't be read")
        self.assertTrue(dlg.zone_box.isEnabled(), "the file doesn't say its zone, so it can be chosen")
        self.assertIn("Sydney", dlg.zone_box.currentText())

    def test_month_first_dates_when_chosen(self):
        dlg = self.open("generic_trades.csv", "generic")
        self.assertTrue(dlg.day_first.currentData(), "Australian order unless the file says otherwise")
        dlg.day_first.setCurrentIndex(dlg.day_first.findData(False))
        dlg.to_preview.click()
        pump()
        dates = [cell(dlg, r, C_DATE) for r in tick_rows(dlg)]
        # 01/12/2026 read month first is 12 January
        self.assertTrue(any(day_text("2026-01-12") in d for d in dates), dates)
        self.assertFalse(any("Dec" in d for d in dates), dates)

    def test_preview_is_disabled_until_every_required_field_is_chosen(self):
        dlg = self.open("generic_fills_semicolon.csv", "generic")
        self.assertIs(dlg.stack.currentWidget(), dlg.map_page)
        self.assertFalse(dlg.to_preview.isEnabled(), "German headers: most columns can't be guessed")
        self.assertFalse(dlg.map_missing.isHidden())
        dlg.to_preview.click()
        pump()
        self.assertIs(dlg.stack.currentWidget(), dlg.map_page, "a disabled Preview does nothing")
        dlg.kind.setCurrentIndex(dlg.kind.findData(ti.KIND_FILLS))
        self.assertFalse(dlg.to_preview.isEnabled())
        required = [f.key for f in ti.MAP_FIELDS[ti.KIND_FILLS] if f.required]
        self.assertEqual(required, ["symbol", "date", "qty", "price"])
        for key in required:
            field_box(dlg, key).setCurrentIndex(0)   # (none)
        for n, key in enumerate(required):
            self.assertFalse(dlg.to_preview.isEnabled(), f"still missing {required[n:]}")
            self.assertIn("Still to choose", dlg.map_missing.text())
            choose(field_box(dlg, key), GERMAN[key])
        self.assertTrue(dlg.to_preview.isEnabled())
        self.assertTrue(dlg.map_missing.isHidden())
        field_box(dlg, "price").setCurrentIndex(0)    # taking one away disables it again
        self.assertFalse(dlg.to_preview.isEnabled())
        self.assertIn("Price", dlg.map_missing.text())
        choose(field_box(dlg, "price"), "Kurs")
        self.assertTrue(dlg.to_preview.isEnabled())
        self.assertEqual(BOX.calls, [])

    def test_changing_each_row_is_rebuilds_the_fields(self):
        dlg = self.open("generic_trades.csv", "generic")
        trades_fields = [f.key for f in ti.MAP_FIELDS[ti.KIND_TRADES]]
        fills_fields = [f.key for f in ti.MAP_FIELDS[ti.KIND_FILLS]]
        self.assertEqual(list(dlg._field_boxes), trades_fields)
        self.assertEqual(dlg.kind.count(), 2)
        dlg.kind.setCurrentIndex(dlg.kind.findData(ti.KIND_FILLS))
        pump()
        self.assertEqual(list(dlg._field_boxes), fills_fields)
        self.assertNotIn("exit_price", dlg._field_boxes)
        self.assertIn("price", dlg._field_boxes)
        self.assertEqual(dlg.fields_grid.count(), 3 * len(fills_fields), "the old rows are gone from the form")
        self.assertFalse(dlg.to_preview.isEnabled(), "this file has no single Price column")
        self.assertIn("Price", dlg.map_missing.text())
        dlg.kind.setCurrentIndex(dlg.kind.findData(ti.KIND_TRADES))
        pump()
        self.assertEqual(list(dlg._field_boxes), trades_fields)
        self.assertEqual(dlg.fields_grid.count(), 3 * len(trades_fields))
        self.assertEqual(field_box(dlg, "exit_price").currentData(), "Exit Price")
        self.assertTrue(dlg.to_preview.isEnabled())

    def test_fills_file_with_semicolons_and_decimal_commas(self):
        dlg = self.open("generic_fills_semicolon.csv", "generic")
        self.map_german_fills(dlg)
        self.assertTrue(dlg.to_preview.isEnabled())
        dlg.to_preview.click()
        pump()
        self.assertEqual(BOX.calls, [])
        self.assertIs(dlg.stack.currentWidget(), dlg.preview_page)
        self.assertEqual(dlg.go.text(), "Import 9 trades")
        for row, key in zip(tick_rows(dlg), ORDERED):
            self.assert_row(dlg, row, key)
        loose = [r for r in range(dlg.rows.rowCount()) if tick_box(dlg, r) is None]
        self.assertEqual(len(loose), 2, "the position still open and the 'Hold' row")
        self.assertEqual(len(account_rows(dlg)), 2)

    def test_mapping_is_remembered_only_after_an_import(self):
        # looked at, previewed, cancelled: nothing is remembered
        dlg = self.open("generic_fills_semicolon.csv", "generic")
        self.map_german_fills(dlg)
        dlg.to_preview.click()
        pump()
        dlg.reject()
        pump()
        self.assertIsNone(self.db.setting(ti.MAPPINGS_SETTING))
        again = self.open("generic_fills_semicolon.csv", "generic")
        self.assertIs(again.stack.currentWidget(), again.map_page)
        self.assertFalse(again.to_preview.isEnabled(), "it starts from the guess again")
        self.assertEqual(field_box(again, "symbol").currentData(), "Symbol")
        self.assertNotIn("price", again._field_boxes)

        # imported: the next file with the same columns is offered the same mapping
        self.map_german_fills(again)
        again.to_preview.click()
        pump()
        again.go.click()
        pump()
        self.assertEqual(len(self.db.trades()), 9)
        self.assertIsNotNone(self.db.setting(ti.MAPPINGS_SETTING))
        BOX.reset()
        third = self.open("generic_fills_semicolon.csv", "generic")
        self.assertIs(third.stack.currentWidget(), third.map_page, "the mapping is offered, to be checked")
        self.assertEqual(third.kind.currentData(), ti.KIND_FILLS)
        self.assertEqual({k: b.currentData() for k, b in third._field_boxes.items()}, GERMAN)
        self.assertTrue(third.to_preview.isEnabled())
        self.assertTrue(any("last time" in w.text() for w in third.map_page.findChildren(QLabel)),
                        "it says these are the columns chosen last time")
        third.to_preview.click()
        pump()
        self.assertEqual(ticked(third), [], "and the same file is now all duplicates")
        self.assertEqual(len(tick_rows(third)), 9)
        self.assertEqual(third.go.text(), "Import 0 trades")

        # a file with other columns is not offered it
        other = self.open("generic_trades.csv", "generic")
        self.assertEqual(other.kind.currentData(), ti.KIND_TRADES)
        self.assertEqual(field_box(other, "symbol").currentData(), "Instrument")

    def test_back_returns_to_the_mapping(self):
        dlg = self.open("generic_trades.csv", "generic")
        self.assertIn("1 of 2", dlg.file_line.text())
        dlg.to_preview.click()
        pump()
        self.assertIs(dlg.stack.currentWidget(), dlg.preview_page)
        self.assertIn("2 of 2", dlg.file_line.text())
        self.assertFalse(dlg.back.isHidden())
        dlg.back.click()
        pump()
        self.assertIs(dlg.stack.currentWidget(), dlg.map_page)
        self.assertIn("1 of 2", dlg.file_line.text())
        self.assertEqual(field_box(dlg, "symbol").currentData(), "Instrument", "the choices are still there")
        self.assertEqual(field_box(dlg, "pnl").currentData(), "Net P/L")
        # change something and go forward again: the preview follows the new mapping
        field_box(dlg, "account").setCurrentIndex(0)
        dlg.to_preview.click()
        pump()
        self.assertIs(dlg.stack.currentWidget(), dlg.preview_page)
        self.assertEqual(len(account_rows(dlg)), 1, "no account column now: one 'save to account' row")
        # Without the account, T1 (2 contracts, 1:35 to 1:52) and T9 (1 contract, 1:36 to 1:50) are the same
        # contract at the same time: one position that goes 2, 3, 2, flat. So 8 trades, the first one holding 3:
        # entry (2 x 25600 + 25601) / 3 = 25600.3333, exit (25605 + 2 x 25630.5) / 3 = 25622, P/L 122 + 8 = 130.
        self.assertEqual(dlg.go.text(), "Import 8 trades")
        self.assertEqual(number(cell(dlg, 0, C_SIZE)), 3)
        self.assertAlmostEqual(number(cell(dlg, 0, C_ENTRY)), 25600.3333, delta=0.005)   # shown to the cent
        self.assertAlmostEqual(number(cell(dlg, 0, C_EXIT)), 25622.0, delta=0.005)
        self.assertAlmostEqual(number(cell(dlg, 0, C_PNL)), 130.0, delta=0.005)
        self.assertIn("1:35 am", cell(dlg, 0, C_TIME))
        self.assertIn("1:52 am", cell(dlg, 0, C_TIME))
        for row, key in zip(tick_rows(dlg)[1:], [k for k in ONE_ACCOUNT if k != "T1"]):
            self.assert_row(dlg, row, key)
        self.assertEqual(snapshot(self.db)["trades"], [])
        self.assertEqual(BOX.calls, [])

    def test_zone_choice_survives_a_trip_back_to_the_mapping(self):
        dlg = self.open("generic_trades.csv", "generic")
        dlg.to_preview.click()
        pump()
        self.assertIn("1:35 am", cell(dlg, 0, C_TIME))
        utc = next(i for i in range(dlg.zone_box.count()) if dlg.zone_box.itemText(i).strip() == "UTC")
        dlg.zone_box.setCurrentIndex(utc)
        pump()
        self.assertIn("12:35 pm", cell(dlg, 0, C_TIME))
        dlg.back.click()
        dlg.to_preview.click()
        pump()
        self.assertIn("12:35 pm", cell(dlg, 0, C_TIME), "the zone chosen on the preview is not silently dropped")
        self.assertEqual(dlg.zone_box.currentText().replace("(detected)", "").strip(), "UTC")
        sydney = [i for i in range(dlg.zone_box.count()) if "Sydney" in dlg.zone_box.itemText(i)]
        self.assertEqual(len(sydney), 1, "and Sydney time can still be picked")

    def test_tradovate_file_under_generic_needs_no_mapping(self):
        dlg = self.open("tradovate_fills.csv", "generic")
        self.assertIsNone(dlg.map_page)
        self.assertIs(dlg.stack.currentWidget(), dlg.preview_page)
        self.assertIn("Tradovate", dlg.windowTitle())
        self.assertIn("Tradovate", notes_on(dlg.preview_page), "it says the file was recognised")
        self.assertEqual(dlg.go.text(), "Import 9 trades")


class DeepCharts(DialogCase):
    def test_strategy_report_export(self):
        dlg = self.open("deepcharts.csv", "deepcharts")
        self.assertIsNone(dlg.map_page)
        self.assertIs(dlg.stack.currentWidget(), dlg.preview_page)
        self.assertIn("DeepCharts", dlg.windowTitle())
        self.assertEqual(notes_on(dlg.preview_page), "", "the right file under the right name: nothing to remark")
        self.assertEqual(dlg.go.text(), "Import 8 trades")
        for row, key in zip(tick_rows(dlg), ONE_ACCOUNT):
            self.assert_row(dlg, row, key, symbol=EXPECTED[key]["symbol"][:-2])   # DeepCharts writes MNQ, not MNQZ6
        self.assertEqual(len(account_rows(dlg)), 1)
        self.assertTrue(dlg.zone_box.isEnabled())
        self.assertIn("Sydney", dlg.zone_box.currentText())
        bad = [r for r in range(dlg.rows.rowCount()) if tick_box(dlg, r) is None]
        self.assertEqual(len(bad), 1, "the row whose quantity is 'two'")
        self.assertIn("quantity", cell(dlg, bad[0], C_TIME))

    def test_changing_the_zone_shifts_the_shown_times(self):
        dlg = self.open("deepcharts.csv", "deepcharts")
        self.assertIn("1:35 am", cell(dlg, 0, C_TIME))
        utc = next(i for i in range(dlg.zone_box.count()) if dlg.zone_box.itemText(i).strip() == "UTC")
        dlg.zone_box.setCurrentIndex(utc)
        pump()
        self.assertIn("12:35 pm", cell(dlg, 0, C_TIME))
        self.assertIn("12:52 pm", cell(dlg, 0, C_TIME))
        self.assertEqual(dlg.go.text(), "Import 8 trades")
        sydney = next(i for i in range(dlg.zone_box.count()) if "Sydney" in dlg.zone_box.itemText(i))
        dlg.zone_box.setCurrentIndex(sydney)
        pump()
        self.assertIn("1:35 am", cell(dlg, 0, C_TIME))

    def test_old_six_column_layout_goes_to_the_mapping_with_a_note(self):
        dlg = self.open("deepcharts_old_layout.csv", "deepcharts")
        self.assertIsNotNone(dlg.map_page, "an unknown layout is never guessed: the columns are asked for")
        self.assertIs(dlg.stack.currentWidget(), dlg.map_page)
        note = notes_on(dlg.map_page)
        self.assertIn("DeepCharts", note)
        self.assertEqual(BOX.calls, [])
        self.assertEqual(snapshot(self.db)["trades"], [])
        self.assertFalse(dlg.to_preview.isEnabled(), "'DT' is not obviously the date: it has to be chosen")
        choose(field_box(dlg, "date"), "DT")
        for key, header in (("symbol", "Symbol"), ("qty", "Quantity"), ("entry_price", "Entry"),
                            ("exit_price", "Exit"), ("pnl", "ProfitLoss")):
            choose(field_box(dlg, key), header)
        self.assertTrue(dlg.to_preview.isEnabled())
        dlg.to_preview.click()
        pump()
        self.assertEqual(BOX.calls, [])
        self.assertIs(dlg.stack.currentWidget(), dlg.preview_page)
        self.assertEqual(dlg.go.text(), "Import 1 trade")
        self.assertEqual(cell(dlg, 0, C_SYMBOL), "MNQ")
        self.assertEqual(cell(dlg, 0, C_SIDE).lower(), "long")      # +$122 with the exit above the entry
        self.assertEqual(number(cell(dlg, 0, C_SIZE)), 2)
        self.assertEqual(number(cell(dlg, 0, C_ENTRY)), 25600)
        self.assertEqual(number(cell(dlg, 0, C_EXIT)), 25630.5)
        self.assertEqual(number(cell(dlg, 0, C_PNL)), 122)
        self.assertIn(day_text("2026-12-01"), cell(dlg, 0, C_DATE))
        self.assertIn("1:35 am", cell(dlg, 0, C_TIME))

    def test_deepcharts_file_chosen_under_tradovate_is_read_as_deepcharts(self):
        dlg = self.open("deepcharts.csv", "tradovate")
        self.assertIsNone(dlg.map_page)
        self.assertIs(dlg.stack.currentWidget(), dlg.preview_page)
        note = notes_on(dlg.preview_page)
        self.assertIn("DeepCharts", note)
        self.assertIn("Tradovate", note)
        self.assertIn("DeepCharts", dlg.windowTitle())
        self.assertNotIn("Tradovate", dlg.windowTitle())
        self.assertEqual(dlg.go.text(), "Import 8 trades")
        for row, key in zip(tick_rows(dlg), ONE_ACCOUNT):
            self.assert_row(dlg, row, key, symbol=EXPECTED[key]["symbol"][:-2])

    def test_tradovate_file_chosen_under_deepcharts_is_read_as_tradovate(self):
        dlg = self.open("tradovate_fills.csv", "deepcharts")
        self.assertIsNone(dlg.map_page)
        note = notes_on(dlg.preview_page)
        self.assertIn("Tradovate", note)
        self.assertIn("Tradovate", dlg.windowTitle())
        self.assertEqual(dlg.go.text(), "Import 9 trades")

    def test_unknown_file_under_tradovate_goes_to_the_mapping_with_a_note(self):
        dlg = self.open("wrong_format_bank_statement.csv", "tradovate")
        self.assertIs(dlg.stack.currentWidget(), dlg.map_page)
        self.assertIn("Tradovate", notes_on(dlg.map_page))
        self.assertFalse(dlg.to_preview.isEnabled(), "a bank statement has no symbol, size or prices")


# ==== after the review: flags, notes, ticks, accounts, Enter, the window's size ==============================

FILLS_HEAD = (SAMPLES / "tradovate_fills.csv").read_text("utf-8").splitlines()[0]


def fill_line(n: int, utc: str, side: str, qty, price, contract: str = "MNQZ6", account: str = A1) -> str:
    """One row of a Tradovate Fills report: fill number 7000001000<n>, `utc` like '2026-11-30 14:35:00'."""
    fid = 700000100000 + n
    return (f"{fid},{fid - 1},4470324,{utc}.000Z,{utc[:10]},{0 if side == 'Buy' else 1},{qty},{price},true,1000001,"
            f"{fid},{fid - 1},x,x,{account}, {side},{qty},{price},-2,0,0.25,{contract},{contract[:-2]},made up,0.5")


def fills_table(name: str, *rows: str) -> ti.Table:
    return ti.read_table("\r\n".join([FILLS_HEAD, *rows]) + "\r\n", name)


# MNQZ6: a buy whose quantity is missing (row 2), then buy 2 and sell 3. What can be read is long 2 from 1:35 am to
# 1:52 am Sydney time (14:35 and 14:52 UTC the day before), and the third contract sold leaves a short 1 open: the
# contract doesn't end flat and an unreadable row explains it, so the closed trade is in doubt.
# MGCG7 (rows 5 and 6) is an ordinary trade: long 1, 3650 -> 3655, 5 points x 1 x $10 = +$50.
DOUBT_ROWS = (fill_line(1, "2026-11-30 14:30:00", "Buy", "", 25590),
              fill_line(2, "2026-11-30 14:35:00", "Buy", 2, 25600),
              fill_line(3, "2026-11-30 14:52:00", "Sell", 3, 25630),
              fill_line(4, "2026-11-30 15:00:00", "Buy", 1, 3650, "MGCG7"),
              fill_line(5, "2026-11-30 15:10:00", "Sell", 1, 3655, "MGCG7"))

RESAVED = "opened and saved again in a spreadsheet"


def resaved_in_a_spreadsheet(file: str, ids: bool = True, seconds: bool = True) -> str:
    """The text of a sample as a spreadsheet leaves it: twelve-digit numbers as 7.00000E+11, times without seconds."""
    text = (SAMPLES / file).read_text("utf-8")
    if ids:
        text, n = re.subn(r"\b7000000\d{5}\b", "7.00000E+11", text)
        assert n, file
    if seconds:
        text, n = re.subn(r"(\d\d/\d\d/\d{4} \d\d:\d\d):\d\d", r"\1", text)
        assert n, file
    return text


class StatusColumn(DialogCase):
    def test_new_rows_say_new_and_have_no_reason(self):
        dlg = self.open("tradovate_fills.csv", "tradovate")
        for r in tick_rows(dlg):
            self.assertEqual(cell(dlg, r, C_STATUS), "New")
            self.assertEqual(dlg.rows.item(r, C_STATUS).toolTip(), "")

    def test_times_are_shown_without_seconds(self):
        dlg = self.open("tradovate_fills.csv", "tradovate")   # every fill in it has seconds (1:35:10 am ...)
        for r, key in zip(tick_rows(dlg), ORDERED):
            e = EXPECTED[key]
            later = "  (+1 day)" if key == "T6" else ""        # 11:50 pm -> 12:20 am
            self.assertEqual(cell(dlg, r, C_TIME), f"{clock12(e['time'])} → {clock12(e['exit_time'])}{later}", key)

    def test_a_position_still_open_says_so(self):
        dlg = self.open("tradovate_fills.csv", "tradovate")
        (row,) = [r for r in range(dlg.rows.rowCount()) if cell(dlg, r, C_SYMBOL) == "MGCG7" and tick_box(dlg, r) is None]
        self.assertEqual(cell(dlg, row, C_STATUS), "Still open")
        self.assertEqual(cell(dlg, row, C_TIME), "12:00 pm → still open")
        self.assertEqual((cell(dlg, row, C_EXIT), cell(dlg, row, C_PNL)), ("—", "—"))
        self.assertIn("still open", dlg.rows.item(row, C_STATUS).toolTip().lower())

    def test_rows_that_could_not_be_read(self):
        dlg = self.open("tradovate_fills.csv", "tradovate")
        bad = [r for r in range(dlg.rows.rowCount()) if cell(dlg, r, C_DATE).startswith("Row ")]
        self.assertEqual([(cell(dlg, r, C_DATE), cell(dlg, r, C_TIME), cell(dlg, r, C_STATUS)) for r in bad],
                         [("Row 26", "Couldn’t be read: no quantity", "Not imported"),
                          ("Row 27", "Couldn’t be read: has 3 columns, the header has 25", "Not imported")])
        self.assertEqual(bad, [dlg.rows.rowCount() - 2, dlg.rows.rowCount() - 1], "under the trades")
        for r in bad:
            self.assertEqual(dlg.rows.columnSpan(r, C_TIME), C_PNL - C_TIME + 1, "the reason runs across the row")
            self.assertIsNone(tick_box(dlg, r))
        self.assertIn("this row,is cut short", dlg.rows.item(bad[1], C_TIME).toolTip(), "the row itself is the tooltip")

    def test_exact_fills_are_named_by_the_date_and_time_of_the_journal_trade(self):
        first = self.import_file("tradovate_fills_first_two_days.csv", "tradovate")
        dlg = self.open("tradovate_fills.csv", "tradovate")
        t1 = ORDERED.index("T1")
        self.assertIn(candidate_at(dlg, t1).duplicate_of, first.trade_ids)
        self.assertEqual(cell(dlg, t1, C_STATUS), "Already in your journal")
        # T1 was saved as the trade of 1 December 2026, 01:35
        self.assertEqual(dlg.rows.item(t1, C_STATUS).toolTip(),
                         "Already in your journal: the trade of 1 Dec 2026, 1:35 am has these exact fills.")

    def test_a_hand_typed_twin_is_named_by_its_date_and_time(self):
        e = EXPECTED["T1"]
        symbol = ti.journal_symbol("MNQ", self.db.symbols(active_only=False))
        typed = self.db.save_trade(Trade(symbol=symbol, strategy="Pullback", trade_date=e["date"], trade_time=e["time"],
                                         entry_price=e["entry"], contracts=e["contracts"]))
        dlg = self.open("tradovate_fills.csv", "tradovate")
        t1 = ORDERED.index("T1")
        self.assertEqual(candidate_at(dlg, t1).duplicate_of, typed)
        self.assertEqual(cell(dlg, t1, C_STATUS), "Already in your journal")
        self.assertEqual(dlg.rows.item(t1, C_STATUS).toolTip(), "Already in your journal: the trade of 1 Dec 2026, "
                         "1:35 am has the same time, size and entry price.")

    def test_a_look_alike_is_named_by_its_date_and_time(self):
        symbol = ti.journal_symbol("MNQ", self.db.symbols(active_only=False))
        typed = self.db.save_trade(Trade(symbol=symbol, strategy="Pullback", trade_date="2026-12-01", trade_time="01:33"))
        dlg = self.open("tradovate_fills.csv", "tradovate")
        t1 = ORDERED.index("T1")
        self.assertEqual(candidate_at(dlg, t1).duplicate_of, typed)
        self.assertEqual(cell(dlg, t1, C_STATUS), "Looks like one you have")
        self.assertEqual(dlg.rows.item(t1, C_STATUS).toolTip(), "Looks like the trade of 1 Dec 2026, 1:33 am already "
                         "in your journal (same market, about the same time).")
        self.assertIn("1 look like duplicates", squash(dlg.summary.text()))
        self.assertIn("8 new", squash(dlg.summary.text()))


class TradesInDoubt(DialogCase):
    def open_doubt(self) -> ImportDialog:
        return self.open(fills_table("doubt.csv", *DOUBT_ROWS), "tradovate")

    def test_a_trade_after_an_unreadable_fill_arrives_unticked_and_says_why(self):
        dlg = self.open_doubt()
        self.assertEqual(dlg.rows.rowCount(), 4, "the trade in doubt, the open position, the MGCG7 trade, the bad row")
        self.assertEqual(tick_rows(dlg), [0, 2])
        self.assertEqual([cell(dlg, r, C_STATUS) for r in range(4)],
                         ["Check: may be wrong", "Still open", "New", "Not imported"])
        self.assertEqual((cell(dlg, 0, C_SYMBOL), cell(dlg, 0, C_SIDE), cell(dlg, 0, C_TIME)),
                         ("MNQZ6", "Long", "1:35 am → 1:52 am"))
        self.assertEqual(number(cell(dlg, 0, C_SIZE)), 2)
        self.assertAlmostEqual(number(cell(dlg, 0, C_PNL)), 120.0, delta=0.005)   # 30 points x 2 x $2 a point
        self.assertFalse(tick_box(dlg, 0).isChecked(), "a trade that may be wrong is not ticked for you")
        self.assertTrue(tick_box(dlg, 0).isEnabled(), "but it can be ticked")
        tip = dlg.rows.item(0, C_STATUS).toolTip()
        self.assertIn("row 2", tip, "it says which row couldn't be read")
        self.assertIn("may be wrong", tip)
        self.assertEqual(cell(dlg, 3, C_DATE), "Row 2")
        self.assertTrue(tick_box(dlg, 2).isChecked())
        self.assertAlmostEqual(number(cell(dlg, 2, C_PNL)), 50.0, delta=0.005)
        self.assertEqual(squash(dlg.summary.text()),
                         "5 rows → 2 trades · 1 new · 1 to check · 1 still open · 1 row couldn’t be read")
        self.assertEqual(dlg.go.text(), "Import 1 trade")
        self.assertEqual(dlg.select_all.text(), "Select all  (1 of 2 ticked)")
        self.assertEqual(dlg.select_all.checkState(), Qt.Checked, "every NEW trade is ticked")

    def test_select_all_never_ticks_a_trade_in_doubt(self):
        dlg = self.open_doubt()
        dlg.select_all.click()                                  # every new one was ticked -> none
        self.assertEqual(ticked(dlg), [])
        dlg.select_all.click()                                  # none -> every NEW one, and only those
        self.assertEqual(ticked(dlg), [2])
        self.assertEqual(dlg.go.text(), "Import 1 trade")
        tick_box(dlg, 0).click()                                # one by one it can be ticked
        self.assertEqual(ticked(dlg), [0, 2])
        self.assertEqual(dlg.select_all.text(), "Select all  (2 of 2 ticked)")
        self.assertEqual(dlg.go.text(), "Import 2 trades")
        dlg.select_all.click()                                  # all new ones are ticked: a click unticks everything
        self.assertEqual(ticked(dlg), [])
        self.assertEqual(dlg.select_all.checkState(), Qt.Unchecked)
        self.assertEqual(dlg.go.text(), "Import 0 trades")

    def test_a_ticked_trade_in_doubt_is_imported_without_a_question(self):
        dlg = self.open_doubt()
        tick_box(dlg, 0).click()
        tick_box(dlg, 2).click()
        self.assertEqual(dlg.go.text(), "Import 1 trade")
        dlg.go.click()
        pump()
        self.assertEqual(BOX.of("question") + BOX.of("warning"), [])
        self.assertIn("1 trade", BOX.text("information"))
        (t,) = self.db.trades()
        self.assertEqual((t.trade_date, t.trade_time, t.exit_time, t.contracts), ("2026-12-01", "01:35", "01:52", 2))
        self.assertEqual((t.entry_price, t.exit_price), (25600.0, 25630.0))

    # Picking an account and picking the first one again must not turn "Check: may be wrong" (unticked) into "New"
    # (ticked).
    def test_a_trade_in_doubt_is_still_in_doubt_after_the_accounts_were_changed_and_changed_back(self):
        first, second = [a.id for a in self.db.accounts()]
        symbol = ti.journal_symbol("MNQ", self.db.symbols(active_only=False))
        typed = self.db.save_trade(Trade(symbol=symbol, strategy="Pullback", account_id=second, trade_date="2026-12-01",
                                         trade_time="01:33"))   # a look-alike of the doubtful trade, on "50K"
        dlg = self.open_doubt()
        self.assertEqual(cell(dlg, 0, C_STATUS), "Check: may be wrong")
        box = dlg._account_boxes[A1]
        box.setCurrentIndex(box.findData(second))
        pump()
        self.assertEqual(cell(dlg, 0, C_STATUS), "Looks like one you have")
        self.assertEqual(candidate_at(dlg, 0).duplicate_of, typed)
        self.assertFalse(tick_box(dlg, 0).isChecked())
        box = dlg._account_boxes[A1]
        box.setCurrentIndex(box.findData(first))                # as it was when the window opened
        pump()
        self.assertEqual(cell(dlg, 0, C_STATUS), "Check: may be wrong", "the unreadable row is still unreadable")
        self.assertFalse(tick_box(dlg, 0).isChecked())
        self.assertIn("row 2", dlg.rows.item(0, C_STATUS).toolTip())
        self.assertEqual(dlg.go.text(), "Import 1 trade")
        self.assertIn("1 to check", squash(dlg.summary.text()))
        self.assertIn("1 new", squash(dlg.summary.text()))

    # Pressing Import re-checks every ticked trade, also one in doubt that you ticked yourself and that reached the
    # journal meanwhile.
    def test_a_ticked_trade_in_doubt_that_arrived_meanwhile_is_not_saved_twice(self):
        dlg = self.open_doubt()
        tick_box(dlg, 0).click()
        self.assertEqual(dlg.go.text(), "Import 2 trades")
        first = self.db.accounts()[0].id
        pv = ti.preview(fills_table("doubt.csv", *DOUBT_ROWS), "tradovate_fills", self.db, pc_offset=PC_OFFSET)
        for c in pv.candidates:
            c.include = c.status != ti.OPEN
        self.assertEqual(len(ti.save(self.db, pv.candidates, {A1: first}).trade_ids), 2)
        dlg.go.click()
        pump()
        self.assertEqual([k for k, _ in BOX.calls], ["information"])
        self.assertIn("2 of these trades were added", BOX.text("information"))
        self.assertEqual([cell(dlg, r, C_STATUS) for r in tick_rows(dlg)], ["Already in your journal"] * 2)
        self.assertEqual(ticked(dlg), [])
        self.assertEqual(dlg.go.text(), "Import 0 trades")
        self.assertEqual(len(self.db.trades()), 2)

    def test_with_only_a_trade_in_doubt_select_all_is_switched_off(self):
        dlg = self.open(fills_table("only-doubt.csv", *DOUBT_ROWS[:3]), "tradovate")
        self.assertEqual(tick_rows(dlg), [0])
        self.assertEqual(cell(dlg, 0, C_STATUS), "Check: may be wrong")
        self.assertFalse(dlg.select_all.isEnabled(), "there is no new trade for it to tick")
        self.assertEqual(dlg.select_all.checkState(), Qt.Unchecked)
        self.assertEqual(dlg.select_all.text(), "Select all  (0 of 1 ticked)")
        self.assertFalse(dlg.go.isEnabled())
        dlg.select_all.click()                                  # switched off: nothing happens
        self.assertEqual(ticked(dlg), [])
        tick_box(dlg, 0).click()
        self.assertEqual(dlg.go.text(), "Import 1 trade")
        self.assertTrue(dlg.go.isEnabled())
        self.assertEqual(dlg.select_all.text(), "Select all  (1 of 1 ticked)")
        self.assertEqual(dlg.select_all.checkState(), Qt.Unchecked, "ticked means every NEW trade is ticked")
        self.assertIn("0 new", squash(dlg.summary.text()))
        self.assertIn("1 to check", squash(dlg.summary.text()))


class SelectAllDetails(DialogCase):
    def test_the_label_counts_the_ticked_rows(self):
        dlg = self.open("tradovate_fills.csv", "tradovate")
        self.assertEqual(dlg.select_all.text(), "Select all  (9 of 9 ticked)")
        tick_box(dlg, 4).click()
        self.assertEqual(dlg.select_all.text(), "Select all  (8 of 9 ticked)")
        dlg.select_all.click()
        self.assertEqual(dlg.select_all.text(), "Select all  (9 of 9 ticked)")
        dlg.select_all.click()
        self.assertEqual(dlg.select_all.text(), "Select all  (0 of 9 ticked)")

    def test_a_click_while_every_new_trade_is_ticked_also_unticks_a_duplicate_ticked_by_hand(self):
        self.import_file("tradovate_fills_first_two_days.csv", "tradovate")   # T1, T9, T2, T3
        dlg = self.open("tradovate_fills.csv", "tradovate")
        self.assertEqual(dlg.select_all.text(), "Select all  (5 of 9 ticked)")
        t1 = ORDERED.index("T1")
        tick_box(dlg, t1).click()
        self.assertEqual(dlg.select_all.text(), "Select all  (6 of 9 ticked)")
        self.assertEqual(dlg.select_all.checkState(), Qt.Checked)
        dlg.select_all.click()
        self.assertEqual(ticked(dlg), [], "a second click unticks everything")
        dlg.select_all.click()
        self.assertEqual([ORDERED[r] for r in ticked(dlg)], ["T4", "T5", "T6", "T7", "T8"])
        self.assertFalse(tick_box(dlg, t1).isChecked(), "the duplicate is not ticked again by Select all")

    def test_it_is_switched_off_when_nothing_in_the_file_is_new(self):
        self.import_file("tradovate_fills.csv", "tradovate")
        dlg = self.open("tradovate_fills.csv", "tradovate")
        self.assertFalse(dlg.select_all.isEnabled())
        self.assertEqual(dlg.select_all.text(), "Select all  (0 of 9 ticked)")
        dlg.select_all.click()
        self.assertEqual(ticked(dlg), [])
        tick_box(dlg, 0).click()                                # a duplicate can still be ticked by hand
        self.assertEqual(dlg.go.text(), "Import 1 trade")
        self.assertEqual(dlg.select_all.text(), "Select all  (1 of 9 ticked)")
        self.assertFalse(dlg.select_all.isEnabled())


class WarningsAndRemarks(DialogCase):
    """The amber line (`warnings`) is only for what may make the trades wrong; routine remarks are a plain caption."""

    def test_the_two_lines_are_styled_differently(self):
        dlg = self.open("tradovate_fills.csv", "tradovate")
        self.assertEqual(dlg.warnings.objectName(), "overrideMark")
        self.assertEqual(dlg.notes.objectName(), "caption")
        self.assertFalse(hasattr(dlg, "account_rows"), "the account rows live in the options grid now")

    def test_a_contract_that_does_not_end_flat_is_a_warning(self):
        dlg = self.open("tradovate_fills.csv", "tradovate")     # the MGCG7 buy on 4 December is never closed
        self.assertFalse(dlg.warnings.isHidden())
        self.assertTrue(dlg.warnings.text().startswith("MGCG7 doesn’t end flat in this file"), dlg.warnings.text())
        self.assertEqual(dlg.warnings.text(), "\n".join(dlg.preview.parsed.notes))
        self.assertNotIn("MNQZ6", dlg.warnings.text(), "MNQZ6 ends flat")
        self.assertNotIn("left out", dlg.warnings.text(), "a routine remark is not a warning")

    def test_an_inactive_fill_left_out_is_only_a_remark(self):
        dlg = self.open("tradovate_fills.csv", "tradovate")
        self.assertFalse(dlg.notes.isHidden())
        self.assertEqual(dlg.notes.text(), "1 row that isn’t a live fill (inactive or repeated) left out.")

    def test_orders_that_never_filled_are_only_a_remark(self):
        dlg = self.open("tradovate_orders.csv", "tradovate")
        self.assertEqual(dlg.notes.text().splitlines(),
                         ["1 order that never filled (cancelled or rejected) left out. Stop and limit orders among "
                          "them were read for stop loss / take profit."] + dlg.preview.parsed.order_notes)
        self.assertNotIn("never filled", dlg.warnings.text())

    def test_a_file_read_as_another_source_is_only_a_remark(self):
        dlg = self.open("deepcharts.csv", "tradovate")
        self.assertEqual(dlg.notes.text(), "This is a DeepCharts file, not a Tradovate one, so it was read as that.")
        self.assertFalse(dlg.notes.isHidden())
        self.assertEqual(dlg.warnings.text(), "")
        self.assertTrue(dlg.warnings.isHidden(), "nothing in this file may make the trades wrong")

    def test_a_recognised_file_under_generic_is_only_a_remark(self):
        dlg = self.open("tradovate_fills.csv", "generic")
        self.assertEqual(dlg.notes.text().splitlines(),
                         ["Recognised as a Tradovate Fills report, so no mapping is needed.",
                          "1 row that isn’t a live fill (inactive or repeated) left out."])
        self.assertNotIn("Recognised", dlg.warnings.text())

    def test_nothing_to_say_shows_neither_line(self):
        dlg = self.open("tradovate_position_history.csv", "tradovate")
        self.assertTrue(dlg.warnings.isHidden())
        self.assertTrue(dlg.notes.isHidden())
        self.assertEqual((dlg.warnings.text(), dlg.notes.text()), ("", ""))

    def test_a_performance_report_warns_that_it_names_no_account(self):
        dlg = self.open("tradovate_performance.csv", "tradovate")
        self.assertFalse(dlg.warnings.isHidden())
        self.assertEqual(dlg.warnings.text(),
                         "Tradovate’s Performance report doesn’t say which account each trade was on. Download it "
                         "for one account at a time: the trades of two accounts in one file can’t be told apart.")
        self.assertTrue(dlg.notes.isHidden(), "it is a warning, not a routine remark")
        self.assertEqual(dlg.go.text(), "Import 8 trades")

    def test_an_unreadable_fill_that_explains_the_gap_is_flagged_on_the_trade_not_in_a_warning(self):
        dlg = self.open(fills_table("doubt.csv", *DOUBT_ROWS), "tradovate")
        self.assertNotIn("doesn’t end flat", dlg.warnings.text())
        self.assertTrue(dlg.warnings.isHidden())

    def test_a_report_re_saved_without_seconds_imports_with_a_warning(self):
        text = resaved_in_a_spreadsheet("tradovate_performance.csv", ids=False)   # fill numbers intact
        self.assertIn("12/01/2026 01:35,12/01/2026 01:52", text)
        dlg = self.open(ti.read_table(text, "performance-resaved.csv"), "tradovate")
        self.assertIs(dlg.stack.currentWidget(), dlg.preview_page)
        self.assertEqual(dlg.go.text(), "Import 8 trades")
        self.assertFalse(dlg.warnings.isHidden())
        self.assertIn(RESAVED, dlg.warnings.text())
        self.assertTrue(dlg.notes.isHidden(), "it is a warning, not a routine remark")
        self.assertEqual(cell(dlg, 0, C_TIME), "1:35 am → 1:52 am")

    def test_the_fallback_note_on_the_mapping_page_is_a_caption(self):
        dlg = self.open("deepcharts_old_layout.csv", "deepcharts")
        self.assertIs(dlg.stack.currentWidget(), dlg.map_page)
        self.assertIn("doesn’t match any DeepCharts export", dlg.fallback_note)
        labels = [w for w in dlg.map_page.findChildren(QLabel) if w.text() == dlg.fallback_note]
        self.assertEqual(len(labels), 1)
        self.assertEqual(labels[0].objectName(), "caption", "said plainly, not as an amber warning")
        self.assertFalse(labels[0].isHidden())
        self.assertTrue(labels[0].wordWrap())
        choose(field_box(dlg, "date"), "DT")
        for key, header in (("symbol", "Symbol"), ("qty", "Quantity"), ("entry_price", "Entry"),
                            ("exit_price", "Exit"), ("pnl", "ProfitLoss")):
            choose(field_box(dlg, key), header)
        dlg.to_preview.click()
        pump()
        self.assertNotIn(dlg.fallback_note, dlg.notes.text() + dlg.warnings.text(), "it was said on the first page")


class TimesInTheFile(DialogCase):
    def test_a_zone_the_file_states_is_plain_text(self):
        dlg = self.open("tradovate_fills.csv", "tradovate")
        self.assertFalse(dlg.zone_fixed.isHidden())
        self.assertEqual(dlg.zone_fixed.text(), "UTC")
        self.assertTrue(dlg.zone_box.isHidden(), "not a greyed-out box with one choice")
        self.assertFalse(dlg.zone_box.isEnabled())
        self.assertIs(type(dlg.zone_fixed), QLabel)

    def test_times_that_carry_their_own_offset_are_plain_text_too(self):
        text = NOVEMBER.replace("2026-11-10 10:00:00", "2026-11-10T10:00:00Z").replace("2026-11-10 10:30:00",
                                                                                         "2026-11-10T10:30:00Z")
        dlg = self.open(ti.read_table(text, "utc.csv"), "generic")
        dlg.to_preview.click()
        pump()
        self.assertFalse(dlg.zone_fixed.isHidden())
        self.assertEqual(dlg.zone_fixed.text(), "UTC")
        self.assertTrue(dlg.zone_box.isHidden())
        self.assertEqual(cell(dlg, 0, C_TIME), "9:00 pm → 9:30 pm")   # 10:00 UTC is 9:00 pm in Sydney (UTC+11)

    def test_a_guessed_zone_is_a_box_that_says_it_is_assumed(self):
        dlg = self.open("deepcharts.csv", "deepcharts")         # nothing in the file says which clock it used
        self.assertTrue(dlg.zone_fixed.isHidden())
        self.assertFalse(dlg.zone_box.isHidden())
        self.assertTrue(dlg.zone_box.isEnabled())
        texts = [dlg.zone_box.itemText(i) for i in range(dlg.zone_box.count())]
        self.assertEqual(texts[0], "Sydney time  (assumed)")
        self.assertEqual(dlg.zone_box.currentIndex(), 0)
        for other in texts[1:]:
            self.assertNotRegex(other, r"\((assumed|from the file)\)", "only the detected zone carries a remark")
            self.assertEqual(other, other.strip())
        self.assertNotIn("(detected)", " ".join(texts))

    def test_a_zone_worked_out_from_the_file_says_so(self):
        dlg = self.open("tradovate_orders.csv", "tradovate")
        self.assertTrue(dlg.zone_fixed.isHidden())
        self.assertFalse(dlg.zone_box.isHidden())
        texts = [dlg.zone_box.itemText(i) for i in range(dlg.zone_box.count())]
        self.assertEqual(texts[0], "UTC+11:00  (from the file)")
        for other in texts[1:]:
            self.assertNotRegex(other, r"\((assumed|from the file)\)")

    def test_a_tradovate_report_from_a_pc_on_sydney_time_is_read_as_sydney_time(self):
        """This PC's clock follows Sydney's all year (not the fixed +11:00 the other tests give it), so the times
        are Sydney time by name and a row from the other side of a daylight-saving change is not an hour out."""
        def sydney_pc(moment=None):
            zone = ZoneInfo("Australia/Sydney")
            at = datetime.fromtimestamp(moment, zone) if moment is not None else datetime.now(zone)
            return int(at.utcoffset().total_seconds() // 60)

        with mock.patch.object(ti, "pc_offset_minutes", sydney_pc):
            dlg = self.open("tradovate_orders.csv", "tradovate")
            self.assertTrue(dlg.zone_fixed.isHidden())
            self.assertFalse(dlg.zone_box.isHidden())
            self.assertTrue(dlg.zone_box.isEnabled(), "the PC's clock is still a guess: it can be corrected")
            texts = [dlg.zone_box.itemText(i) for i in range(dlg.zone_box.count())]
            self.assertEqual(texts[0], "Sydney time  (from the file)")
            self.assertEqual(len([t for t in texts if "Sydney" in t]), 1, "Sydney time is offered once")
            self.assertEqual(dlg.zone_box.currentIndex(), 0)
            self.assertEqual(dlg.zone_note.text(),
                             "Tradovate writes these times on the clock of the PC that downloads the file, and this "
                             "PC is on Sydney time (daylight saving included). Everything below is shown in Sydney "
                             "time, the way the journal stores times.")
            self.assertEqual(dlg.go.text(), "Import 9 trades")
            for row, key in zip(tick_rows(dlg), ORDERED):   # December: the same times a +11:00 PC gives
                self.assert_row(dlg, row, key)
            dlg.zone_box.setCurrentIndex(zone_index(dlg, "UTC"))
            pump()
            self.assertEqual(dlg.zone_box.itemText(0), "Sydney time  (from the file)")
            self.assertEqual(dlg.zone_note.text().split(".")[0], "Chosen by you")
            dlg.zone_box.setCurrentIndex(0)
            pump()
            self.assertIn("this PC is on Sydney time", dlg.zone_note.text())
            for row, key in zip(tick_rows(dlg), ORDERED):
                self.assert_row(dlg, row, key)
        self.assertEqual(BOX.calls, [])

    def test_after_another_zone_is_chosen_the_detected_one_keeps_its_remark(self):
        dlg = self.open("deepcharts.csv", "deepcharts")
        dlg.zone_box.setCurrentIndex(zone_index(dlg, "UTC"))
        pump()
        texts = [dlg.zone_box.itemText(i) for i in range(dlg.zone_box.count())]
        self.assertEqual(texts[0], "Sydney time  (assumed)")
        self.assertEqual(dlg.zone_box.currentText(), "UTC")
        self.assertTrue(dlg.zone_fixed.isHidden())


class KeptChoices(DialogCase):
    """What you ticked and the account you picked survive a rebuild of the preview."""

    def to_generic_preview(self) -> ImportDialog:
        dlg = self.open("generic_trades.csv", "generic")
        dlg.to_preview.click()
        pump()
        self.assertEqual(dlg.go.text(), "Import 9 trades")
        return dlg

    def test_back_to_columns_and_preview_again_keeps_the_ticks(self):
        dlg = self.to_generic_preview()
        for key in ("T2", "T6"):
            tick_box(dlg, ORDERED.index(key)).click()
        self.assertEqual(dlg.go.text(), "Import 7 trades")
        dlg.back.click()
        pump()
        dlg.to_preview.click()
        pump()
        self.assertEqual([ORDERED[r] for r in tick_rows(dlg) if not tick_box(dlg, r).isChecked()], ["T2", "T6"])
        self.assertEqual(dlg.go.text(), "Import 7 trades")
        self.assertEqual(dlg.select_all.text(), "Select all  (7 of 9 ticked)")

    def test_back_to_columns_and_preview_again_keeps_the_accounts(self):
        first, second = [a.id for a in self.db.accounts()]
        dlg = self.to_generic_preview()
        box = dlg._account_boxes[A2]
        self.assertEqual(box.currentData(), first)
        box.setCurrentIndex(box.findData(second))
        dlg.back.click()
        pump()
        dlg.to_preview.click()
        pump()
        self.assertEqual(dlg._account_boxes[A2].currentData(), second)
        self.assertEqual(dlg._account_boxes[A1].currentData(), first)
        dlg.go.click()
        pump()
        for key, t in by_key(self.db).items():
            self.assertEqual(t.account_id, second if EXPECTED[key]["account"] == A2 else first, key)

    def test_a_tick_put_on_a_duplicate_survives_a_change_of_zone(self):
        self.import_file("tradovate_orders.csv", "tradovate")
        dlg = self.open("tradovate_orders.csv", "tradovate")
        self.assertEqual(ticked(dlg), [])
        t3 = ORDERED.index("T3")
        tick_box(dlg, t3).click()
        dlg.zone_box.setCurrentIndex(zone_index(dlg, "Sydney"))   # the same clock under its other name
        pump()
        self.assertEqual(ticked(dlg), [t3], "the duplicate ticked by hand is still ticked, the others still not")
        self.assertEqual(dlg.go.text(), "Import 1 trade")

    def test_the_account_boxes_sit_in_the_same_grid_as_the_zone(self):
        dlg = self.open("tradovate_fills.csv", "tradovate")
        grid = dlg.options
        self.assertIs(grid.itemAtPosition(0, 1).widget(), dlg.zone_box)
        self.assertEqual(list(dlg._account_boxes), [A1, A2])
        for r, name in enumerate((A1, A2), start=1):
            self.assertIs(grid.itemAtPosition(r, 1).widget(), dlg._account_boxes[name])
            self.assertIn(name, grid.itemAtPosition(r, 0).widget().full_text())
        orders = self.open("tradovate_orders.csv", "tradovate")
        orders.zone_box.setCurrentIndex(zone_index(orders, "UTC"))
        pump()
        self.assertEqual(len(account_rows(orders)), 2, "a rebuild leaves exactly one row per account on the form")
        self.assertEqual(orders.options.count(), 4 + 2 * 2, "label, box, plain text and note for the zone + 2 rows")


class AccountsAndDuplicates(DialogCase):
    def typed(self, account_id: int, **fields) -> int:
        symbol = ti.journal_symbol("MNQ", self.db.symbols(active_only=False))
        return self.db.save_trade(Trade(symbol=symbol, strategy="Pullback", account_id=account_id, **fields))

    def test_a_look_alike_on_another_account_is_not_a_duplicate_until_that_account_is_picked(self):
        first, second = [a.id for a in self.db.accounts()]
        typed = self.typed(second, trade_date="2026-12-01", trade_time="01:33")   # two minutes before T1, on "50K"
        dlg = self.open("tradovate_fills.csv", "tradovate")
        t1, t5 = ORDERED.index("T1"), ORDERED.index("T5")
        self.assertEqual(dlg._account_boxes[A1].currentData(), first)
        self.assertEqual(cell(dlg, t1, C_STATUS), "New", "T1 goes to the 25K account; the look-alike is on the 50K one")
        self.assertEqual(dlg.go.text(), "Import 9 trades")
        tick_box(dlg, t5).click()                               # a tick of your own, to be kept
        self.assertEqual(dlg.go.text(), "Import 8 trades")

        box = dlg._account_boxes[A1]
        box.setCurrentIndex(box.findData(second))               # now T1 would be saved beside its look-alike
        pump()
        self.assertEqual(cell(dlg, t1, C_STATUS), "Looks like one you have")
        self.assertEqual(candidate_at(dlg, t1).duplicate_of, typed)
        self.assertFalse(tick_box(dlg, t1).isChecked())
        self.assertFalse(tick_box(dlg, t5).isChecked(), "your own untick is kept")
        self.assertEqual(dlg.go.text(), "Import 7 trades")
        self.assertIn("8 new", squash(dlg.summary.text()))
        self.assertIn("1 look like duplicates", squash(dlg.summary.text()))
        self.assertEqual([ORDERED[r] for r in tick_rows(dlg) if cell(dlg, r, C_STATUS) != "New"], ["T1"])

        box = dlg._account_boxes[A1]
        box.setCurrentIndex(box.findData(first))                # and back: no longer a duplicate
        pump()
        self.assertEqual(cell(dlg, t1, C_STATUS), "New")
        self.assertIsNone(candidate_at(dlg, t1).duplicate_of)
        self.assertTrue(tick_box(dlg, t1).isChecked(), "new again, so ticked again")
        self.assertFalse(tick_box(dlg, t5).isChecked())
        self.assertEqual(dlg.go.text(), "Import 8 trades")
        self.assertIn("9 new", squash(dlg.summary.text()))
        self.assertNotIn("duplicate", squash(dlg.summary.text()))
        self.assertEqual(len(self.db.trades()), 1, "choosing an account saves nothing")

    def test_the_other_account_in_the_file_is_checked_against_its_own_choice(self):
        first, second = [a.id for a in self.db.accounts()]
        self.typed(second, trade_date="2026-12-01", trade_time="01:36")   # the very minute of T9 (and 1 after T1)
        dlg = self.open("tradovate_fills.csv", "tradovate")
        self.assertEqual([cell(dlg, r, C_STATUS) for r in tick_rows(dlg)], ["New"] * 9, "both go to 25K at first")
        box = dlg._account_boxes[A2]                            # T9's account -> 50K
        box.setCurrentIndex(box.findData(second))
        pump()
        self.assertEqual([ORDERED[r] for r in tick_rows(dlg) if cell(dlg, r, C_STATUS) != "New"], ["T9"])
        self.assertEqual(dlg.go.text(), "Import 8 trades")

    def test_exact_fills_are_duplicates_whatever_account_is_picked(self):
        first, second = [a.id for a in self.db.accounts()]
        self.import_file("tradovate_fills_first_two_days.csv", "tradovate")   # all four saved to the first account
        self.assertEqual({t.account_id for t in self.db.trades()}, {first})
        dlg = self.open("tradovate_fills.csv", "tradovate")
        for name in (A1, A2):
            box = dlg._account_boxes[name]
            box.setCurrentIndex(box.findData(second))
            pump()
        flagged = [r for r in tick_rows(dlg) if cell(dlg, r, C_STATUS) != "New"]
        self.assertEqual([ORDERED[r] for r in flagged], ["T1", "T9", "T2", "T3"])
        for r in flagged:
            self.assertEqual(cell(dlg, r, C_STATUS), "Already in your journal")
            self.assertFalse(tick_box(dlg, r).isChecked())
        self.assertEqual(dlg.go.text(), "Import 5 trades")


class CopiedAccountsAndOtherClocks(DialogCase):
    def test_a_file_without_an_account_column_is_imported_once_for_each_copied_account(self):
        first, second = [a.id for a in self.db.accounts()]
        self.assertEqual(len(self.import_file("deepcharts.csv", "deepcharts").trade_ids), 8)
        self.assertEqual({t.account_id for t in self.db.trades()}, {first})
        dlg = self.open("deepcharts.csv", "deepcharts")
        self.assertEqual([cell(dlg, r, C_STATUS) for r in tick_rows(dlg)], ["Already in your journal"] * 8)
        self.assertEqual(dlg.go.text(), "Import 0 trades")
        box = dlg._account_boxes[""]
        box.setCurrentIndex(box.findData(second))               # the same trades, copied to the 50K account?
        pump()
        # was a bug: all eight came back "New" and ticked, so one click saved the file a second time
        self.assertEqual([cell(dlg, r, C_STATUS) for r in tick_rows(dlg)], ["Looks like one you have"] * 8)
        self.assertEqual(ticked(dlg), [])
        self.assertEqual(dlg.go.text(), "Import 0 trades")
        self.assertFalse(dlg.go.isEnabled())
        self.assertIn("8 look like duplicates", squash(dlg.summary.text()))
        for r in tick_rows(dlg):
            tip = dlg.rows.item(r, C_STATUS).toolTip()
            self.assertTrue(tip.startswith("These exact fills are already on the trade of "), tip)
            self.assertTrue(tip.endswith(", on another account: tick this one only if it is that trade copied to "
                                         "the account chosen here."), tip)
        dlg.select_all.click()                                  # never ticks a flagged trade
        self.assertEqual(ticked(dlg), [])
        for r in tick_rows(dlg):                                # they are the copied account's own: tick each
            tick_box(dlg, r).click()
        self.assertEqual(dlg.go.text(), "Import 8 trades")
        BOX.answer = QMessageBox.Yes
        dlg.go.click()
        pump()
        self.assertIn("8 of the ticked trades", BOX.text("question"))
        self.assertEqual(BOX.of("warning"), [])
        self.assertIn("8 trades", BOX.text("information"))
        self.assertEqual(dlg.saved.failed, [])
        copies = [t for t in self.db.trades() if t.account_id == second]
        self.assertEqual((len(copies), len(self.db.trades())), (8, 16))
        for t in copies:
            self.assertTrue(self.db.trade_fills(t.id), f"{t.trade_date} {t.trade_time}: saved without its fills")
        BOX.reset()
        for account_id in (second, first):                      # and from now on each account knows its own
            again = self.open("deepcharts.csv", "deepcharts")
            box = again._account_boxes[""]
            box.setCurrentIndex(box.findData(account_id))
            pump()
            self.assertEqual([cell(again, r, C_STATUS) for r in tick_rows(again)], ["Already in your journal"] * 8)
            self.assertEqual(again.go.text(), "Import 0 trades")

    def test_a_performance_report_is_the_same_trades_whatever_the_account_box_says(self):
        """Was a bug: its keys are Tradovate's own fill numbers, yet with the box on another account the trades came
        back "New" and ticked, and Import saved them all a second time."""
        first, second = [a.id for a in self.db.accounts()]
        self.assertEqual(len(self.import_file("tradovate_fills.csv", "tradovate").trade_ids), 9)
        count = len(self.db.trades())
        dlg = self.open("tradovate_performance.csv", "tradovate")
        for account_id in (second, first, second):
            box = dlg._account_boxes[""]
            box.setCurrentIndex(box.findData(account_id))
            pump()
            self.assertEqual([cell(dlg, r, C_STATUS) for r in tick_rows(dlg)], ["Already in your journal"] * 8)
            self.assertEqual(ticked(dlg), [])
            self.assertEqual(dlg.go.text(), "Import 0 trades")
            self.assertFalse(dlg.go.isEnabled())
        self.assertEqual(len(self.db.trades()), count)

    def test_the_orders_report_on_another_clock_is_not_offered_as_new_after_the_fills_report(self):
        self.assertEqual(len(self.import_file("tradovate_fills.csv", "tradovate").trade_ids), 9)
        dlg = self.open("tradovate_orders.csv", "tradovate")
        self.assertEqual([cell(dlg, r, C_STATUS) for r in tick_rows(dlg)], ["Already in your journal"] * 9)
        dlg.zone_box.setCurrentIndex(zone_index(dlg, "UTC"))    # the wrong clock: every time is hours out
        pump()
        self.assertEqual([cell(dlg, r, C_STATUS) for r in tick_rows(dlg)], ["Looks like one you have"] * 9)
        self.assertEqual(ticked(dlg), [])
        self.assertEqual(dlg.go.text(), "Import 0 trades")
        self.assertIn("9 look like duplicates", squash(dlg.summary.text()))
        for r in tick_rows(dlg):
            tip = dlg.rows.item(r, C_STATUS).toolTip()
            self.assertTrue(tip.startswith("The order number matches the trade of "), tip)
            self.assertTrue(tip.endswith("hours: check the “Times in the file” box."), tip)

    def test_a_trade_hours_away_on_an_assumed_clock_is_flagged_until_a_zone_is_chosen(self):
        first = self.db.accounts()[0].id
        symbol = ti.journal_symbol("MNQ", self.db.symbols(active_only=False))
        typed = self.db.save_trade(Trade(symbol=symbol, strategy="Pullback", account_id=first, trade_date="2026-12-01",
                                         trade_time="17:35", entry_price=25600.0, contracts=2.0))   # T1, 16 hours on
        dlg = self.open("deepcharts.csv", "deepcharts")
        self.assertIn("(assumed)", dlg.zone_box.currentText())
        flagged = [r for r in tick_rows(dlg) if cell(dlg, r, C_STATUS) != "New"]
        self.assertEqual([ONE_ACCOUNT[tick_rows(dlg).index(r)] for r in flagged], ["T1"])
        self.assertEqual(cell(dlg, flagged[0], C_STATUS), "Looks like one you have")
        self.assertEqual(candidate_at(dlg, flagged[0]).duplicate_of, typed)
        self.assertFalse(tick_box(dlg, flagged[0]).isChecked())
        self.assertEqual(dlg.rows.item(flagged[0], C_STATUS).toolTip(),
                         "Looks like the trade of 1 Dec 2026, 5:35 pm already in your journal, but about 16 hours "
                         "apart: check the “Times in the file” box.")
        self.assertEqual(dlg.go.text(), "Import 7 trades")
        dlg.zone_box.setCurrentIndex(zone_index(dlg, "UTC"))    # a clock you chose yourself is not second-guessed
        pump()
        self.assertEqual([cell(dlg, r, C_STATUS) for r in tick_rows(dlg)], ["New"] * 8)
        self.assertIsNone(candidate_at(dlg, flagged[0]).duplicate_of)
        # was a bug: the flag went but its untick stayed, so the trade now shown as New was silently left out
        self.assertEqual(ticked(dlg), tick_rows(dlg))
        self.assertEqual(dlg.go.text(), "Import 8 trades")
        self.assertEqual(dlg.select_all.text(), "Select all  (8 of 8 ticked)")

    def test_a_flag_that_comes_with_another_clock_unticks_and_one_that_goes_ticks_again(self):
        first = self.db.accounts()[0].id
        symbol = ti.journal_symbol("MNQ", self.db.symbols(active_only=False))
        self.db.save_trade(Trade(symbol=symbol, strategy="Pullback", account_id=first, trade_date="2026-12-01",
                                 trade_time="17:35", entry_price=25600.0, contracts=2.0))
        dlg = self.open("deepcharts.csv", "deepcharts")
        t1, t2 = ONE_ACCOUNT.index("T1"), ONE_ACCOUNT.index("T2")
        assumed = dlg.zone_box.currentIndex()
        tick_box(dlg, tick_rows(dlg)[t2]).click()               # an untick of your own, on a trade that stays New
        self.assertEqual(dlg.go.text(), "Import 6 trades")
        dlg.zone_box.setCurrentIndex(zone_index(dlg, "UTC"))
        pump()
        self.assertEqual([r for r in tick_rows(dlg) if not tick_box(dlg, r).isChecked()], [tick_rows(dlg)[t2]],
                         "T1 is New on this clock and ticked again; your own untick of T2 is kept")
        self.assertEqual(dlg.go.text(), "Import 7 trades")
        dlg.zone_box.setCurrentIndex(assumed)                   # back on the assumed clock T1 is a look-alike again
        pump()
        self.assertEqual(cell(dlg, tick_rows(dlg)[t1], C_STATUS), "Looks like one you have")
        self.assertEqual([r for r in tick_rows(dlg) if not tick_box(dlg, r).isChecked()],
                         [tick_rows(dlg)[t1], tick_rows(dlg)[t2]])
        self.assertEqual(dlg.go.text(), "Import 6 trades")

    def test_a_duplicate_you_ticked_yourself_stays_ticked_while_it_stays_a_duplicate(self):
        self.assertEqual(len(self.import_file("tradovate_fills.csv", "tradovate").trade_ids), 9)
        dlg = self.open("tradovate_orders.csv", "tradovate")
        tick_box(dlg, tick_rows(dlg)[0]).click()                # "I want this one twice"
        self.assertEqual(dlg.go.text(), "Import 1 trade")
        dlg.zone_box.setCurrentIndex(zone_index(dlg, "UTC"))    # still flagged on this clock (for another reason)
        pump()
        self.assertEqual([cell(dlg, r, C_STATUS) for r in tick_rows(dlg)], ["Looks like one you have"] * 9)
        self.assertEqual(ticked(dlg), [tick_rows(dlg)[0]])
        self.assertEqual(dlg.go.text(), "Import 1 trade")


class EnterAndDefaultButtons(DialogCase):
    def test_import_is_the_default_button_on_the_preview(self):
        dlg = self.open("tradovate_fills.csv", "tradovate")
        self.assertTrue(dlg.go.isDefault())
        self.assertFalse(dlg.cancel.isDefault())
        self.assertFalse(dlg.cancel.autoDefault(), "Cancel never becomes the Enter button by getting the focus")
        self.assertFalse(dlg.back.autoDefault())

    def test_preview_is_the_default_button_on_the_mapping_page(self):
        dlg = self.open("generic_trades.csv", "generic")
        self.assertTrue(dlg.to_preview.isDefault())
        self.assertFalse(dlg.go.isDefault())
        self.assertFalse(dlg.map_cancel.isDefault())
        self.assertFalse(dlg.map_cancel.autoDefault())
        dlg.to_preview.click()
        pump()
        self.assertTrue(dlg.go.isDefault())
        self.assertFalse(dlg.to_preview.isDefault())
        dlg.back.click()
        pump()
        self.assertTrue(dlg.to_preview.isDefault(), "back on the first page, Enter is Preview again")
        self.assertFalse(dlg.go.isDefault())

    def test_enter_goes_to_the_preview_and_then_imports(self):
        dlg = self.open("generic_trades.csv", "generic")
        QTest.keyClick(dlg, Qt.Key_Return)
        pump()
        self.assertIs(dlg.stack.currentWidget(), dlg.preview_page)
        self.assertFalse(dlg.isHidden(), "Enter on the first page did not cancel")
        self.assertEqual(BOX.calls, [])
        self.assertEqual(self.db.trades(), [], "and did not import yet")
        QTest.keyClick(dlg, Qt.Key_Return)
        pump()
        self.assertIn("9 trades", BOX.text("information"))
        self.assertEqual(len(self.db.trades()), 9)
        self.assertEqual(dlg.result(), QDialog.Accepted)

    def test_enter_does_nothing_while_columns_are_still_to_choose(self):
        dlg = self.open("generic_fills_semicolon.csv", "generic")
        self.assertFalse(dlg.to_preview.isEnabled())
        for key in (Qt.Key_Return, Qt.Key_Enter):
            QTest.keyClick(dlg, key)
            pump()
        self.assertIs(dlg.stack.currentWidget(), dlg.map_page)
        self.assertFalse(dlg.isHidden(), "Enter is never Cancel")
        self.assertNotEqual(dlg.result(), QDialog.Accepted)
        self.assertEqual(BOX.calls, [])

    def test_enter_does_nothing_when_nothing_is_ticked(self):
        self.import_file("tradovate_fills.csv", "tradovate")
        before = snapshot(self.db)
        dlg = self.open("tradovate_fills.csv", "tradovate")
        self.assertFalse(dlg.go.isEnabled())
        QTest.keyClick(dlg, Qt.Key_Return)
        pump()
        self.assertFalse(dlg.isHidden())
        self.assertEqual(BOX.calls, [])
        self.assertEqual(snapshot(self.db), before)

    def test_enter_on_the_preview_imports_what_is_ticked(self):
        dlg = self.open("tradovate_fills.csv", "tradovate")
        tick_box(dlg, ORDERED.index("T2")).click()
        QTest.keyClick(dlg, Qt.Key_Enter)                       # the key on the number pad
        pump()
        self.assertEqual(len(self.db.trades()), 8)
        self.assertNotIn("T2", by_key(self.db))


class SwitchingTheKindOfRow(DialogCase):
    def test_columns_already_picked_stay_picked(self):
        dlg = self.open("generic_trades.csv", "generic")
        self.assertEqual(field_box(dlg, "symbol").currentData(), "Instrument")
        choose(field_box(dlg, "symbol"), "Comment")             # not what the journal would guess
        choose(field_box(dlg, "date"), "Closed")
        field_box(dlg, "account").setCurrentIndex(0)            # (none), on purpose
        dlg.kind.setCurrentIndex(dlg.kind.findData(ti.KIND_FILLS))
        pump()
        self.assertEqual(field_box(dlg, "symbol").currentData(), "Comment")
        self.assertEqual(field_box(dlg, "date").currentData(), "Closed")
        self.assertEqual(field_box(dlg, "account").currentData(), "", "a field emptied on purpose is not guessed again")
        self.assertEqual(field_box(dlg, "side").currentData(), "Direction")
        self.assertEqual(field_box(dlg, "qty").currentData(), "Size")
        self.assertEqual(field_box(dlg, "price").currentData(), "", "the fields only this kind has start from a guess")
        dlg.kind.setCurrentIndex(dlg.kind.findData(ti.KIND_TRADES))
        pump()
        self.assertEqual(field_box(dlg, "symbol").currentData(), "Comment")
        self.assertEqual(field_box(dlg, "date").currentData(), "Closed")
        self.assertEqual(field_box(dlg, "account").currentData(), "")
        self.assertEqual(field_box(dlg, "entry_price").currentData(), "Entry Price")
        self.assertEqual(field_box(dlg, "exit_price").currentData(), "Exit Price")
        self.assertEqual(dlg._current_mapping()["cols"]["symbol"], "Comment")


class ImportChecksTheJournalAgain(DialogCase):
    """The journal can change while the window is open (the screenshot import): Import looks once more."""

    def meanwhile(self, only: str | None = None) -> ti.Saved:
        """The same file reaches the journal by another road while the window is open (all of it, or one trade)."""
        first = self.db.accounts()[0].id
        pv = ti.preview(ti.read_table(SAMPLES / "tradovate_fills.csv"), "tradovate_fills", self.db, pc_offset=PC_OFFSET)
        if only is not None:
            e = EXPECTED[only]
            for c in pv.candidates:
                c.include = (c.status == ti.NEW and c.trade_date == e["date"]
                             and f"{c.entry_at:%H:%M}" == e["time"] and c.contracts == e["contracts"])
            self.assertEqual(sum(c.include for c in pv.candidates), 1)
        return ti.save(self.db, pv.candidates, {A1: first, A2: first})

    def test_trades_that_arrived_meanwhile_are_flagged_and_nothing_is_saved(self):
        dlg = self.open("tradovate_fills.csv", "tradovate")
        self.assertEqual(dlg.go.text(), "Import 9 trades")
        there = self.meanwhile()
        self.assertEqual(len(there.trade_ids), 9)
        before, copies = snapshot(self.db), safety_copies()
        dlg.go.click()
        pump()
        self.assertEqual([k for k, _ in BOX.calls], ["information"], "one message, and no question")
        text = BOX.text("information")
        self.assertIn("9 of these trades were added to your journal while this window was open", text)
        self.assertIn("press Import again", text)
        self.assertEqual(snapshot(self.db), before, "nothing was saved")
        self.assertEqual(safety_copies(), copies)
        self.assertIsNone(dlg.saved)
        self.assertNotEqual(dlg.result(), QDialog.Accepted)
        self.assertFalse(dlg.isHidden(), "the window stays open")
        for r in tick_rows(dlg):
            self.assertEqual(cell(dlg, r, C_STATUS), "Already in your journal", ORDERED[r])
            self.assertFalse(tick_box(dlg, r).isChecked())
            self.assertIn("has these exact fills", dlg.rows.item(r, C_STATUS).toolTip())
        self.assertEqual({candidate_at(dlg, r).duplicate_of for r in tick_rows(dlg)}, set(there.trade_ids))
        self.assertEqual(dlg.go.text(), "Import 0 trades")
        self.assertFalse(dlg.go.isEnabled())
        self.assertFalse(dlg.select_all.isEnabled())
        self.assertEqual(dlg.select_all.text(), "Select all  (0 of 9 ticked)")
        self.assertIn("0 new", squash(dlg.summary.text()))
        self.assertIn("9 already in your journal", squash(dlg.summary.text()))
        self.assertIsNone(QApplication.overrideCursor())

    def test_one_that_arrived_meanwhile_holds_back_the_whole_import_once(self):
        dlg = self.open("tradovate_fills.csv", "tradovate")
        there = self.meanwhile("T4")
        self.assertEqual(len(there.trade_ids), 1)
        dlg.go.click()
        pump()
        self.assertEqual([k for k, _ in BOX.calls], ["information"])
        self.assertIn("1 of these trades was added to your journal while this window was open, so it is now flagged",
                      BOX.text("information"))
        self.assertIsNone(dlg.saved)
        self.assertEqual([t.id for t in self.db.trades()], there.trade_ids, "none of the other eight was saved yet")
        t4 = ORDERED.index("T4")
        self.assertEqual([r for r in tick_rows(dlg) if cell(dlg, r, C_STATUS) != "New"], [t4])
        self.assertEqual(candidate_at(dlg, t4).duplicate_of, there.trade_ids[0])
        self.assertFalse(tick_box(dlg, t4).isChecked())
        self.assertEqual(dlg.go.text(), "Import 8 trades")
        self.assertTrue(dlg.go.isEnabled())
        BOX.reset()
        dlg.go.click()                                          # checked, pressed again: the rest goes in
        pump()
        self.assertEqual([k for k, _ in BOX.calls], ["information"])
        self.assertIn("Imported 8 trades", BOX.text("information"))
        self.assertEqual(len(dlg.saved.trade_ids), 8)
        self.assertEqual(len(self.db.trades()), 9)
        self.assertEqual(set(by_key(self.db)), set(EXPECTED))
        self.assertEqual(dlg.result(), QDialog.Accepted)

    def test_an_unticked_trade_that_arrived_meanwhile_does_not_hold_anything_back(self):
        dlg = self.open("tradovate_fills.csv", "tradovate")
        tick_box(dlg, ORDERED.index("T4")).click()              # not wanted from this file
        self.meanwhile("T4")
        dlg.go.click()
        pump()
        self.assertEqual([k for k, _ in BOX.calls], ["information"])
        self.assertIn("Imported 8 trades", BOX.text("information"))
        self.assertEqual(len(self.db.trades()), 9)

    def test_a_failure_while_saving_is_reported_and_the_window_stays_open(self):
        dlg = self.open("tradovate_fills.csv", "tradovate")
        before, real = snapshot(self.db), ti.save

        def locked(*args, **kwargs):
            raise RuntimeError("database is locked")

        ti.save = locked
        self.addCleanup(setattr, ti, "save", real)
        dlg.go.click()
        pump()
        self.assertEqual([k for k, _ in BOX.calls], ["warning"])
        self.assertIn("Nothing was imported", BOX.text("warning"))
        self.assertIn("database is locked", BOX.text("warning"))
        self.assertIsNone(dlg.saved)
        self.assertNotEqual(dlg.result(), QDialog.Accepted)
        self.assertFalse(dlg.isHidden())
        self.assertEqual(snapshot(self.db), before)
        self.assertEqual(dlg.go.text(), "Import 9 trades")
        self.assertTrue(dlg.go.isEnabled(), "it can be tried again")
        self.assertIsNone(QApplication.overrideCursor(), "the busy cursor is put back")
        ti.save = real
        BOX.reset()
        dlg.go.click()
        pump()
        self.assertIn("Imported 9 trades", BOX.text("information"))
        self.assertEqual(len(self.db.trades()), 9)

    def test_saved_is_set_even_when_remembering_the_choices_fails(self):
        dlg = self.open("tradovate_fills.csv", "tradovate")
        real = ti.remember_accounts

        def broken(*args, **kwargs):
            raise RuntimeError("settings table is locked")

        ti.remember_accounts = broken
        self.addCleanup(setattr, ti, "remember_accounts", real)
        dlg.go.click()
        pump()
        self.assertIsNotNone(dlg.saved, "the journal has changed: the caller must hear about it")
        self.assertEqual(len(dlg.saved.trade_ids), 9)
        self.assertEqual(len(self.db.trades()), 9)
        self.assertIn("Imported 9 trades", BOX.text("information"))
        self.assertIn("Couldn’t be remembered for next time: the account you chose.",
                      BOX.text("information").splitlines(), "it is not kept quiet")
        self.assertEqual(BOX.of("warning"), [])
        self.assertEqual(dlg.result(), QDialog.Accepted)
        self.assertIsNone(QApplication.overrideCursor())

    def test_saved_is_set_before_the_result_message_is_shown(self):
        dlg = self.open("tradovate_fills.csv", "tradovate")
        seen = []
        real = QMessageBox.__dict__["information"]

        def information(*args, **kwargs):
            seen.append(None if dlg.saved is None else len(dlg.saved.trade_ids))
            return QMessageBox.Ok

        QMessageBox.information = staticmethod(information)
        self.addCleanup(setattr, QMessageBox, "information", real)
        dlg.go.click()
        pump()
        self.assertEqual(seen, [9])


class NothingIsKeptQuiet(DialogCase):
    """The result message: whatever went wrong around a finished import is said in it."""

    def breaking(self, owner, name: str, error: Exception, only=lambda *args: True):
        """owner.name raises `error` (for the calls `only` picks) until the test is over."""
        real = getattr(owner, name)

        def broken(*args, **kwargs):
            if only(*args):
                raise error
            return real(*args, **kwargs)

        setattr(owner, name, broken)
        if isinstance(owner, Database):
            self.addCleanup(owner.__dict__.pop, name, None)
        else:
            self.addCleanup(setattr, owner, name, real)

    def test_a_clean_import_says_nothing_more(self):
        dlg = self.open("tradovate_fills.csv", "tradovate")
        dlg.go.click()
        pump()
        self.assertIsNotNone(dlg.saved.backup, "the safety copy was made")
        text = BOX.text("information")
        self.assertEqual(len(text.splitlines()), 2, text)
        self.assertNotIn("safety copy", text)
        self.assertNotIn("remembered", text)
        self.assertNotIn("Couldn’t", text)

    def test_a_safety_copy_that_could_not_be_made_is_said_plainly(self):
        dlg = self.open("tradovate_fills.csv", "tradovate")
        copies = safety_copies()
        real = ti.backup_before
        ti.backup_before = lambda db: None   # what it returns when the copy fails (a full disk, a locked folder)
        self.addCleanup(setattr, ti, "backup_before", real)
        dlg.go.click()
        pump()
        self.assertEqual(safety_copies(), copies)
        self.assertIsNone(dlg.saved.backup)
        self.assertEqual(len(dlg.saved.trade_ids), 9, "the import itself is not stopped")
        self.assertEqual(BOX.of("information"), [], "not reported as a clean import")
        text = BOX.text("warning")
        self.assertIn("Imported 9 trades", text)
        self.assertIn("No safety copy of your journal could be made before this import.", text.splitlines())
        self.assertEqual(dlg.result(), QDialog.Accepted)

    def test_no_safety_copy_is_missed_when_nothing_was_saved(self):
        dlg = self.open("tradovate_fills.csv", "tradovate")
        self.breaking(self.db, "save_trade", RuntimeError("disk full"))
        real = ti.backup_before
        ti.backup_before = lambda db: None
        self.addCleanup(setattr, ti, "backup_before", real)
        dlg.go.click()
        pump()
        text = BOX.text("warning")
        self.assertIn("Imported 0 trades", text)
        self.assertNotIn("safety copy", text, "the journal's trades are as they were: there was nothing to copy for")
        self.assertEqual(text.count("disk full"), 9)

    def test_a_mapping_that_could_not_be_remembered_is_mentioned(self):
        dlg = self.open("generic_trades.csv", "generic")
        dlg.to_preview.click()
        pump()
        self.breaking(ti, "remember_mapping", RuntimeError("settings table is locked"))
        dlg.go.click()
        pump()
        self.assertIsNotNone(dlg.saved)
        self.assertTrue(dlg.saved.trade_ids)
        self.assertEqual(BOX.of("warning"), [], "every trade was imported: a remark, not a warning")
        self.assertIn("Couldn’t be remembered for next time: which column is which.",
                      BOX.text("information").splitlines())
        self.assertIsNone(self.db.setting(ti.MAPPINGS_SETTING))
        self.assertIsNotNone(self.db.setting(ti.ACCOUNTS_SETTING), "the account choice is kept all the same")
        self.assertEqual(dlg.result(), QDialog.Accepted)

    def test_everything_that_could_not_be_remembered_is_on_one_line(self):
        dlg = self.open("generic_trades.csv", "generic")
        dlg.to_preview.click()
        pump()
        kept = (ti.ACCOUNTS_SETTING, ti.MAPPINGS_SETTING)
        self.breaking(self.db, "set_setting", RuntimeError("database is locked"), lambda key, *_: key in kept)
        dlg.go.click()
        pump()
        self.assertTrue(dlg.saved.trade_ids)
        said = [line for line in BOX.text("information").splitlines() if "remembered" in line]
        self.assertEqual(said, ["Couldn’t be remembered for next time: the account you chose, which column is which."])
        self.assertIsNone(QApplication.overrideCursor())
        self.assertEqual(dlg.result(), QDialog.Accepted)

    def test_every_reason_a_trade_was_not_saved_is_shown(self):
        dlg = self.open("tradovate_fills.csv", "tradovate")
        real = self.db.save_trade
        why = {(EXPECTED[k]["date"], EXPECTED[k]["time"]): reason
               for k, reason in (("T2", "disk full"), ("T5", "database is locked"))}

        def save_trade(trade, *args, **kwargs):
            if (trade.trade_date, trade.trade_time) in why:
                raise RuntimeError(why[trade.trade_date, trade.trade_time])
            return real(trade, *args, **kwargs)

        self.db.save_trade = save_trade
        self.addCleanup(self.db.__dict__.pop, "save_trade", None)
        dlg.go.click()
        pump()
        text = BOX.text("warning")
        self.assertIn("Imported 7 trades", text)
        listed = [line for line in text.splitlines() if line.startswith("•")]
        self.assertEqual(len(listed), 2, text)
        self.assertEqual({line.rsplit(": ", 1)[1] for line in listed}, {"disk full", "database is locked"})
        self.assertEqual([why for _c, why in dlg.saved.failed], [line.rsplit(": ", 1)[1] for line in listed],
                         "each reason exactly as trade_import gave it")
        for (c, _why), line in zip(dlg.saved.failed, listed):
            self.assertIn(c.symbol, line, "and which trade it is about")

    def test_a_trade_with_no_opening_fill_says_so(self):
        dlg = self.open("tradovate_fills.csv", "tradovate")
        t2 = candidate_at(dlg, ORDERED.index("T2"))
        t2.entries = []   # as from a file that only has the close of an older position
        dlg.go.click()
        pump()
        text = BOX.text("warning")
        self.assertIn("Imported 8 trades", text)
        (line,) = [line for line in text.splitlines() if line.startswith("•")]
        self.assertIn("MGCG7: it has no opening fill in this file, so it isn’t a whole trade", line)
        self.assertEqual(len(self.db.trades()), 8)

    def test_a_ticked_trade_that_was_neither_saved_nor_explained_is_still_listed(self):
        dlg = self.open("tradovate_fills.csv", "tradovate")
        real, t2 = ti.save, candidate_at(dlg, ORDERED.index("T2"))

        def forgetful(db, cands, *args, **kwargs):
            return real(db, [c for c in cands if c is not t2], *args, **kwargs)

        ti.save = forgetful
        self.addCleanup(setattr, ti, "save", real)
        dlg.go.click()
        pump()
        self.assertEqual(dlg.saved.failed, [], "trade_import gave no reason for it")
        self.assertEqual(BOX.of("information"), [], "9 were ticked and 8 saved: not a clean import")
        text = BOX.text("warning")
        self.assertIn("Imported 8 trades", text)
        (line,) = [line for line in text.splitlines() if line.startswith("•")]
        self.assertIn("MGCG7: it wasn’t saved, and no reason was given", line)
        self.assertEqual(len(self.db.trades()), 8)


class TheWindowItself(DialogCase):
    class _Screen:
        def __init__(self, width: int, height: int):
            self._room = QRect(0, 0, width, height)

        def availableGeometry(self):
            return self._room

    def on_a_screen_of(self, width: int, height: int):
        """ImportDialog asks QGuiApplication for the screen: here it gets one with this much room."""
        screen = self._Screen(width, height)
        real = import_view.QGuiApplication
        import_view.QGuiApplication = SimpleNamespace(primaryScreen=lambda: screen)
        self.addCleanup(setattr, import_view, "QGuiApplication", real)

    def test_it_is_never_larger_than_the_room_on_the_real_screen(self):
        room = QGuiApplication.primaryScreen().availableGeometry()
        for file, source in (("tradovate_fills.csv", "tradovate"), ("generic_trades.csv", "generic")):
            dlg = self.open(file, source)
            self.assertLessEqual(dlg.width(), min(1240, room.width()))
            self.assertLessEqual(dlg.height(), min(780, room.height()))

    def test_on_a_big_screen_it_opens_at_its_usual_size(self):
        self.on_a_screen_of(3440, 1392)
        dlg = self.open("tradovate_fills.csv", "tradovate")
        self.assertEqual((dlg.width(), dlg.height()), (1240, 780))

    def test_on_a_small_screen_it_fits(self):
        for width, height in ((1366, 728), (1280, 680), (1024, 560)):   # laptops, with the taskbar taken off
            with self.subTest(screen=(width, height)):
                self.on_a_screen_of(width, height)
                for file, source in (("tradovate_fills.csv", "tradovate"), ("generic_trades.csv", "generic")):
                    dlg = self.open(file, source)
                    self.assertLessEqual(dlg.width(), width, file)
                    self.assertLessEqual(dlg.height(), height, file)
                    self.assertEqual((dlg.width(), dlg.height()), (min(1240, width - 40), min(780, height - 60)),
                                     "a margin is left for the window's own frame")
                    self.assertLessEqual(dlg.minimumSizeHint().width(), dlg.width(), "and its contents fit in it")
                    self.assertLessEqual(dlg.minimumSizeHint().height(), dlg.height())
                    if dlg.map_page is not None:
                        dlg.to_preview.click()
                        pump()
                        self.assertLessEqual(dlg.width(), width)
                        self.assertLessEqual(dlg.height(), height)

    def test_a_very_long_file_name_does_not_widen_the_window(self):
        name = "tradovate fills " + "downloaded again and again " * 30 + "final.csv"
        self.assertGreater(len(name), 800)
        text = (SAMPLES / "tradovate_fills.csv").read_text("utf-8")
        usual = self.open(ti.read_table(text, "f.csv"), "tradovate")
        dlg = self.open(ti.read_table(text, name), "tradovate")
        self.assertIsInstance(dlg.file_line, ElidedLabel)
        self.assertEqual(dlg.size(), usual.size())
        self.assertEqual(dlg.minimumSizeHint(), usual.minimumSizeHint(), "the name asks for no room of its own")
        self.assertEqual(dlg.sizeHint(), usual.sizeHint())
        self.assertLessEqual(dlg.file_line.width(), dlg.width())
        self.assertTrue(dlg.file_line.full_text().startswith(name))
        shown = dlg.file_line.text()
        self.assertTrue(shown.endswith("…"), shown[-20:])
        self.assertTrue(name.startswith(shown[:-1]), "what is shown is the start of the name")
        self.assertEqual(dlg.file_line.toolTip(), dlg.file_line.full_text(), "the whole name is the tooltip")
        self.assertEqual(usual.file_line.text(), usual.file_line.full_text())
        self.assertEqual(dlg.go.text(), "Import 9 trades")

    def test_a_very_long_file_name_on_the_mapping_page(self):
        name = "export " * 150 + ".csv"
        text = (SAMPLES / "generic_trades.csv").read_text("utf-8-sig")
        usual = self.open(ti.read_table(text, "g.csv"), "generic")
        dlg = self.open(ti.read_table(text, name), "generic")
        self.assertIs(dlg.stack.currentWidget(), dlg.map_page)
        self.assertEqual(dlg.size(), usual.size())
        self.assertEqual(dlg.minimumSizeHint(), usual.minimumSizeHint())
        self.assertTrue(dlg.file_line.text().endswith("…"))
        self.assertIn("step 1 of 2", dlg.file_line.full_text())

    def test_a_very_long_account_name_does_not_widen_the_window(self):
        long_account = "DEMO-" + "9" * 300
        rows = [fill_line(1, "2026-11-30 14:35:00", "Buy", 1, 25600, account=long_account),
                fill_line(2, "2026-11-30 14:52:00", "Sell", 1, 25630, account=long_account)]
        dlg = self.open(fills_table("long-account.csv", *rows), "tradovate")
        self.assertEqual((dlg.width(), dlg.height()), (1240, 780))
        self.assertLessEqual(dlg.minimumSizeHint().width(), 1240)
        (label, _box), = account_rows(dlg)
        self.assertIn(long_account, label)
        self.assertEqual(dlg.go.text(), "Import 1 trade")


# ==== run_import: files that can't be imported ===============================================================

class RunImport(unittest.TestCase):
    def setUp(self):
        BOX.reset()
        self.db = new_db()
        self.addCleanup(self.db.close)
        self.opened: list = []
        test = self

        class NoDialog:
            """Stands in for ImportDialog: building one is recorded, exec() is not a real exec."""
            saved = None

            def __init__(self, *args, **kwargs):
                test.opened.append(args)

            def exec(self):
                return 0

        self._real_dialog = import_view.ImportDialog
        import_view.ImportDialog = NoDialog
        self.addCleanup(setattr, import_view, "ImportDialog", self._real_dialog)

    def _refused(self, file: str | Path, source: str = "tradovate") -> str:
        """`file`: the name of a sample, or the path of a file made in the test."""
        before = snapshot(self.db)
        path = SAMPLES / file
        file = path.name
        self.assertTrue(path.is_file(), path)
        result = run_import(None, self.db, source, str(path))
        self.assertIsNone(result, file)
        self.assertEqual(self.opened, [], f"{file}: no import window may open")
        self.assertEqual(len(BOX.calls), 1, f"{file}: exactly one message, got {BOX.calls}")
        self.assertEqual(BOX.calls[0][0], "warning")
        self.assertEqual(snapshot(self.db), before)
        self.assertEqual(BOX.of("file"), [], "a path was given: the file chooser is not shown")
        text = BOX.text("warning")
        self.assertTrue(text.strip())
        return text

    def test_empty_file(self):
        self.assertIn("empty", self._refused("empty.csv").lower())

    def test_cash_history_file(self):
        text = self._refused("tradovate_cash_history.csv")
        self.assertIn("cash", text.lower(), "it says what the file is")
        self.assertIn("Fills", text, "and which report to download instead")

    def test_binary_file(self):
        self.assertIn("CSV", self._refused("not_a_csv.csv"))

    def test_header_only_file(self):
        self._refused("header_only.csv")

    def test_every_source_refuses_them_the_same_way(self):
        for source in ti.SOURCES:
            for file in ("empty.csv", "tradovate_cash_history.csv", "not_a_csv.csv", "header_only.csv"):
                with self.subTest(source=source, file=file):
                    BOX.reset()
                    self._refused(file, source)

    def test_other_files_with_nothing_in_them(self):
        for file in ("only_blank_lines.csv", "one_column.csv"):
            with self.subTest(file=file):
                BOX.reset()
                self._refused(file)

    def test_a_file_that_is_not_there(self):
        result = run_import(None, self.db, "tradovate", str(WORK / "no-such-file.csv"))
        self.assertIsNone(result)
        self.assertEqual(self.opened, [])
        self.assertEqual([k for k, _ in BOX.calls], ["warning"])

    def test_the_warning_names_the_file(self):
        self.assertIn("empty.csv", self._refused("empty.csv"))

    def _written(self, name: str, text: str) -> Path:
        folder = Path(tempfile.mkdtemp(prefix="resaved-", dir=WORK))
        path = folder / name
        path.write_text(text, "utf-8", newline="")
        return path

    def test_a_pair_report_re_saved_in_a_spreadsheet_is_refused(self):
        # Performance and Position History list each trade as a pair of fill numbers. Once a spreadsheet has made
        # 7.00000E+11 of them all, the pairs can't be told apart: one warning, no window.
        for sample in ("tradovate_performance.csv", "tradovate_position_history.csv"):
            for seconds in (True, False):
                with self.subTest(sample=sample, seconds_lost=seconds):
                    BOX.reset()
                    text = resaved_in_a_spreadsheet(sample, seconds=seconds)
                    self.assertIn("7.00000E+11", text)
                    path = self._written(sample.replace(".csv", " (resaved).csv"), text)
                    said = self._refused(path)
                    self.assertTrue(said.startswith(path.name), said)
                    self.assertIn(RESAVED, said)
                    self.assertIn("6.00000E+11", said, "it shows what a spoiled number looks like")
                    self.assertIn("Download the report again from Tradovate", said)
                    self.assertIsNone(self.db.setting(FOLDER_SETTING))

    def test_every_source_refuses_a_re_saved_pair_report(self):
        path = self._written("performance.csv", resaved_in_a_spreadsheet("tradovate_performance.csv"))
        for source in ti.SOURCES:
            with self.subTest(source=source):
                BOX.reset()
                self.assertIn(RESAVED, self._refused(path, source))

    def test_a_pair_report_that_only_lost_its_seconds_still_opens(self):
        for sample in ("tradovate_performance.csv", "tradovate_position_history.csv"):
            with self.subTest(sample=sample):
                BOX.reset()
                self.opened.clear()
                path = self._written(sample, resaved_in_a_spreadsheet(sample, ids=False))
                self.assertIsNone(run_import(None, self.db, "tradovate", str(path)))
                self.assertEqual(BOX.calls, [], "no warning box: the note is on the preview")
                self.assertEqual(len(self.opened), 1)
                self.assertEqual(self.opened[0][1].name, sample)

    def test_a_fills_report_re_saved_in_a_spreadsheet_still_opens(self):
        path = self._written("fills.csv", resaved_in_a_spreadsheet("tradovate_fills.csv"))
        self.assertIsNone(run_import(None, self.db, "tradovate", str(path)))
        self.assertEqual(BOX.calls, [], "its rows are single fills: they can still be read")
        self.assertEqual(len(self.opened), 1)

    def test_missing_time_zone_data_is_a_message_not_wrong_times(self):
        def no_zones(name):
            raise ZoneInfoNotFoundError(f"No time zone found with key {name}")

        with mock.patch.object(ti, "ZoneInfo", no_zones):
            text = self._refused("deepcharts.csv", "deepcharts")
            self.assertIn("The times in this file can’t be converted, so it can’t be imported", text)
            self.assertIn("time-zone data is missing", text)

    def test_file_chooser_cancelled(self):
        before = snapshot(self.db)
        BOX.file = ""
        self.assertIsNone(run_import(None, self.db, "deepcharts"))
        self.assertEqual([k for k, _ in BOX.calls], ["file"], "just the chooser: no message, no window")
        self.assertEqual(self.opened, [])
        self.assertEqual(snapshot(self.db), before)
        _parent, title, start, filters = BOX.of("file")[0][:4]
        self.assertIn("DeepCharts", title)
        self.assertTrue(Path(start).is_dir(), start)
        self.assertIn("*.csv", filters)

    def test_file_chooser_picks_a_bad_file(self):
        BOX.file = str(SAMPLES / "empty.csv")
        self.assertIsNone(run_import(None, self.db, "tradovate"))
        self.assertEqual([k for k, _ in BOX.calls], ["file", "warning"])
        self.assertEqual(self.opened, [])
        self.assertIsNone(self.db.setting(FOLDER_SETTING), "the folder isn't remembered")

    def test_a_good_file_opens_the_window_with_the_chosen_source(self):
        BOX.file = str(SAMPLES / "tradovate_fills.csv")
        self.assertIsNone(run_import(None, self.db, "tradovate"), "the stand-in window saved nothing")
        self.assertEqual(len(self.opened), 1)
        db, table, source = self.opened[0][:3]
        self.assertIs(db, self.db)
        self.assertEqual(table.name, "tradovate_fills.csv")
        self.assertEqual(source, "tradovate")
        self.assertEqual(BOX.of("warning"), [])
        self.assertIsNone(self.db.setting(FOLDER_SETTING))


class FileChooser(unittest.TestCase):
    """pick_files: where the chooser opens and which files it lists (the chooser itself is the recorder)."""

    def setUp(self):
        BOX.reset()
        self.db = new_db()
        self.addCleanup(self.db.close)
        self.asked: list = []

    def windows_says(self, downloads: str):
        """What Windows answers when asked for the Downloads folder."""
        def location(which):
            self.asked.append(which)
            return downloads

        real = import_view.QStandardPaths
        import_view.QStandardPaths = SimpleNamespace(writableLocation=location, StandardLocation=real.StandardLocation)
        self.addCleanup(setattr, import_view, "QStandardPaths", real)
        return real

    def opened_in(self) -> Path:
        self.assertEqual(import_view.pick_files(None, "tradovate"), [])
        (call,) = BOX.of("file")
        return Path(call[2])

    def test_it_opens_in_the_downloads_folder_windows_names(self):
        moved = Path(tempfile.mkdtemp(prefix="moved downloads ", dir=WORK))   # not <home>\Downloads
        real = self.windows_says(str(moved))
        self.assertEqual(self.opened_in(), moved)
        self.assertEqual(self.asked, [real.StandardLocation.DownloadLocation])

    def test_the_real_answer_of_windows_is_a_folder(self):
        self.assertTrue(import_view.downloads_folder().is_dir())
        self.assertTrue(self.opened_in().is_dir())

    def test_it_opens_in_the_home_folder_when_downloads_is_not_there(self):
        home = Path(tempfile.mkdtemp(prefix="home-", dir=WORK))
        with mock.patch.object(Path, "home", lambda: home):
            for answer in ("", str(WORK / "no-such-downloads")):
                with self.subTest(windows_says=answer):
                    BOX.reset()
                    self.windows_says(answer)
                    self.assertEqual(self.opened_in(), home)
            (home / "Downloads").mkdir()   # the usual folder, when Windows names none that is there
            BOX.reset()
            self.assertEqual(self.opened_in(), home / "Downloads")

    def test_a_folder_remembered_by_an_older_version_is_ignored(self):
        downloads = Path(tempfile.mkdtemp(prefix="downloads-", dir=WORK))
        self.windows_says(str(downloads))
        self.db.set_setting(FOLDER_SETTING, str(SAMPLES))
        self.assertIsNone(run_import(None, self.db, "tradovate"))
        self.assertEqual(Path(BOX.of("file")[0][2]), downloads)

    def test_the_filter_names_both_cases_of_the_ending_and_keeps_all_files(self):
        self.opened_in()
        (call,) = BOX.of("file")
        self.assertEqual(call[3], "CSV files (*.csv *.CSV *.txt);;All files (*)")
        self.assertEqual(len(call), 4, "no options: the chooser is the system's own")

    def test_the_chosen_file_is_handed_back(self):
        BOX.file = str(SAMPLES / "tradovate_fills.csv")
        self.assertEqual(import_view.pick_files(None, "deepcharts"), [BOX.file])
        self.assertIn("DeepCharts", BOX.of("file")[0][1])


class RunImportThroughTheRealWindow(unittest.TestCase):
    """run_import with the real ImportDialog, whose exec() is replaced by pressing a button (never a real exec)."""

    def setUp(self):
        BOX.reset()
        self.db = new_db()
        self.addCleanup(self.db.close)
        self._real_exec = ImportDialog.__dict__.get("exec")
        self.addCleanup(self._restore)

    def _restore(self):
        if self._real_exec is None:
            if "exec" in ImportDialog.__dict__:
                del ImportDialog.exec
        else:
            ImportDialog.exec = self._real_exec

    def test_import_returns_what_was_saved_and_always_opens_in_downloads(self):
        def press_import(dlg):
            dlg.go.click()
            return dlg.result()
        ImportDialog.exec = press_import
        saved = run_import(None, self.db, "tradovate", str(SAMPLES / "tradovate_fills.csv"))
        pump()
        self.assertIsNotNone(saved)
        self.assertEqual(len(saved.trade_ids), 9)
        self.assertEqual(len(self.db.trades()), 9)
        self.assertIsNone(self.db.setting(FOLDER_SETTING))
        BOX.reset()
        BOX.file = ""
        run_import(None, self.db, "tradovate")
        self.assertEqual(Path(BOX.of("file")[0][2]), import_view.downloads_folder())
        self.assertNotEqual(import_view.downloads_folder(), SAMPLES, "not where the last import came from")

    def test_cancel_returns_none_and_changes_nothing(self):
        def press_cancel(dlg):
            dlg.reject()
            return dlg.result()
        ImportDialog.exec = press_cancel
        before = snapshot(self.db)
        saved = run_import(None, self.db, "tradovate", str(SAMPLES / "tradovate_fills.csv"))
        pump()
        self.assertIsNone(saved)
        self.assertEqual(snapshot(self.db), before)
        self.assertEqual(BOX.calls, [])
        self.assertIsNone(self.db.setting(FOLDER_SETTING))

    def test_a_choice_that_cannot_be_remembered_does_not_undo_a_finished_import(self):
        def press_import(dlg):
            dlg.go.click()
            return dlg.result()
        ImportDialog.exec = press_import
        real = self.db.set_setting

        def set_setting(key, value):
            if key == ti.ACCOUNTS_SETTING:
                raise RuntimeError("database is locked")
            return real(key, value)

        self.db.set_setting = set_setting
        self.addCleanup(self.db.__dict__.pop, "set_setting", None)
        saved = run_import(None, self.db, "tradovate", str(SAMPLES / "tradovate_fills.csv"))   # must not raise
        pump()
        self.assertIsNotNone(saved, "the trades are in the journal: the caller must hear about them")
        self.assertEqual(len(saved.trade_ids), 9)
        self.assertEqual(len(self.db.trades()), 9)
        self.assertEqual(BOX.of("warning"), [])
        self.assertIn("Couldn’t be remembered for next time: the account you chose.",
                      BOX.text("information").splitlines())
        self.assertIsNone(self.db.setting(ti.ACCOUNTS_SETTING))


# ==== the Journal tab and the main window ====================================================================

NOVEMBER = ("Symbol,Side,Qty,Entry Time,Exit Time,Entry Price,Exit Price\n"
            "MNQZ6,Long,1,2026-11-10 10:00:00,2026-11-10 10:30:00,25000,25010\n")
NOVEMBER_MAP = {"kind": ti.KIND_TRADES, "day_first": True, "zone": "",
                "cols": {"symbol": "Symbol", "side": "Side", "qty": "Qty", "date": "Entry Time",
                         "exit_date": "Exit Time", "entry_price": "Entry Price", "exit_price": "Exit Price"}}


class JournalAfterImport(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        BOX.reset()
        path = WORK / "main-window.db"
        real = tj_main.Database
        tj_main.Database = lambda *a, **k: real(path)   # the window's journal: a new file in the temp folder
        try:
            cls.win = tj_main.MainWindow()
        finally:
            tj_main.Database = real
        win = cls.win
        for name in ("Pullback", "Reversal"):
            win.db.add_strategy(name)
        win.journal.editor.reload_strategies()
        assert Path(win.db.path).resolve() == path.resolve()
        win.setAttribute(Qt.WA_DontShowOnScreen)
        win.resize(1600, 1000)
        win.show()
        pump(8)
        cls.todo_hidden_at_start = win.journal.todo.isHidden()
        cls.todo_checked_at_start = win.journal.todo.isChecked()
        cls.real_run_import = tj_main.run_import
        cls.real_bring = tj_main.bring_to_front

    @classmethod
    def tearDownClass(cls):
        tj_main.run_import = cls.real_run_import
        tj_main.bring_to_front = cls.real_bring
        win = cls.win
        win.journal.editor.dirty = False
        win.close()
        pump()
        win.db.close()
        win.deleteLater()
        pump()

    def setUp(self):
        BOX.reset()
        win = self.win
        self.db, self.journal, self.ed = win.db, win.journal, win.journal.editor
        self.ed.dirty = False
        with self.db.conn:
            self.db.conn.execute("DELETE FROM trade_fills")
            self.db.conn.execute("DELETE FROM trades")
        self.ed.load(Trade(trade_date="2026-12-03", trade_time="09:30"))
        self.journal.show_month(2026, 12)
        win.tabs.setCurrentWidget(self.journal)
        win.statusBar().clearMessage()
        self.runs: list[tuple] = []
        tj_main.run_import = lambda parent, db, source, path=None, busy_id=None: self.runs.append((parent, db, source)) or None
        tj_main.bring_to_front = lambda w: self.runs.append(("front", w))
        pump()

    # ---- helpers ----

    def list_ids(self) -> list[int]:
        return [self.journal.list.item(i).data(Qt.UserRole) for i in range(self.journal.list.count())]

    def do_import(self, november: bool | str = False) -> ti.Saved:
        """win.import_csv, with run_import performing a real trade_import.save on the window's journal: the
        Tradovate Fills sample, or (november=True, or CSV text laid out like NOVEMBER) a one-trade file."""
        first = self.db.accounts()[0].id
        text = NOVEMBER if november is True else november

        def real(parent, db, source, path=None, busy_id=None):
            self.runs.append((parent, db, source))
            if november:
                pv = ti.preview(ti.read_table(text, "november.csv"), "generic", db, mapping=dict(NOVEMBER_MAP))
            else:
                pv = ti.preview(ti.read_table(SAMPLES / "tradovate_fills.csv"), "tradovate_fills", db,
                                pc_offset=PC_OFFSET)
            self.saved = ti.save(db, pv.candidates, {A1: first, A2: first, "": first})
            return self.saved

        tj_main.run_import = real
        self.win.import_csv("generic" if november else "tradovate")
        pump()
        tj_main.run_import = lambda parent, db, source, path=None, busy_id=None: self.runs.append((parent, db, source)) or None
        return self.saved

    def finish(self, trade: Trade, stop: float | None = 1.0, risk: float | None = 100.0):
        trade.stop_price, trade.risk_amount = stop, risk
        self.db.save_trade(trade)

    def press(self, row, text: str):
        """Clicks one of a ChoiceRow's buttons, as the mouse would."""
        hits = [b for b in row.findChildren(QPushButton) if b.text().replace("&&", "&") == text and not b.isHidden()]
        self.assertEqual(len(hits), 1, f"no single button {text!r}")
        hits[0].click()

    def todo_text(self) -> str:
        return squash(self.journal.todo.text())

    # ---- the Import button ----

    def test_import_button_sits_left_of_new_trade_and_is_not_primary(self):
        btn = self.journal.import_btn
        new = [b for b in self.journal.findChildren(QPushButton) if b.text() == "+  New trade"]
        self.assertEqual(len(new), 1, "the New trade button is still there")
        new = new[0]
        self.assertEqual(btn.text(), "Import")
        self.assertFalse(btn.isHidden())
        self.assertTrue(btn.isEnabled())
        self.assertEqual(btn.objectName(), "", "Import is the plain button")
        self.assertEqual(new.objectName(), "primary", "New trade stays the main action")
        left = btn.mapTo(self.win, QPoint(0, 0))
        right = new.mapTo(self.win, QPoint(0, 0))
        self.assertLessEqual(left.x() + btn.width(), right.x(), "Import ends before New trade starts")
        self.assertLess(abs(left.y() - right.y()), max(btn.height(), new.height()), "on the same row")
        self.assertGreater(btn.width(), 0)

    def test_import_menu_has_the_three_sources_and_each_asks_for_its_import(self):
        menu = self.journal.import_menu
        actions = menu.actions()
        self.assertEqual([a.text() for a in actions],
                         ["Tradovate", "DeepCharts", "Generic CSV", "", "Orders screenshot…"])
        asked: list[str] = []
        self.journal.importRequested.connect(asked.append)
        self.addCleanup(self.journal.importRequested.disconnect, asked.append)
        with mock.patch.object(self.win, "import_orders_shot") as shot:   # never the real (blocking) window
            for action in actions[:3] + actions[4:]:
                action.trigger()
            pump()
        self.assertEqual(asked, ["tradovate", "deepcharts", "generic", "orders-screenshot"])
        shot.assert_called_once_with()
        # ...and the main window runs the import for that source, on its own journal
        self.assertEqual(self.runs, [(self.win, self.db, "tradovate"), (self.win, self.db, "deepcharts"),
                                     (self.win, self.db, "generic")])
        self.assertEqual(BOX.calls, [])

    def test_clicking_import_drops_the_menu_under_the_button(self):
        shown: list = []
        menu, btn = self.journal.import_menu, self.journal.import_btn
        menu.exec = lambda *args: shown.append(args)   # never the real (blocking) exec
        self.addCleanup(lambda: menu.__dict__.pop("exec", None))
        btn.click()
        pump()
        self.assertEqual(len(shown), 1)
        self.assertEqual(shown[0][0], btn.mapToGlobal(btn.rect().bottomLeft()))
        self.assertEqual(self.runs, [], "opening the menu imports nothing")

    def test_file_menu_has_import_trades_from_csv_with_the_three_sources(self):
        file_menu = next(a.menu() for a in self.win.menuBar().actions() if a.text().replace("&", "") == "File")
        entries = [a for a in file_menu.actions() if a.text().replace("&", "") == "Import trades from CSV"]
        self.assertEqual(len(entries), 1)
        sub = entries[0].menu()
        self.assertIsInstance(sub, QMenu)
        names = [a.text().replace("&", "").rstrip("….") for a in sub.actions()]
        self.assertEqual(names, ["Tradovate", "DeepCharts", "Generic CSV"])
        for action in sub.actions():
            action.trigger()
        pump()
        self.assertEqual([r[2] for r in self.runs], ["tradovate", "deepcharts", "generic"])
        texts = [a.text().replace("&", "") for a in file_menu.actions()]
        self.assertIn("Export trades to CSV…", texts, "the export is still there")
        self.assertLess(texts.index("Import trades from CSV"), texts.index("Export trades to CSV…"))

    # ---- the list and the filter ----

    def test_filter_is_hidden_before_any_import(self):
        self.assertTrue(self.todo_hidden_at_start, "a journal that never imported anything shows no filter")
        self.assertFalse(self.todo_checked_at_start)
        # ...and trades typed by hand without a stop loss never bring it up
        self.db.save_trade(Trade(trade_date="2026-12-03", trade_time="09:30", symbol="BTC", strategy="Pullback"))
        self.journal.show_month(2026, 12)
        pump()
        self.assertEqual(len(self.list_ids()), 1)
        self.assertTrue(self.journal.todo.isHidden())
        self.assertFalse(self.journal.todo.isChecked())

    def test_after_an_import_the_list_shows_the_trades_in_their_month(self):
        self.journal.show_month(2026, 3)   # looking at another month when the import happens
        saved = self.do_import()
        self.assertEqual(len(saved.trade_ids), 9)
        self.assertEqual(self.runs, [(self.win, self.db, "tradovate")])
        self.assertEqual((self.journal.current_year(), self.journal.current_month()), (2026, 12))
        self.assertEqual(sorted(self.list_ids()), sorted(saved.trade_ids))
        self.assertFalse(self.journal.list.isHidden())
        self.assertIn("December 2026", self.journal.month_title.text())
        self.assertIn("9 trades", self.journal.month_summary.text())
        self.assertRegex(self.journal.month_bar.tabText(11), r"^Dec\D*9\D*$", "the month tab counts them")
        self.assertEqual(self.journal.month_bar.tabText(10), "Nov", "nothing landed in another month")
        self.assertFalse(self.journal.todo.isHidden())
        self.assertEqual(self.todo_text(), "Imported, missing stop or risk (9)")
        self.assertFalse(self.journal.todo.isChecked(), "the filter is offered, not switched on")
        self.assertIn("9 trades", self.win.statusBar().currentMessage())
        self.assertEqual(BOX.calls, [])
        self.assertIsNone(self.ed.trade.id, "the trade being typed is left alone")

    def test_filter_lists_exactly_the_unfinished_imports_across_months(self):
        self.do_import()
        self.do_import(november=True)
        trades = by_key(self.db)
        self.assertEqual(len(trades), 9)
        november = [t for t in self.db.trades() if t.trade_date == "2026-11-10"]
        self.assertEqual(len(november), 1)
        self.finish(trades["T1"])                        # stop loss and risk: finished
        self.finish(trades["T2"], risk=None)             # a stop loss but no risk: still to finish
        self.finish(trades["T3"], stop=None)             # the risk but no stop loss: still to finish
        manual = self.db.save_trade(Trade(trade_date="2026-12-03", trade_time="09:30", symbol="BTC", strategy="Pullback"))
        self.journal.show_month(2026, 12)
        pump()
        todo = self.journal.todo
        self.assertEqual(self.todo_text(), "Imported, missing stop or risk (9)")   # 10 imported, 1 finished
        december = {t.id for t in trades.values()} | {manual}
        self.assertEqual(set(self.list_ids()), december)
        self.assertEqual(len(self.list_ids()), 10)

        todo.click()
        pump()
        self.assertTrue(todo.isChecked())
        expected = (december | {november[0].id}) - {trades["T1"].id, manual}
        self.assertEqual(len(self.list_ids()), 9)
        self.assertEqual(set(self.list_ids()), expected)
        self.assertNotIn("December", self.journal.month_title.text(), "the heading no longer names one month")
        row = self.journal.list.itemWidget(self.journal.list.item(self.list_ids().index(november[0].id)))
        title = next(w for w in row.findChildren(QLabel) if w.objectName() == "rowTitle")
        self.assertIn("Nov", title.full_text(), "across months, a row says which month it is in")

        # clicking another month's tab goes back to that month
        bar = self.journal.month_bar
        QTest.mouseClick(bar, Qt.LeftButton, Qt.NoModifier, bar.tabRect(10).center())
        pump()
        self.assertEqual(self.journal.current_month(), 11)
        self.assertFalse(todo.isChecked(), "clicking a month leaves the filter")
        self.assertFalse(todo.isHidden(), "but it stays on offer")
        self.assertEqual(self.list_ids(), [november[0].id])
        self.assertIn("November 2026", self.journal.month_title.text())

        todo.click()
        pump()
        self.assertEqual(set(self.list_ids()), expected)
        QTest.mouseClick(bar, Qt.LeftButton, Qt.NoModifier, bar.tabRect(11).center())
        pump()
        self.assertFalse(todo.isChecked())
        self.assertEqual(set(self.list_ids()), december)

        todo.click()                                      # unticking it does the same
        pump()
        self.assertEqual(set(self.list_ids()), expected)
        todo.click()
        pump()
        self.assertFalse(todo.isChecked())
        self.assertEqual(set(self.list_ids()), december)
        self.assertIn("December 2026", self.journal.month_title.text())
        self.assertEqual(BOX.calls, [])

    def test_clicking_the_month_already_shown_leaves_the_filter_too(self):   # (was a bug: a click there did nothing)
        self.do_import()
        self.do_import(november=True)
        self.journal.show_month(2026, 12)
        pump()
        december = {t.id for t in by_key(self.db).values()}
        self.journal.todo.click()
        pump()
        self.assertEqual(len(self.list_ids()), 10)
        bar = self.journal.month_bar
        self.assertEqual(bar.currentIndex(), 11)
        QTest.mouseClick(bar, Qt.LeftButton, Qt.NoModifier, bar.tabRect(11).center())   # "Dec", already selected
        pump()
        self.assertFalse(self.journal.todo.isChecked(), "clicking a month tab leaves the filter")
        self.assertEqual(set(self.list_ids()), december)

    def test_clicking_a_year_leaves_the_filter(self):
        self.do_import()
        old = self.do_import(NOVEMBER.replace("2026-11-10", "2025-11-10"))
        self.journal.show_month(2026, 12)
        pump()
        todo = self.journal.todo
        self.assertEqual(self.todo_text(), "Imported, missing stop or risk (10)")
        todo.click()
        pump()
        self.assertEqual(len(self.list_ids()), 10, "both years are on the list")
        self.assertIn(old.trade_ids[0], self.list_ids())
        bar = self.journal.year_bar
        i = next(n for n in range(bar.count()) if bar.tabText(n) == "2025")
        QTest.mouseClick(bar, Qt.LeftButton, Qt.NoModifier, bar.tabRect(i).center())
        pump()
        self.assertEqual(self.journal.current_year(), 2025)
        self.assertFalse(todo.isChecked(), "clicking a year leaves the filter")
        self.assertFalse(todo.isHidden())
        self.assertEqual(self.list_ids(), [], "December 2025 has nothing")
        months = self.journal.month_bar
        QTest.mouseClick(months, Qt.LeftButton, Qt.NoModifier, months.tabRect(10).center())
        pump()
        self.assertEqual(self.list_ids(), old.trade_ids)
        self.assertIn("November 2025", self.journal.month_title.text())

    def test_imported_rows_show_the_imported_tag_and_their_result(self):
        self.do_import()
        trades = by_key(self.db)
        ids = self.list_ids()
        for key, colour in (("T1", "pnlPos"), ("T2", "pnlNeg"), ("T5", "muted")):
            with self.subTest(trade=key):
                row = self.journal.list.itemWidget(self.journal.list.item(ids.index(trades[key].id)))
                labels = row.findChildren(QLabel)
                captions = [w.full_text() for w in labels if w.objectName() == "caption"]
                self.assertTrue(any("Imported" in c for c in captions), captions)
                result = [w for w in labels if w.objectName() == colour and w.text()]
                self.assertEqual(len(result), 1, [(w.objectName(), w.text()) for w in labels])
                self.assertAlmostEqual(number(result[0].text()), EXPECTED[key]["pnl"], delta=0.005)
                title = next(w for w in labels if w.objectName() == "rowTitle").full_text()
                self.assertIn(clock12(EXPECTED[key]["time"]), title)
                self.assertNotIn("Dec", title, "inside a month the row gives the day, not the month")

    def test_filter_disappears_when_the_last_one_is_finished_in_the_editor(self):
        self.do_import()
        trades = by_key(self.db)
        for key, t in trades.items():
            if key not in ("T1", "T2"):
                self.finish(t)
        self.journal.show_month(2026, 12)
        pump()
        todo = self.journal.todo
        self.assertEqual(self.todo_text(), "Imported, missing stop or risk (2)")
        todo.click()
        pump()
        self.assertEqual(set(self.list_ids()), {trades["T1"].id, trades["T2"].id})
        tag = import_tag(self.db)
        fills_before = len(self.db.trade_fills(trades["T1"].id))

        for n, key in enumerate(("T1", "T2")):
            self.journal.list.setCurrentRow(self.list_ids().index(trades[key].id))   # click it in the list
            pump()
            self.assertEqual(self.ed.trade.id, trades[key].id)
            self.assertFalse(self.ed.dirty)
            self.press(self.ed.strategy, "Pullback")
            self.ed.stop.setText("25590" if key == "T1" else "3660")
            self.ed.risk.setText("100")
            self.assertTrue(self.ed.save(), f"saving {key}: {BOX.calls}")
            pump()
            self.assertEqual(BOX.calls, [])
            if n == 0:
                self.assertFalse(todo.isHidden())
                self.assertEqual(self.todo_text(), "Imported, missing stop or risk (1)")
                self.assertTrue(todo.isChecked(), "still on the to-do list, to finish the next one")
                self.assertEqual(self.list_ids(), [trades["T2"].id])
        self.assertTrue(todo.isHidden(), "nothing left to finish: the filter goes away")
        self.assertFalse(todo.isChecked())
        self.assertEqual(set(self.list_ids()), {t.id for t in trades.values()}, "back on the month's list")
        self.assertIn("December 2026", self.journal.month_title.text())

        # finishing a trade in the editor kept everything the import brought
        t1, e = self.db.trade(trades["T1"].id), EXPECTED["T1"]
        self.assertEqual((t1.stop_price, t1.risk_amount, t1.strategy), (25590.0, 100.0, "Pullback"))
        self.assertIn(tag, t1.tag_ids, "it is still tagged Imported")
        self.assertEqual((t1.trade_date, t1.trade_time, t1.exit_time), (e["date"], e["time"], e["exit_time"]))
        self.assertEqual((t1.entry_price, t1.exit_price, t1.contracts), (e["entry"], e["exit"], e["contracts"]))
        self.assertAlmostEqual(t1.pnl, e["pnl"], delta=0.005)
        self.assertEqual(t1.contract, "MNQZ2026")
        self.assertEqual(len(self.db.trade_fills(t1.id)), fills_before)
        t2 = self.db.trade(trades["T2"].id)
        self.assertAlmostEqual(t2.pnl, EXPECTED["T2"]["pnl"], delta=0.005)
        self.assertEqual(t2.contract, "MGCG2027")

    def test_filter_disappears_when_the_last_unfinished_import_is_deleted(self):
        saved = self.do_import(november=True)
        self.journal.show_month(2026, 11)
        pump()
        self.assertEqual(self.todo_text(), "Imported, missing stop or risk (1)")
        self.journal.todo.click()
        pump()
        self.assertEqual(self.list_ids(), saved.trade_ids)
        self.db.delete_trade(saved.trade_ids[0])
        self.journal.fills_applied(set())
        pump()
        self.assertTrue(self.journal.todo.isHidden())
        self.assertFalse(self.journal.todo.isChecked())
        self.assertEqual(self.list_ids(), [])

    # ---- manual entry still works ----

    def test_new_trade_and_a_manual_save_still_work_after_an_import(self):
        self.do_import()
        tag = import_tag(self.db)
        self.assertIsNotNone(tag)
        self.journal.new_trade()
        pump()
        ed = self.ed
        self.assertIsNone(ed.trade.id)
        self.assertEqual(ed.title.text(), "New trade")
        self.assertTrue(ed.fills_info.isHidden())
        symbol = self.db.symbols()[0]
        self.press(ed.strategy, "Pullback")
        self.press(ed.symbol, symbol)
        ed.date.setDate(QDate(2026, 12, 3))
        ed.time.setText("9:30 am")
        ed.win_btn.click()
        ed.amount.setText("50")
        pump()
        self.assertTrue(ed.dirty)
        self.assertIsNone(ed._validate())
        self.assertTrue(ed.save(), f"the manual trade wasn't saved: {BOX.calls}")
        pump()
        self.assertEqual(BOX.calls, [])
        new_id = ed.trade.id
        self.assertIsNotNone(new_id)
        self.assertFalse(ed.dirty)
        t = self.db.trade(new_id)
        self.assertNotIn(tag, t.tag_ids, "a trade typed by hand is not tagged Imported")
        self.assertEqual(t.tag_ids, set())
        self.assertEqual((t.trade_date, t.trade_time, t.symbol, t.strategy), ("2026-12-03", "09:30", symbol, "Pullback"))
        self.assertEqual((t.outcome, t.amount, t.pnl), ("win", 50.0, 50.0))
        self.assertEqual(t.account_id, self.db.sticky_account_id())
        self.assertEqual(list(self.db.trade_fills(new_id)), [])
        self.assertEqual(len(self.db.trades()), 10)
        self.assertIn(new_id, self.list_ids())
        self.assertEqual(len(self.list_ids()), 10)
        self.assertEqual(self.journal.list.currentItem().data(Qt.UserRole), new_id)
        self.assertEqual(self.todo_text(), "Imported, missing stop or risk (9)", "it is not on the to-do list")
        # and none of the imported trades changed because of it
        for key, trade in by_key(self.db).items():
            self.assertEqual(trade.tag_ids, {tag}, key)
            self.assertAlmostEqual(trade.pnl, EXPECTED[key]["pnl"], delta=0.005)

    def test_an_import_leaves_a_half_typed_trade_alone(self):
        self.journal.new_trade()
        ed = self.ed
        self.press(ed.strategy, "Reversal")
        ed.amount.setText("77")
        ed.notes.setPlainText("typing this when the import ran")
        pump()
        self.assertTrue(ed.dirty)
        BOX.answer = QMessageBox.Cancel             # asked to save it first, so it can't be imported a second time
        self.win.import_csv("tradovate")
        pump()
        self.assertIn("isn't saved yet", BOX.text("question"))
        self.assertEqual(self.runs, [], "cancelled: no import window")
        self.assertIsNone(ed.trade.id)
        self.assertTrue(ed.dirty, "nothing lost")
        self.assertEqual(ed.amount.text(), "77")
        self.assertEqual(ed.notes.toPlainText(), "typing this when the import ran")
        self.assertEqual(ed.strategy.value()[0], "Reversal")
        self.assertEqual(self.db.trades(), [])
        ed.dirty = False

    # ---- an imported trade in the editor ----

    def test_an_imported_trade_shows_fills_from_the_imported_file(self):
        self.do_import()
        trades = by_key(self.db)
        self.win.open_trade(trades["T4"].id)
        pump()
        ed = self.ed
        self.assertEqual(ed.trade.id, trades["T4"].id)
        self.assertFalse(ed.fills_info.isHidden())
        text = ed.fills_info.text()
        self.assertTrue(text.startswith("Fills from the imported file"), text)
        self.assertNotIn("TradingView", text)
        self.assertIn("MGCG7", text)
        self.assertEqual(text.count(" @ "), 5, "T4 was five fills: 2, +2, -2, +1, -3")
        self.assertIn("2:00:00 am", text)    # 15:00:00 UTC on 1 Dec = 2:00:00 am on 2 Dec in Sydney
        self.assertIn("2:30:00 am", text)
        self.assertFalse(ed.exact_times.isHidden())
        self.assertNotIn("TradingView", ed.exact_times.toolTip())
        self.assertFalse(ed.dirty, "opening it is not an edit")
        self.assertEqual(BOX.calls, [])
        # what the import filled in, and what it left for you
        e = EXPECTED["T4"]
        self.assertEqual(number(ed.entry.text()), e["entry"])
        self.assertEqual(number(ed.exit_price.text()), e["exit"])
        self.assertEqual(number(ed.contracts.text()), e["contracts"])
        self.assertEqual(number(ed.amount.text()), e["pnl"])
        self.assertTrue(ed.win_btn.isChecked())
        self.assertEqual((ed.time.text(), ed.exit_time.text()), (clock12(e["time"]), clock12(e["exit_time"])))
        self.assertEqual(ed.date.date(), QDate(2026, 12, 2))
        self.assertEqual((ed.stop.text(), ed.target.text(), ed.risk.text()), ("", "", ""))
        self.assertEqual(ed.strategy.value()[0], "")
        self.assertEqual(ed.notes.toPlainText(), "")

    def test_the_review_wording_is_unchanged(self):
        self.do_import()
        manual = self.db.save_trade(Trade(trade_date="2026-12-03", trade_time="09:30", symbol="BTC", strategy="Pullback"))
        self.db.add_trade_fills(manual, [SimpleNamespace(
            key="tv|12345", symbol="MNQZ2026", side="buy", qty=1, price=25000.0, at=datetime(2026, 12, 3, 9, 30, 5),
            order_id="12345")])
        self.win.open_trade(manual)
        pump()
        self.assertTrue(self.ed.fills_info.text().startswith("Fills from TradingView"), self.ed.fills_info.text())
        self.assertIn("Orders screenshot", self.ed.exact_times.toolTip())

    def test_view_on_chart_opens_the_exact_contract_of_an_imported_trade(self):
        self.do_import()
        trades = by_key(self.db)
        for key, contract in (("T1", "MNQZ2026"), ("T2", "MGCG2027")):   # the file says MNQZ6 and MGCG7
            with self.subTest(trade=key):
                BOX.reset()
                self.win.open_trade(trades[key].id)
                pump()
                self.assertEqual(self.ed.contract.text(), contract)
                self.assertTrue(self.ed.chart_btn.isEnabled())
                self.assertIn(contract, self.ed.chart_btn.toolTip())
                self.ed.view_on_chart()
                self.assertEqual(len(BOX.charts), 1)
                self.assertIn(contract, BOX.charts[0])
                self.assertNotIn("1!", BOX.charts[0], "not the continuous chart")

    # ---- after the review: leaving the "to finish" list, its length, the tag button, files without times ----

    def test_clicking_the_year_already_shown_leaves_the_filter_too(self):
        self.do_import()
        self.journal.show_month(2026, 12)
        pump()
        december = {t.id for t in by_key(self.db).values()}
        self.do_import(november=True)
        self.journal.show_month(2026, 12)
        pump()
        todo = self.journal.todo
        todo.click()
        pump()
        self.assertTrue(todo.isChecked())
        self.assertEqual(len(self.list_ids()), 10)
        bar = self.journal.year_bar
        self.assertEqual(bar.tabText(bar.currentIndex()), "2026")
        QTest.mouseClick(bar, Qt.LeftButton, Qt.NoModifier, bar.tabRect(bar.currentIndex()).center())
        pump()
        self.assertFalse(todo.isChecked(), "clicking the year that is already selected leaves the filter")
        self.assertFalse(todo.isHidden())
        self.assertEqual(set(self.list_ids()), december)
        self.assertIn("December 2026", self.journal.month_title.text())
        # with the filter off, a click on the selected year or month changes nothing
        QTest.mouseClick(bar, Qt.LeftButton, Qt.NoModifier, bar.tabRect(bar.currentIndex()).center())
        QTest.mouseClick(self.journal.month_bar, Qt.LeftButton, Qt.NoModifier, self.journal.month_bar.tabRect(11).center())
        pump()
        self.assertFalse(todo.isChecked())
        self.assertEqual(set(self.list_ids()), december)

    def test_opening_a_trade_that_was_not_imported_leaves_the_filter(self):
        self.do_import()
        trades = by_key(self.db)
        manual = self.db.save_trade(Trade(trade_date="2026-12-03", trade_time="09:30", symbol="BTC", strategy="Pullback"))
        self.journal.show_month(2026, 12)
        pump()
        todo = self.journal.todo
        todo.click()
        pump()
        self.assertEqual(len(self.list_ids()), 9)
        self.assertNotIn(manual, self.list_ids())

        self.win.open_trade(trades["T2"].id)                    # an imported one: the list stays
        pump()
        self.assertTrue(todo.isChecked(), "an imported trade is on this list, so the list stays")
        self.assertEqual(len(self.list_ids()), 9)
        self.assertEqual(self.journal.list.currentItem().data(Qt.UserRole), trades["T2"].id)

        self.win.open_trade(manual)                             # e.g. "Open entry" on the Review tab
        pump()
        self.assertEqual(self.ed.trade.id, manual)
        self.assertFalse(todo.isChecked(), "a trade typed by hand isn't on the list: its month is shown instead")
        self.assertFalse(todo.isHidden())
        self.assertEqual(set(self.list_ids()), {t.id for t in trades.values()} | {manual})
        self.assertEqual(self.journal.list.currentItem().data(Qt.UserRole), manual)
        self.assertIn("December 2026", self.journal.month_title.text())
        self.assertEqual(BOX.calls, [])

    def test_saving_a_trade_typed_by_hand_leaves_the_filter(self):
        self.do_import()
        trades = by_key(self.db)
        self.journal.show_month(2026, 12)
        self.journal.todo.click()
        pump()
        self.assertEqual(len(self.list_ids()), 9)
        self.journal.new_trade()
        pump()
        ed = self.ed
        self.press(ed.strategy, "Pullback")
        self.press(ed.symbol, self.db.symbols()[0])
        ed.date.setDate(QDate(2026, 12, 3))
        ed.time.setText("9:30 am")
        ed.win_btn.click()
        ed.amount.setText("50")
        self.assertTrue(ed.save(), f"the manual trade wasn't saved: {BOX.calls}")
        pump()
        new_id = ed.trade.id
        self.assertIsNotNone(new_id)
        self.assertFalse(self.journal.todo.isChecked(), "the new trade is shown in its month, not hidden by the list")
        self.assertEqual(set(self.list_ids()), {t.id for t in trades.values()} | {new_id})
        self.assertEqual(self.journal.list.currentItem().data(Qt.UserRole), new_id)
        self.assertEqual(self.todo_text(), "Imported, missing stop or risk (9)")

    def test_saving_an_imported_trade_stays_on_the_filter(self):
        self.do_import()
        trades = by_key(self.db)
        self.journal.show_month(2026, 12)
        self.journal.todo.click()
        pump()
        self.journal.list.setCurrentRow(self.list_ids().index(trades["T3"].id))
        pump()
        self.assertEqual(self.ed.trade.id, trades["T3"].id)
        self.press(self.ed.strategy, "Pullback")
        self.ed.notes.setPlainText("still no stop loss")
        self.assertTrue(self.ed.save(), f"{BOX.calls}")
        pump()
        self.assertTrue(self.journal.todo.isChecked(), "still unfinished, still an import: the list stays")
        self.assertEqual(len(self.list_ids()), 9)
        self.assertEqual(self.todo_text(), "Imported, missing stop or risk (9)")

    def test_the_filter_lists_no_more_than_a_hundred(self):
        self.do_import(november=True)                           # 10 November 2026: the newest of them all
        tag = import_tag(self.db)
        (newest,) = self.db.trades()
        start = date(2026, 1, 1)
        made = []                                               # 104 more, one a day from 1 January to 14 April
        for n in range(104):
            day = date.fromordinal(start.toordinal() + n)
            made.append(self.db.save_trade(Trade(trade_date=day.isoformat(), trade_time="10:00", symbol="BTC",
                                                 strategy="Pullback", tag_ids={tag})))
        self.assertEqual(self.db.trade(made[-1]).trade_date, "2026-04-14")
        self.journal.show_month(2026, 11)
        pump()
        self.assertEqual(self.todo_text(), "Imported, missing stop or risk (105)", "the count is of all of them")
        self.assertEqual(self.list_ids(), [newest.id])
        self.journal.todo.click()
        pump()
        ids = self.list_ids()
        self.assertEqual(len(ids), 100)
        self.assertEqual(ids[0], newest.id, "newest first")
        self.assertEqual(ids[1:], made[:4:-1], "then back in time; the five oldest (1 to 5 January) are left off")
        self.assertEqual(squash(self.journal.month_summary.text()), "the newest 100 of 105 · every month")
        # finishing some brings the older ones up
        for trade_id in made[-10:]:
            self.finish(self.db.trade(trade_id))
        self.journal.fills_applied(set())
        pump()
        self.assertEqual(self.todo_text(), "Imported, missing stop or risk (95)")
        self.assertEqual(len(self.list_ids()), 95)
        self.assertIn(made[0], self.list_ids())
        self.assertEqual(squash(self.journal.month_summary.text()), "95 trades · every month")

    def test_exactly_a_hundred_unfinished_are_all_listed(self):
        self.do_import(november=True)
        tag = import_tag(self.db)
        for n in range(99):
            day = date.fromordinal(date(2026, 1, 1).toordinal() + n)
            self.db.save_trade(Trade(trade_date=day.isoformat(), trade_time="10:00", symbol="BTC", strategy="Pullback",
                                     tag_ids={tag}))
        self.journal.show_month(2026, 11)
        self.journal.todo.click()
        pump()
        self.assertEqual(len(self.list_ids()), 100)
        self.assertEqual(squash(self.journal.month_summary.text()), "100 trades · every month")

    def test_the_imported_tag_button_is_there_right_after_the_first_import(self):
        # a journal that has never imported anything: no Imported tag, so no button for it
        old = import_tag(self.db)
        if old is not None:
            with self.db.conn:
                self.db.conn.execute("DELETE FROM trade_tags WHERE tag_id = ?", (old,))
                self.db.conn.execute("DELETE FROM tags WHERE id = ?", (old,))
            self.db.set_setting(ti.TAG_SETTING, "")
        self.assertIsNone(ti.import_tag_id(self.db))
        self.ed.rebuild_tags()
        self.assertNotIn(old, self.ed._tag_buttons)
        self.assertFalse([b for b in self.ed._tag_buttons.values() if b.text() == ti.TAG_NAME])
        saved = self.do_import(november=True)
        tag = import_tag(self.db)
        self.assertIsNotNone(tag)
        self.assertIn(tag, self.ed._tag_buttons, "the editor has the new tag's button without a restart")
        self.assertEqual(self.ed._tag_buttons[tag].text(), ti.TAG_NAME)
        self.assertIsNone(self.ed.trade.id, "the trade being typed is still the one in the editor")
        self.assertFalse(self.ed._tag_buttons[tag].isChecked(), "and it is not tagged Imported")
        self.assertFalse(self.ed.dirty, "rebuilding the buttons is not an edit")
        # so opening the imported trade and saving it keeps the tag
        self.win.open_trade(saved.trade_ids[0])
        pump()
        self.assertTrue(self.ed._tag_buttons[tag].isChecked())
        self.assertFalse(self.ed._tag_buttons[tag].isHidden())
        self.ed.notes.setPlainText("checked")
        self.press(self.ed.strategy, "Pullback")
        self.assertTrue(self.ed.save(), f"{BOX.calls}")
        self.assertEqual(self.db.trade(saved.trade_ids[0]).tag_ids, {tag})

    DATES_ONLY = NOVEMBER.replace(" 10:00:00", "").replace(" 10:30:00", "")

    def _with_a_picture(self):
        """Puts a (blank) screenshot on the open trade, so "Read times" has something to read."""
        ed = self.ed
        before = (ed._images, ed._current_image)
        ed._images, ed._current_image = [{"pixmap": QPixmap(8, 8)}], 0
        self.addCleanup(lambda: (setattr(ed, "_images", before[0]), setattr(ed, "_current_image", before[1])))
        import journal_view
        real = journal_view.price_reader.find_tesseract
        journal_view.price_reader.find_tesseract = lambda: None   # the reading itself is not what is tested
        self.addCleanup(setattr, journal_view.price_reader, "find_tesseract", real)

    def test_an_import_with_dates_but_no_times_shows_no_made_up_times(self):
        self.assertEqual(self.DATES_ONLY.splitlines()[1], "MNQZ6,Long,1,2026-11-10,2026-11-10,25000,25010")
        saved = self.do_import(self.DATES_ONLY)
        (trade_id,) = saved.trade_ids
        t = self.db.trade(trade_id)
        self.assertEqual((t.trade_date, t.trade_time, t.exit_time), ("2026-11-10", "", ""))
        self.win.open_trade(trade_id)
        pump()
        ed = self.ed
        self.assertEqual(ed.trade.id, trade_id)
        self.assertTrue(ed.exact_times.isHidden(), "no 'Filled 12:00:00 am' line under the time boxes")
        self.assertFalse(ed.fills_info.isHidden())
        text = ed.fills_info.text()
        self.assertTrue(text.startswith("Fills from the imported file (MNQZ6):"), text)
        self.assertEqual(squash(text.split(":", 1)[1]), "Buy 1 @ 25000 · Sell 1 @ 25010")
        self.assertNotIn(" at ", text)
        self.assertNotIn("12:00", text)
        self.assertEqual((ed.time.text(), ed.exit_time.text()), ("", ""))
        self.assertFalse(ed.dirty)

    def test_read_times_is_allowed_for_an_import_without_times_only(self):
        untimed = self.do_import(self.DATES_ONLY).trade_ids[0]
        timed = self.do_import(NOVEMBER.replace("2026-11-10", "2026-11-11")).trade_ids[0]
        self.win.open_trade(timed)
        pump()
        self._with_a_picture()
        self.ed.read_times()
        self.assertEqual(self.ed.time_info.text(),
                         "Times not read: this trade's times come from the file it was imported from.")
        self.assertFalse(self.ed.exact_times.isHidden())
        self.assertEqual(self.ed.exact_times.text(), "Filled 10:00:00 am → 10:30:00 am")
        self.ed._images, self.ed._current_image = [], 0
        self.win.open_trade(untimed)
        pump()
        self._with_a_picture()
        self.ed.read_times()
        self.assertNotIn("Times not read", self.ed.time_info.text(), "the file gave no times: a screenshot may")
        self.assertIn("Tesseract", self.ed.time_info.text(), "it got as far as looking for the reader")
        self.ed._images, self.ed._current_image = [], 0

    # ---- MainWindow.import_csv ----

    def test_only_one_import_window_at_a_time(self):
        self.assertIs(self.win._importing, False)
        seen = {}

        def window_open(parent, db, source, path=None, busy_id=None):
            self.runs.append((parent, db, source))
            if len(self.runs) == 1:                             # while the first window is open...
                seen["flag"] = self.win._importing
                self.win.import_csv("deepcharts")               # ...File > Import is chosen again
                self.journal.importRequested.emit("generic")    # ...and the Import button's menu
            return None

        tj_main.run_import = window_open
        self.win.import_csv("tradovate")
        pump()
        self.assertIs(seen["flag"], True)
        self.assertEqual(self.runs, [(self.win, self.db, "tradovate")], "the second and third were not started")
        self.assertIs(self.win._importing, False, "once the window is closed, importing is possible again")
        self.win.import_csv("deepcharts")
        self.assertEqual([r[2] for r in self.runs], ["tradovate", "deepcharts"])
        self.assertEqual(BOX.calls, [])

    def test_the_screenshot_import_waits_while_an_import_window_is_open(self):
        built, seen = [], {}
        real_dialog = tj_main.FillReviewDialog
        tj_main.FillReviewDialog = lambda *args, **kwargs: built.append(args) or (_ for _ in ()).throw(AssertionError)
        self.addCleanup(setattr, tj_main, "FillReviewDialog", real_dialog)

        def window_open(parent, db, source, path=None, busy_id=None):
            self.runs.append((parent, db, source))
            self.win._review_fills({"fills": []})               # fills from a screenshot arrive right now
            seen["message"] = self.win.statusBar().currentMessage()
            seen["review"] = self.win._fill_dialog
            return None

        tj_main.run_import = window_open
        self.win.import_csv("tradovate")
        pump()
        self.assertEqual(len(self.runs), 1)
        self.assertEqual(built, [], "no fill review is built while the Import window is open")
        self.assertIsNone(seen["review"])
        self.assertEqual(seen["message"], "Finish or cancel the Import window first, then try again.")
        self.assertEqual(BOX.calls, [])
        self.assertIs(self.win._importing, False)

    def test_importing_is_possible_again_after_an_import_blew_up(self):
        def explode(parent, db, source, path=None, busy_id=None):
            raise ValueError("strange file")
        tj_main.run_import = explode
        self.win.import_csv("generic")
        pump()
        self.assertIs(self.win._importing, False)
        tj_main.run_import = lambda parent, db, source, path=None, busy_id=None: self.runs.append(source)
        self.win.import_csv("tradovate")
        self.assertEqual(self.runs, ["tradovate"])

    def test_a_cancelled_import_changes_nothing_on_the_journal_tab(self):
        self.journal.show_month(2026, 3)
        self.win.import_csv("tradovate")   # run_import returns None, as when Cancel is pressed
        pump()
        self.assertEqual(self.runs, [(self.win, self.db, "tradovate")])
        self.assertEqual((self.journal.current_year(), self.journal.current_month()), (2026, 3))
        self.assertEqual(self.list_ids(), [])
        self.assertTrue(self.journal.todo.isHidden())
        self.assertEqual(self.win.statusBar().currentMessage(), "")
        self.assertEqual(BOX.calls, [])

    def test_an_import_that_blows_up_is_reported_not_fatal(self):
        def explode(parent, db, source, path=None, busy_id=None):
            raise ValueError("strange file")
        tj_main.run_import = explode
        self.win.import_csv("generic")
        pump()
        self.assertEqual([k for k, _ in BOX.calls], ["warning"])
        self.assertIn("strange file", BOX.text("warning"))
        self.assertEqual(self.db.trades(), [])

    # ---- a new trade typed but not saved ----

    SHOT = {"source": "tradingview", "readAt": "2026-12-03T05:00:00Z",
            "timeZone": {"kind": "offset", "minutes": 660, "shown": "UTC+11", "browser": "Australia/Sydney"},
            "locale": "en-AU",
            "fills": [{"symbol": "MGCZ2026", "side": side, "qty": "2", "price": price, "time": f"2026-12-03 {at}",
                       "status": "Filled", "table": "table 1", "orderId": oid}
                      for side, price, at, oid in (("Buy", "4100", "10:00:00", "1"), ("Sell", "4110", "10:30:00", "2"))]}

    def typed_new_trade(self):
        """The trade of SHOT typed into the editor as a new trade, not saved yet."""
        self.ed.load(Trade(trade_date="2026-12-03", trade_time="10:00", exit_time="10:30", symbol="MGC",
                           entry_price=4100.0, exit_price=4110.0, contracts=2.0, strategy="Reversal", outcome="win",
                           amount=200.0, account_id=self.db.accounts()[0].id))
        self.ed.win_btn.setChecked(True)            # a new trade opens with no result picked
        self.ed.dirty = True

    def test_the_screenshot_import_has_a_new_trade_saved_first_so_it_isnt_made_twice(self):
        self.typed_new_trade()
        BOX.answer = QMessageBox.Save
        seen = {}

        class Review(tj_main.FillReviewDialog):
            def exec(self):
                seen["choices"] = [c.trade_id() for c in self.cards]
                self._apply()
                return 0

        self.addCleanup(setattr, tj_main, "FillReviewDialog", tj_main.FillReviewDialog)
        tj_main.FillReviewDialog = Review
        self.win._review_fills(self.SHOT)
        pump()
        self.assertIn("isn't saved yet", BOX.of("question")[0][2])
        (saved,) = self.db.trades()
        self.assertNotIn(fill_review_view.NEW_TRADE, seen["choices"], "the saved trade was matched, not made again")
        self.assertFalse(self.ed.dirty)
        self.assertEqual(self.ed.trade.id, saved.id)

    def test_the_screenshot_import_cancelled_for_a_new_trade_changes_nothing(self):
        self.typed_new_trade()
        BOX.answer = QMessageBox.Cancel
        self.addCleanup(setattr, tj_main, "FillReviewDialog", tj_main.FillReviewDialog)
        tj_main.FillReviewDialog = lambda *args, **kwargs: self.fail("no review is built")
        self.win._review_fills(self.SHOT)
        pump()
        self.assertEqual(self.db.trades(), [])
        self.assertTrue(self.ed.dirty, "the typing is kept")
        self.assertIn("were not looked at", self.win.statusBar().currentMessage())
        self.assertIs(self.win._fills_open, False)

    def test_an_import_has_a_new_trade_saved_first(self):
        self.typed_new_trade()
        BOX.answer = QMessageBox.Save
        tj_main.run_import = lambda parent, db, source, path=None, busy_id=None: self.runs.append(
            (len(db.trades()), busy_id))
        self.win.import_csv("tradovate")
        pump()
        self.assertEqual(self.runs, [(1, None)], "the typed trade was in the journal for the import to compare with")
        self.assertFalse(self.ed.dirty)

    def test_an_import_cancelled_for_a_new_trade_opens_nothing(self):
        self.typed_new_trade()
        BOX.answer = QMessageBox.Cancel
        self.win.import_csv("tradovate")
        pump()
        self.assertEqual(self.runs, [])
        self.assertTrue(self.ed.dirty)
        self.assertIs(self.win._importing, False)

    def fill_in(self, **first) -> Trade:
        """Imports the Fills sample, sets `first` on T1, opens it in the editor, then imports the Orders report (which
        has a stop for T1, and nothing new) through File > Import. Returns T1 as it is afterwards."""
        self.do_import()
        t1 = by_key(self.db)["T1"]
        for name, value in first.items():
            setattr(t1, name, value)
        self.db.save_trade(t1)
        self.ed.load(self.db.trade(t1.id))
        self.assertEqual(self.ed.amount_value(), 122.0)
        ImportDialog.exec = lambda dlg: dlg.go.click()
        self.addCleanup(lambda: delattr(ImportDialog, "exec"))
        tj_main.run_import = lambda *args, **kwargs: self.runs.append(kwargs) or run_import(*args, **kwargs)
        BOX.reset()
        BOX.file = str(SAMPLES / "tradovate_orders.csv")
        self.journal.show_month(2026, 11)
        self.win.statusBar().clearMessage()
        self.win.import_csv("tradovate")
        pump()
        self.assertEqual(len(self.db.trades()), 9)
        return self.db.trade(t1.id)

    def test_update_only_run_refreshes_journal_no_crash(self):
        t1 = self.fill_in()
        self.assertEqual([k for k, _ in BOX.calls], ["file", "information"])
        self.assertIn("Filled in on 1 trade already in your journal: stop loss, risk.", BOX.text("information"))
        self.assertEqual((t1.stop_price, t1.risk_amount, t1.amount, t1.outcome), (25580.0, 80.0, 122.0, "win"))
        self.assertEqual(self.win.statusBar().currentMessage(), "Filled in 1 trade")
        self.assertEqual((self.journal.current_year(), self.journal.current_month()), (2026, 11), "the list stays put")
        self.assertEqual(self.ed.trade.id, t1.id)
        self.assertEqual((self.ed.stop.text(), self.ed.dirty), ("25580", False), "the open trade shows the new stop")
        self.assertEqual(self.ed.amount_value(), 122.0, "the P/L is the broker's, as before")

    def test_trade_with_outcome_not_filled_and_amount_unchanged_in_editor(self):
        self.do_import()
        t1 = by_key(self.db)["T1"]
        t1.exit_outcome = "manual"   # (with a stop and a risk, the editor would work the P/L out again)
        self.db.save_trade(t1)
        pv = ti.preview(ti.read_table(SAMPLES / "tradovate_orders.csv"), "tradovate_orders", self.db, pc_offset=PC_OFFSET)
        u = next(c.update for c in pv.candidates if c.duplicate_of == t1.id)
        self.assertTrue(u.blocked)
        self.assertEqual(ti.save(self.db, pv.candidates, updates=[u]), ti.Saved())
        after = self.db.trade(t1.id)
        self.assertEqual((after.stop_price, after.risk_amount, after.amount), (None, None, 122.0))

    def test_trade_with_override_is_filled_and_amount_unchanged_in_editor(self):
        t1 = self.fill_in(exit_outcome="manual", exit_price=25640.0, pnl_override=True)
        self.assertEqual((t1.stop_price, t1.risk_amount, t1.amount), (25580.0, 80.0, 122.0))
        self.assertEqual((self.ed.trade.id, self.ed.amount_value()), (t1.id, 122.0), "not the $160 that worked out would be")

    def test_a_trade_being_edited_is_passed_on_and_not_touched(self):
        self.do_import()
        t1 = by_key(self.db)["T1"]
        self.ed.load(t1)
        self.ed.notes.setPlainText("half a sentence")
        self.assertTrue(self.ed.dirty)
        tj_main.run_import = lambda parent, db, source, path=None, busy_id=None: self.runs.append(busy_id)
        self.win.import_csv("tradovate")
        self.ed.dirty = False
        self.win.import_csv("tradovate")
        self.assertEqual(self.runs[-2:], [t1.id, None])

    def test_status_bar_after_importing_and_filling_in(self):
        self.do_import()
        ids = [t.id for t in self.db.trades()]
        tj_main.run_import = lambda *args, **kwargs: ti.Saved(trade_ids=ids[:3], updated_ids=ids[3:7])
        self.win.import_csv("tradovate")
        self.assertEqual(self.win.statusBar().currentMessage(), "Imported 3 trades · filled in 4")
        for saved, said in ((dict(updated_ids=ids[:1], closed_ids=ids[:1]), "Closed 1 trade"),
                            (dict(updated_ids=ids[:3], closed_ids=ids[:1]), "Closed 1 trade · filled in 2"),
                            (dict(updated_ids=ids[:2]), "Filled in 2 trades")):
            tj_main.run_import = lambda *args, saved=saved, **kwargs: ti.Saved(**saved)
            self.win.import_csv("tradovate")
            self.assertEqual(self.win.statusBar().currentMessage(), said)

    def test_a_choice_that_cannot_be_remembered_still_ends_in_a_refreshed_list(self):
        def press_import(dlg):
            dlg.go.click()
            return dlg.result()

        real_exec, real_set = ImportDialog.__dict__.get("exec"), self.db.set_setting

        def restore():
            if real_exec is None:
                del ImportDialog.exec
            else:
                ImportDialog.exec = real_exec

        def set_setting(key, value):
            if key == ti.ACCOUNTS_SETTING:
                raise RuntimeError("database is locked")
            return real_set(key, value)

        ImportDialog.exec = press_import
        self.addCleanup(restore)
        self.db.set_setting = set_setting
        self.addCleanup(self.db.__dict__.pop, "set_setting", None)
        tj_main.run_import = run_import
        BOX.file = str(SAMPLES / "tradovate_fills.csv")
        self.win.import_csv("tradovate")
        pump()
        self.assertEqual([k for k, _ in BOX.calls], ["file", "information"], "no “Couldn’t import that file”")
        text = str(BOX.of("information")[0][2])
        self.assertIn("Imported 9 trades", text)
        self.assertIn("Couldn’t be remembered for next time: the account you chose.", text.splitlines())
        self.assertEqual(len(self.db.trades()), 9)
        self.assertEqual(len(self.list_ids()), 9, "the list shows them without a restart")
        self.assertEqual(self.win.statusBar().currentMessage(), "Imported 9 trades")
        self.assertIs(self.win._importing, False)

    def test_ctrl_i_opens_the_import_menu_as_the_button_s_tooltip_says(self):
        self.assertIn("(Ctrl+I)", self.journal.import_btn.toolTip())
        bound = [sc for sc in self.win.findChildren(QShortcut) if sc.key().toString() == "Ctrl+I"]
        self.assertEqual(len(bound), 1, "one binding, so the key is never ambiguous")
        self.assertIs(bound[0].parent(), self.journal)
        self.assertEqual(bound[0].context(), Qt.WidgetWithChildrenShortcut)
        self.assertEqual([a.text() for a in self.win.findChildren(QAction) if a.shortcut().toString() == "Ctrl+I"],
                         [], "no menu entry claims the same key")
        shown = []
        real = self.journal.import_menu
        self.journal.import_menu = SimpleNamespace(exec=lambda at: shown.append(at))   # never a real menu on screen
        self.addCleanup(setattr, self.journal, "import_menu", real)
        bound[0].activated.emit()
        pump()
        self.assertEqual(len(shown), 1, "the menu opens")
        self.assertIsInstance(shown[0], QPoint)

    def test_no_import_while_a_screenshot_review_is_open(self):
        review = object()
        self.win._fill_dialog = review
        self.addCleanup(setattr, self.win, "_fill_dialog", None)
        self.win.import_csv("tradovate")
        pump()
        self.assertEqual(self.runs, [("front", review)], "the open review comes to the front; nothing is imported")
        self.assertEqual(BOX.calls, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
