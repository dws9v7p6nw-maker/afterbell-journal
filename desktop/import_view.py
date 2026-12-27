"""The Import window: pick a CSV, check what it would create, then import the ticked trades (trade_import.py does
the reading, grouping and saving). Nothing is written until "Import" is pressed; Cancel leaves the journal as it was.

Built only from widgets and object names every look already styles, so it follows whichever look is chosen.
"""
from __future__ import annotations

import re
import textwrap
from pathlib import Path

from PySide6.QtCore import QEvent, QStandardPaths, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QHeaderView, QLabel,
    QMessageBox, QPushButton, QScrollArea, QStackedWidget, QVBoxLayout, QWidget,
)

import home_zone
import order_match as om
import trade_import as ti
from app_log import log_error
from config import account_label, fmt_clock, fmt_num, money
from style import L, LOSS, M, MUTED, S, WARN, WIN, caps
from widgets import ElidedLabel, as_written, plain_table, table_item

# Both cases of the ending are spelt out: the file window is the system's own, and not every one ignores capitals.
FILE_FILTER = "CSV files (*.csv *.CSV *.txt);;All files (*)"
NONE = "(none)"

COLUMNS = ("", "Date", "Time", "Symbol", "Side", "Contracts", "Entry", "Exit", "P/L", "Stop", "Take profit", "Risk",
           "R", "Status")
(C_TICK, C_DATE, C_TIME, C_SYMBOL, C_SIDE, C_SIZE, C_ENTRY, C_EXIT, C_PNL, C_STOP, C_TP, C_RISK, C_R,
 C_STATUS) = range(len(COLUMNS))
NUMERIC = (C_SIZE, C_ENTRY, C_EXIT, C_PNL, C_STOP, C_TP, C_RISK, C_R)
TICK_W = 44        # the tick-box column
MAX_TEXT_W = 240   # a very long symbol or time is cut short with "…" (the whole text is its tooltip)
STATUS_W = 170     # what the Status column gets, as long as the others only lose spacing for it
# In a narrow window the columns give way in this order, down to these widths (and never below their header).
GIVE_WAY = ((C_STOP, 80), (C_RISK, 76), (C_R, 64), (C_TP, 100), (C_TP, 80))
# Then Date and Time, for what the Status column really holds: a column that can't show its whole text has the day or
# the start of the trade instead (_brief; the tooltip has the rest). A window too narrow for that scrolls sideways.
CAN_BE_BRIEF = (C_DATE, C_TIME)
# The Stop column when the file lists orders but gives this trade no stop (the reason is the tooltip).
STOP_WORDS = {om.NONE: "No stop", om.MOVED: "Moved", om.SEVERAL: "Unclear", om.UNCLEAR: "Unclear",
              om.TRAILING: "Trailing", om.UNCOVERED: "Not covered"}

# The Status column of a trade that is open in the journal and closed in the file, with the "Close ..." box unticked
# and ticked.
OPEN_HERE, CLOSES_IT = "Open in your journal", "Closes your open trade"

# ...and why a trade already in the journal got no stop loss from it, in the result of the import.
NOT_FOUND = {om.NONE: "no stop order that can be used in the Orders file",
             om.MOVED: "the stop was moved, so the planned one isn’t known",
             om.SEVERAL: "it had stops at different prices, so the planned one isn’t known",
             om.TRAILING: "a trailing stop, so the planned one isn’t known",
             om.UNCLEAR: "it isn’t certain which stop order, if any, was this trade’s",
             om.UNCOVERED: "the Orders file doesn’t cover it",
             om.FOUND: "the stop found is on the wrong side of the entry in your journal"}


def _day(dt) -> str:
    return f"{dt:%a} {dt.day} {dt:%b %Y}"


def _sentence(text: str) -> str:
    """Reasons as a tooltip: capitals, one full stop at the end, and lines short enough to read."""
    text = re.sub(r"(^|\. )([a-z])", lambda m: m[1] + m[2].upper(), text.removesuffix(".")) + "."
    return textwrap.fill(text, 90, break_long_words=False, break_on_hyphens=False)


def _identity(c: ti.Candidate) -> tuple:
    """What stays the same about a trade when the preview is rebuilt (another time zone, another account)."""
    return c.account, c.symbol, tuple(sorted(f.key for f in c.entries + c.exits))


def _grouped(reasons: list[tuple[str, str]], most: int) -> list[str]:
    """(trade, why) pairs as one line per reason, naming at most so many trades: '1 Dec 2026, 1:35 am: changed while
    this window was open.'"""
    by_reason: dict[str, list[str]] = {}
    for label, why in reasons:
        by_reason.setdefault(why, []).append(label)
    return [" · ".join(names[:most]) + f" and {len(names) - most} more" * (len(names) > most)
            + f": {why.removesuffix('.')}."
            for why, names in by_reason.items()]


class ImportDialog(QDialog):
    """Mapping step (Generic CSV only), then the preview. After exec(): `saved` is a trade_import.Saved, or None
    when it was cancelled. `orders_table`: the Orders report picked beside a Fills report, read for stops and targets
    only; it can also be added (or swapped) on the preview. `busy_id`: the trade open in the editor with unsaved
    changes, which is never touched."""

    def __init__(self, db, table: ti.Table, source: str, parent=None, orders_table: ti.Table | None = None,
                 busy_id: int | None = None):
        super().__init__(parent)
        self.db = db
        self.table = table
        self.source = source
        self.orders_table = orders_table
        self.busy_id = busy_id
        self.saved: ti.Saved | None = None
        self.preview: ti.Preview | None = None
        self._zone: ti.Zone | None = None      # None = as detected
        self._detected: ti.Zone | None = None
        self._mapping: dict | None = None
        self._ticks: list[tuple[QCheckBox, ti.Candidate]] = []
        self._account_boxes: dict[str, QComboBox] = {}
        self._account_widgets: list[QWidget] = []
        self._loading = False

        detected = ti.detect_format(table)
        self.format = detected or "generic"
        self.fallback_note = ""
        if detected is None and source != "generic":
            self.fallback_note = (f"This file doesn’t match any {ti.SOURCES[source]} export the journal knows, so "
                                  "nothing was guessed: say which column is which below.")
        elif detected is not None and ti.FORMATS[detected][0] != source and source != "generic":
            self.fallback_note = (f"This is a {ti.SOURCES[ti.FORMATS[detected][0]]} file, not a {ti.SOURCES[source]} "
                                  "one, so it was read as that.")
        elif detected is not None and source == "generic":
            self.fallback_note = f"Recognised as a {ti.FORMATS[detected][1].replace(' · ', ' ')}, so no mapping is needed."

        shown = ti.SOURCES[ti.FORMATS[self.format][0]] if detected else ti.SOURCES["generic"]
        self.setWindowTitle(f"Import trades · {shown}")
        width, height = 1240, 780
        screen = (parent.screen() if parent is not None else None) or QGuiApplication.primaryScreen()
        if screen is not None:   # never taller or wider than the screen it opens on
            room = screen.availableGeometry()
            width, height = min(width, room.width() - 40), min(height, room.height() - 60)
        self.resize(width, height)
        root = QVBoxLayout(self)
        root.setContentsMargins(L, L, L, L)
        root.setSpacing(M)
        head = QVBoxLayout()
        head.setSpacing(2)
        head.addWidget(QLabel(f"Import from {shown}", objectName="h2"))
        self.file_line = ElidedLabel("", objectName="muted")
        head.addWidget(self.file_line)
        root.addLayout(head)
        self.stack = QStackedWidget()
        root.addWidget(self.stack, 1)
        self.map_page = self._build_mapping() if self.format == "generic" else None
        self.preview_page = self._build_preview()
        if self.map_page is not None:
            self.stack.addWidget(self.map_page)
        self.stack.addWidget(self.preview_page)
        if self.map_page is not None:
            self._show_mapping()
        else:
            self._show_preview()

    # ---- step 1 (Generic CSV): which column is which ---------------------------------------------------------

    def _build_mapping(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(M)
        if self.fallback_note:
            note = QLabel(self.fallback_note, objectName="caption", textFormat=Qt.PlainText)
            note.setWordWrap(True)
            lay.addWidget(note)
        remembered = ti.saved_mapping(self.db, self.table)
        if remembered is not None and not remembered["cols"]:
            remembered = None   # nothing usable was remembered: start from a guess
        self._mapping = remembered or ti.guess_mapping(self.table)
        intro = QLabel(("These are the columns you chose last time for a file like this. " if remembered else
                        "Say which column holds what. The journal has made a first guess from the column names. ")
                       + "Your choice is remembered for the next file with the same columns.", objectName="caption")
        intro.setWordWrap(True)
        lay.addWidget(intro)

        kind_row = QHBoxLayout()
        kind_row.setSpacing(M)
        kind_row.addWidget(QLabel(caps("Each row is"), objectName="fieldLabel"))
        self.kind = QComboBox()
        for key, label in ti.KINDS.items():
            self.kind.addItem(label, key)
        self.kind.setCurrentIndex(self.kind.findData(self._mapping["kind"]))
        self.kind.currentIndexChanged.connect(self._kind_changed)
        kind_row.addWidget(self.kind)
        kind_row.addSpacing(L)
        kind_row.addWidget(QLabel(caps("Dates like 03/04/2026 are"), objectName="fieldLabel"))
        self.day_first = QComboBox()
        self.day_first.addItem("Day first (3 April)", True)
        self.day_first.addItem("Month first (4 March)", False)
        guess = self._mapping.get("day_first")
        self.day_first.setCurrentIndex(0 if guess is None or guess else 1)
        self.day_first.setToolTip("Only matters for dates written with slashes or dots; 2026-04-03 reads the same "
                                  "either way, and a date like 25/04 can only be day first.")
        kind_row.addWidget(self.day_first)
        kind_row.addStretch()
        lay.addLayout(kind_row)

        body = QHBoxLayout()
        body.setSpacing(L)
        self.fields_holder = QWidget(objectName="page")
        self.fields_grid = QGridLayout(self.fields_holder)
        self.fields_grid.setContentsMargins(0, 0, 0, 0)
        self.fields_grid.setHorizontalSpacing(M)
        self.fields_grid.setVerticalSpacing(S)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setFocusPolicy(Qt.NoFocus)
        scroll.setWidget(self.fields_holder)
        body.addWidget(scroll, 5)

        side = QVBoxLayout()
        side.setSpacing(S)
        side.addWidget(QLabel(caps("The start of the file"), objectName="section"))
        sample = plain_table(self.table.headers)
        for row in self.table.rows[:8]:
            r = sample.rowCount()
            sample.insertRow(r)
            for c, h in enumerate(self.table.headers):
                sample.setItem(r, c, table_item(row.cells.get(h.lower(), "")))
        sample.resizeColumnsToContents()
        for c in range(sample.columnCount()):
            sample.setColumnWidth(c, min(sample.columnWidth(c) + M, MAX_TEXT_W))
        side.addWidget(sample, 1)
        body.addLayout(side, 4)
        lay.addLayout(body, 1)

        self.map_missing = QLabel(objectName="overrideMark", textFormat=Qt.PlainText)
        self.map_missing.setWordWrap(True)
        lay.addWidget(self.map_missing)
        buttons = QHBoxLayout()
        buttons.addStretch()
        self.map_cancel = QPushButton("Cancel")
        self.map_cancel.setAutoDefault(False)
        self.map_cancel.clicked.connect(self.reject)
        self.to_preview = QPushButton("Preview", objectName="primary")
        self.to_preview.clicked.connect(self._mapping_done)
        buttons.addWidget(self.map_cancel)
        buttons.addWidget(self.to_preview)
        lay.addLayout(buttons)
        self._field_boxes: dict[str, QComboBox] = {}
        self._fill_fields()
        return page

    def _fill_fields(self):
        """One dropdown per field of the chosen row kind, with the first row's value beside it."""
        while self.fields_grid.count():
            w = self.fields_grid.takeAt(0).widget()
            if w is not None:
                w.deleteLater()
        self._field_boxes = {}
        cols = self._mapping.get("cols", {})
        self._first_cells = self.table.rows[0].cells if self.table.rows else {}
        self._samples: dict[str, QLabel] = {}
        self._field_names: dict[str, QLabel] = {}
        before = self.day_first
        for r, f in enumerate(ti.MAP_FIELDS[self._mapping["kind"]]):
            name = QLabel(caps(f.label) + ("" if f.required else "  (optional)"), objectName="fieldLabel")
            if f.hint:
                name.setToolTip(f.hint[:1].upper() + f.hint[1:])
            box = QComboBox()
            box.addItem(NONE, "")
            for h in self.table.headers:
                box.addItem(h, h)
            box.setCurrentIndex(max(box.findData(cols.get(f.key, "")), 0))
            box.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)   # a very long column name
            box.setMinimumContentsLength(16)                                           # doesn't stretch the box
            box.setMinimumWidth(170)
            box.setMaximumWidth(280)
            if f.hint:
                box.setToolTip(f.hint[:1].upper() + f.hint[1:])
            box.currentIndexChanged.connect(self._mapping_changed)
            example = ElidedLabel("", objectName="muted")
            self._samples[f.key] = example
            self._field_names[f.key] = name
            self._field_boxes[f.key] = box
            self.fields_grid.addWidget(name, r, 0)
            self.fields_grid.addWidget(box, r, 1)
            self.fields_grid.addWidget(example, r, 2)
            QWidget.setTabOrder(before, box)   # Tab goes down the list, then to the buttons
            before = box
        QWidget.setTabOrder(before, self.map_cancel)
        QWidget.setTabOrder(self.map_cancel, self.to_preview)
        self.fields_grid.setColumnStretch(2, 1)
        self.fields_grid.setRowStretch(len(self._field_boxes), 1)
        self._mapping_changed()

    def _kind_changed(self):
        """Another kind of row: a fresh guess for its fields, but every column you already picked for a field both
        kinds have (symbol, date, quantity, account...) stays picked."""
        kind = self.kind.currentData()
        picked = {key: box.currentData() for key, box in self._field_boxes.items()}
        fresh = ti.guess_mapping(self.table, kind)
        shared = {f.key for f in ti.MAP_FIELDS[kind]}
        for key, col in picked.items():
            if key in shared:
                fresh["cols"].pop(key, None)
                if col:
                    fresh["cols"][key] = col
        fresh["zone"] = (self._mapping or {}).get("zone", "")
        self._mapping = fresh
        self._fill_fields()

    def _current_mapping(self) -> dict:
        cols = {key: box.currentData() for key, box in self._field_boxes.items() if box.currentData()}
        return {"kind": self.kind.currentData(), "cols": cols, "day_first": self.day_first.currentData(),
                "zone": (self._mapping or {}).get("zone", "")}

    def _mapping_changed(self):
        mapping = self._current_mapping()
        for key, label in self._samples.items():
            col = mapping["cols"].get(key, "")
            value = self._first_cells.get(col.lower(), "") if col else ""
            label.setText(f"e.g.  {value}" if value else "")
        self._show_target_rows(mapping["cols"])
        lacking = ti.missing_fields(mapping)
        self.map_missing.setText("Still to choose: " + ", ".join(lacking) if lacking else "")
        self.map_missing.setVisible(bool(lacking))
        self.to_preview.setEnabled(not lacking)

    def _show_target_rows(self, cols: dict[str, str]):
        """Take profit 2, 3 and 4 each appear once the one before has a column. One that has a column itself always
        shows, so nothing is ever read from a row you can't see."""
        for before, key in zip(ti.TARGET_FIELDS, ti.TARGET_FIELDS[1:]):
            if key in self._field_boxes:
                for w in (self._field_names[key], self._field_boxes[key], self._samples[key]):
                    w.setVisible(before in cols or key in cols)

    def _mapping_done(self):
        self._mapping = self._current_mapping()
        self._show_preview()

    def _show_mapping(self):
        n = len(self.table.rows) + len(self.table.problems)
        self.file_line.setText(f"{self.table.name}  ·  {n} row{'s' * (n != 1)}  ·  step 1 of 2: match the columns")
        self.stack.setCurrentWidget(self.map_page)
        self.to_preview.setDefault(True)   # Enter goes on to the preview (never Cancel)

    # ---- step 2: the preview ------------------------------------------------------------------------------------

    def _build_preview(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(M)
        counts = QVBoxLayout()
        counts.setSpacing(2)
        # every line here can hold the file's own words (a symbol, an account, a cell): plain text, never HTML
        self.summary = QLabel(objectName="muted", textFormat=Qt.PlainText)
        counts.addWidget(self.summary)
        self.protection = QLabel(objectName="muted", textFormat=Qt.PlainText)   # stops and targets: how many, or why none
        self.protection.setWordWrap(True)
        counts.addWidget(self.protection)
        lay.addLayout(counts)
        self.warnings = QLabel(objectName="overrideMark", textFormat=Qt.PlainText)   # things that may make the trades wrong
        self.warnings.setWordWrap(True)
        lay.addWidget(self.warnings)
        self.notes = QLabel(objectName="caption", textFormat=Qt.PlainText)   # routine remarks
        self.notes.setWordWrap(True)
        lay.addWidget(self.notes)

        self.options = QGridLayout()   # the time zone, then one row per account: one grid, so the boxes line up
        self.options.setHorizontalSpacing(M)
        self.options.setVerticalSpacing(S)
        self.options.addWidget(QLabel(caps("Times in the file"), objectName="fieldLabel"), 0, 0)
        self.zone_box = QComboBox()
        self.zone_box.setMinimumWidth(230)
        self.zone_box.currentIndexChanged.connect(self._zone_changed)
        self.options.addWidget(self.zone_box, 0, 1)
        self.zone_fixed = QLabel(textFormat=Qt.PlainText)   # shown instead of the box when the file itself states the zone
        self.zone_fixed.hide()
        self.options.addWidget(self.zone_fixed, 0, 1)
        self.zone_note = QLabel(objectName="caption", textFormat=Qt.PlainText)
        self.zone_note.setWordWrap(True)
        self.options.addWidget(self.zone_note, 0, 2)
        self.options.setColumnStretch(2, 1)
        lay.addLayout(self.options)

        pick = QHBoxLayout()
        self.select_all = QCheckBox("Select all")
        self.select_all.setToolTip("Ticks every new trade. Trades already in your journal stay unticked: tick those "
                                   "one by one if you really want them twice.")
        self.select_all.clicked.connect(self._select_all)
        pick.addWidget(self.select_all)
        pick.addStretch()
        self.pnl_note = QLabel(objectName="caption", textFormat=Qt.PlainText)
        pick.addWidget(self.pnl_note)
        lay.addLayout(pick)
        self.fill_in = QCheckBox()   # an Orders file: the blanks of trades already in the journal (_count_changed)
        self.fill_in.setChecked(True)
        self._asked = False   # whether a file that can't show what is still open has unticked it
        self.fill_in.toggled.connect(self._count_changed)
        lay.addWidget(self.fill_in)
        self.left_alone = QLabel(objectName="caption", textFormat=Qt.PlainText)   # ...and those of them that can't be filled in, with the reason
        self.left_alone.setWordWrap(True)
        lay.addWidget(self.left_alone)

        self.rows = plain_table(COLUMNS)
        header = self.rows.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.Interactive)   # widths are set from the trades in _fill_rows
        header.setStretchLastSection(True)
        header.setMinimumSectionSize(TICK_W)
        for c in NUMERIC:
            self.rows.horizontalHeaderItem(c).setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.rows.setTextElideMode(Qt.ElideRight)
        self._widths: list[int] = []   # each column before Status, as wide as it would like to be
        self._fitting = False
        header.sectionResized.connect(self._column_dragged)
        self.rows.viewport().installEventFilter(self)
        lay.addWidget(self.rows, 1)
        self.empty = QLabel(objectName="empty", alignment=Qt.AlignCenter, textFormat=Qt.PlainText)
        self.empty.setWordWrap(True)
        self.empty.hide()
        lay.addWidget(self.empty, 1)

        buttons = QHBoxLayout()
        self.back = QPushButton("Back to columns")
        self.back.setAutoDefault(False)
        self.back.clicked.connect(self._show_mapping)
        self.back.setVisible(self.map_page is not None)
        buttons.addWidget(self.back)
        self.add_orders = QPushButton()   # its text follows whether there is one already (_fill_header)
        self.add_orders.setAutoDefault(False)
        self.add_orders.clicked.connect(self._add_orders)
        self.add_orders.setVisible(self.format in ti.ORDER_PARTNERS)
        buttons.addWidget(self.add_orders)
        buttons.addStretch()
        self.cancel = QPushButton("Cancel")
        self.cancel.setAutoDefault(False)
        self.cancel.clicked.connect(self.reject)
        self.go = QPushButton("Import", objectName="primary")
        self.go.clicked.connect(self._import)
        buttons.addWidget(self.cancel)
        buttons.addWidget(self.go)
        lay.addLayout(buttons)
        return page

    def _chosen_accounts(self) -> dict[str, int]:
        return {name: box.currentData() for name, box in self._account_boxes.items()}

    def _read(self, accounts: dict[str, int]) -> ti.Preview:
        """The file read into trades, checked against the journal for the accounts picked. With the journal: a trade
        still open there is what the file's first exits close (a file can start after its entry); without it they read
        as a trade of their own the other way, and all after it pair wrong. Only a trade open on the journal account
        the file is saved to, so the accounts picked decide how the trades are put together too."""
        return ti.preview(self.table, self.format, self.db, self._zone, self._mapping, account_ids=accounts,
                          orders_table=self.orders_table, busy_id=self.busy_id)

    def _show_preview(self):
        """(Re)builds the preview: at first, and after another time zone or other columns were chosen. Whatever you
        had ticked or unticked, and the accounts you picked, stay as they were; a trade whose flag changed (a
        look-alike on the old clock that is new on this one) takes its fresh tick instead."""
        kept_ticks = {_identity(c): (c.status, c.include) for _, c in self._ticks}
        kept_accounts = self._chosen_accounts()
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            preview = self._read(kept_accounts)
        except ti.CsvError as e:
            QApplication.restoreOverrideCursor()
            QMessageBox.warning(self, "Import", as_written(str(e)))
            return
        self.preview = preview
        parsed = preview.parsed
        self._loading = True
        try:
            if self._zone is None:
                self._detected = parsed.zone
            self._fill_accounts(kept_accounts)
            if self._chosen_accounts() != kept_accounts:   # at first: the accounts were only just picked
                self.preview = preview = self._read(self._chosen_accounts())
            for c in preview.candidates:   # your own ticks win over the fresh default, where nothing changed
                status, include = kept_ticks.get(_identity(c), (None, c.include))
                if status == c.status:
                    c.include = include
            if not self._asked and any(c.update is not None and c.update.ask for c in preview.candidates):
                self._asked = True
                self.fill_in.blockSignals(True)
                self.fill_in.setChecked(False)
                self.fill_in.blockSignals(False)
            self._fill_header()
            self._fill_rows()
        finally:
            self._loading = False
            QApplication.restoreOverrideCursor()
        self._count_changed()
        self.stack.setCurrentWidget(self.preview_page)
        self.go.setDefault(True)   # Enter imports (once something is ticked); Escape cancels

    def _fill_header(self):
        pv, parsed = self.preview, self.preview.parsed
        step = "  ·  step 2 of 2: check and import" if self.map_page is not None else ""
        names, label = self.table.name, parsed.label
        if self.orders_table is not None:
            names += f" + {self.orders_table.name}"
            label += " + Orders report (stops and targets only)"
        self.file_line.setText(f"{names}  ·  {label}{step}")
        self.add_orders.setText("Add Orders file…" if self.orders_table is None else "Use a different Orders file…")
        self._fill_counts()
        warnings = parsed.notes + parsed.order_warnings
        self.warnings.setText("\n".join(warnings))
        self.warnings.setVisible(bool(warnings))
        notes = [self.fallback_note] if self.fallback_note and self.map_page is None else []
        alone = parsed.format in ("tradovate_orders", "generic")   # beside Fills, the orders have notes of their own
        read = alone and parsed.order_source.kind == "orders"
        # a report can list an order once per change: the orders are counted, not their rows
        k = sum(o.status != om.FILLED for o in parsed.orders) if read else parsed.skipped
        if k:
            notes.append(f"{k} order{'s' * (k != 1)} that never filled (cancelled or rejected) left out."
                         + " Stop and limit orders among them were read for stop loss / take profit." * read
                         if alone else
                         "1 row that isn’t a live fill (inactive or repeated) left out." if k == 1 else
                         f"{k} rows that aren’t live fills (inactive or repeated) left out.")
        notes += parsed.order_notes
        self.notes.setText("\n".join(notes))
        self.notes.setToolTip(as_written(_sentence(parsed.order_details)) if parsed.order_details else "")
        self.notes.setVisible(bool(notes))

        self.zone_box.blockSignals(True)
        self.zone_box.clear()
        if parsed.zone_fixed:
            self.zone_box.addItem(parsed.zone.label, parsed.zone)
        else:
            for z in ti.zone_choices(self._detected):
                suffix = "  (assumed)" if z.assumed else "  (from the file)" if z.why else ""
                self.zone_box.addItem(z.label + suffix, z)
            self.zone_box.setCurrentIndex(max(0, next((i for i in range(self.zone_box.count())
                                                       if self.zone_box.itemData(i).key == parsed.zone.key), 0)))
        self.zone_box.blockSignals(False)
        self.zone_box.setEnabled(not parsed.zone_fixed)
        self.zone_box.setVisible(not parsed.zone_fixed)   # a zone the file states is plain text, not a greyed box
        self.zone_fixed.setText(parsed.zone.label)
        self.zone_fixed.setVisible(parsed.zone_fixed)
        why = parsed.zone.why or "chosen by you"
        self.zone_note.setText(f"{why[:1].upper() + why[1:]}. Everything below is shown in {home_zone.label()}, "
                               "the way the journal stores times.")
        self.pnl_note.setText(f"P/L {parsed.pnl_note}" if parsed.pnl_note else "")

    def _fill_counts(self):
        """The two grey lines at the top: how many trades, and for how many a stop loss or take profit was found."""
        pv = self.preview
        self.summary.setText(pv.summary())
        found = pv.protection_summary()
        self.protection.setText(found)   # (why an Orders file wasn't used is among the warnings already)
        self.protection.setVisible(bool(found) and pv.parsed.order_source.none_reason not in pv.parsed.order_warnings)

    def _add_orders(self):
        """Adds the Orders report to a Fills report that is already on screen (or swaps it for another one)."""
        path, _ = QFileDialog.getOpenFileName(self, "Import trades · choose the Tradovate Orders report",
                                              str(downloads_folder()), FILE_FILTER)
        if not path:
            return
        wanted = ti.ORDER_PARTNERS[self.format]
        try:
            table = ti.read_table(path)
            found = ti.detect_format(table)
            if found != wanted:
                what = (f"it’s the {ti.FORMATS[found][1].replace(' · ', ' ')}" if found else
                        "it’s Tradovate’s Cash History report" if ti.not_trades_reason(table) else
                        "the journal doesn’t know its columns")
                raise ti.CsvError(f"That isn’t a Tradovate Orders report ({what}). In Tradovate: Account > Reports > "
                                  "Orders, then Download CSV.")
        except ti.CsvError as e:
            QMessageBox.warning(self, "Import", as_written(f"{Path(path).name}\n\n{e}"))
            return
        shown, before = self.preview, self.orders_table
        self.orders_table = table
        self._show_preview()
        if self.preview is shown:   # it couldn't be rebuilt (and that was said): what is on screen still holds
            self.orders_table = before

    def _zone_changed(self):
        if self._loading:
            return
        self._zone = self.zone_box.currentData()
        if self._mapping is not None:
            self._mapping["zone"] = "" if self._zone.key == self._detected.key else self._zone.key
        self._show_preview()

    def _fill_accounts(self, kept: dict[str, int]):
        """One "save to account" row per account named in the file (one row when the file names none)."""
        for w in self._account_widgets:
            self.options.removeWidget(w)
            w.deleteLater()
        self._account_widgets, self._account_boxes = [], {}
        accounts = self.db.accounts()
        remembered = ti.saved_accounts(self.db)
        sticky = self.db.sticky_account_id()
        for r, name in enumerate(self.preview.accounts, start=1):
            label = ElidedLabel(caps("Save to account") if not name else caps("Account") + f"  {name}  →",
                                give_way=False, objectName="fieldLabel")
            label.setMaximumWidth(360)
            box = QComboBox()
            box.setMinimumWidth(230)
            for a in accounts:
                box.addItem(account_label(a.name, a.size), a.id)
            # what you picked a moment ago, else the account this name went to last time, else the one the journal
            # is on now. One that has been archived since isn't in the list: the next of them counts, not the first row
            wanted = (box.findData(a) for a in (kept.get(name), remembered.get(name), sticky) if a is not None)
            box.setCurrentIndex(next((i for i in wanted if i >= 0), 0))
            box.currentIndexChanged.connect(self._account_changed)
            self._account_boxes[name] = box
            self._account_widgets += [label, box]
            self.options.addWidget(label, r, 0)
            self.options.addWidget(box, r, 1)

    def _account_changed(self):
        """A trade is only a look-alike of one on the same account, and the file only goes on with a trade open on
        the account it is saved to, so the file is read again."""
        if self._loading or self.preview is None:
            return
        before = {_identity(c): (c.status, c.include) for c in self.preview.candidates}
        self.preview = self._read(self._chosen_accounts())   # (the same table as a moment ago: it reads again)
        for c in self.preview.candidates:
            status, include = before.get(_identity(c), (c.status, c.include))
            if status == c.status:
                c.include = include   # nothing changed for this one: keep your tick
        self._loading = True
        try:
            self._fill_header()
            self._fill_rows()
        finally:
            self._loading = False
        self._count_changed()

    def _fill_rows(self):
        t = self.rows
        self._widths = []   # (nothing to fit until every row is there again)
        t.setRowCount(0)
        t.clearSpans()
        self._ticks = []
        pv = self.preview
        known = self.db.symbols(active_only=False) + self.db.traded_symbols()
        for c in pv.candidates:
            r = t.rowCount()
            t.insertRow(r)
            if c.status != ti.OPEN:
                tick = QCheckBox()
                tick.setChecked(c.include)
                tick.toggled.connect(lambda on, c=c: self._ticked(c, on))
                tick.installEventFilter(self)
                holder = QWidget()
                box = QHBoxLayout(holder)
                box.setContentsMargins(0, 0, 0, 0)
                box.addWidget(tick, 0, Qt.AlignCenter)
                t.setCellWidget(r, C_TICK, holder)
                self._ticks.append((tick, c))
            fills = "\n".join(f"{f.side.title()} {fmt_num(f.qty)} @ {fmt_num(f.price)}   {_day(f.at)} {fmt_clock(f.at)}"
                              for f in c.fills)
            t.setItem(r, C_DATE, table_item(_day(c.start_at), tip=fills))
            t.setItem(r, C_TIME, table_item(self._times(c), tip=fills))
            trade = ti.to_trade(c, known, None, None) if c.entries else None
            tip = c.symbol if trade is None else (f"{c.symbol}  ·  saved as {trade.symbol or c.root}"
                                                  + (f", contract {trade.contract}" if trade.contract else ""))
            t.setItem(r, C_SYMBOL, table_item(c.symbol, tip=tip))
            t.setItem(r, C_SIDE, table_item(c.direction.title()))
            t.setItem(r, C_SIZE, table_item(fmt_num(c.contracts), True,
                                            tip="" if abs(c.traded - c.contracts) < ti.EPS or not c.entries else
                                            f"The biggest position held. {fmt_num(c.traded)} contracts were traded in "
                                            "all."))
            t.setItem(r, C_ENTRY, table_item(fmt_num(c.entry_price) if c.entry_price is not None else "—", True,
                                             tip=fills))
            t.setItem(r, C_EXIT, table_item(fmt_num(c.exit_price) if c.exit_price is not None else "—", True,
                                            tip=fills))
            pnl = c.pnl
            if c.status == ti.OPEN:
                t.setItem(r, C_PNL, table_item("—", True))
            elif pnl is None:
                t.setItem(r, C_PNL, table_item("—", True, tip=f"The journal has no dollar value per point for "
                                                              f"{c.root} (CONTRACT_SPECS in config.py), so the amount "
                                                              "is left at $0 for you to type in."))
            else:
                t.setItem(r, C_PNL, table_item("BE" if c.result == "breakeven" else money(pnl), True,
                                               None if c.result == "breakeven" else WIN if pnl > 0 else LOSS))
            self._fill_protection(r, c)
            if c.status == ti.NEW:
                t.setItem(r, C_STATUS, table_item("New", colour=MUTED))
            else:   # a few words in the column, the whole reason when the mouse rests on it
                closes = c.update is not None and c.update.closes is not None   # (its words: see _show_updates)
                short = (OPEN_HERE if closes else "Still open" if c.status == ti.OPEN else
                         "Check: may be wrong" if c.status == ti.DOUBT else
                         "Already in your journal" if c.certain else "Looks like one you have")
                t.setItem(r, C_STATUS, table_item(short, colour=MUTED if closes else WARN, tip=self._status_tip(c)))
        t.resizeColumnsToContents()   # from the trades only: a long unreadable row below must not stretch a column
        t.setColumnWidth(C_TICK, TICK_W)
        for c in range(C_DATE, C_STATUS):
            wide = t.columnWidth(c) + M
            t.setColumnWidth(c, min(wide, MAX_TEXT_W) if c in (C_TIME, C_SYMBOL) else wide)
        self._whole = {c: t.columnWidth(c) - M for c in CAN_BE_BRIEF}   # the width their whole text takes
        metrics = t.fontMetrics()
        around = t.sizeHintForColumn(C_DATE) - max((metrics.horizontalAdvance(_day(c.start_at)) for c in pv.candidates),
                                                   default=0)
        self._least = {column: around + max((metrics.horizontalAdvance(self._brief(c, column)) for c in pv.candidates),
                                            default=0) for column in CAN_BE_BRIEF}
        self._briefly = dict.fromkeys(CAN_BE_BRIEF, False)
        self._widths = [t.columnWidth(c) for c in range(C_STATUS)]
        for p in pv.parsed.problems:
            r = t.rowCount()
            t.insertRow(r)
            t.setItem(r, C_DATE, table_item(f"Row {p.line}", colour=MUTED, tip=p.text))
            t.setItem(r, C_TIME, table_item("Couldn’t be read: " + p.reason, colour=WARN, tip=p.text))
            t.setSpan(r, C_TIME, 1, C_PNL - C_TIME + 1)
            t.setItem(r, C_STATUS, table_item("Not imported", colour=MUTED, tip=p.text))
        self._fit_columns()
        nothing = t.rowCount() == 0
        t.setVisible(not nothing)
        self.empty.setVisible(nothing)
        if nothing:
            self.empty.setText("No trades were found in this file.")
        # Tab: the time zone, the account boxes, Select all, Fill in, the tick boxes, then the buttons
        before = self.zone_box
        for w in (*self._account_boxes.values(), self.select_all, self.fill_in, *(tick for tick, _ in self._ticks),
                  self.back, self.add_orders, self.cancel, self.go):
            QWidget.setTabOrder(before, w)
            before = w

    def _fill_protection(self, r: int, c: ti.Candidate):
        """Stop, Take profit, Risk and R of one trade: the value, or a dash or a word, with where it comes from (or
        why there is none) as the tooltip."""
        p = c.protection

        def put(column: int, text: str, tip: str, muted: bool = False):
            self.rows.setItem(r, column, table_item(text, True, MUTED if muted else None, tip))

        if p.stop is not None:
            put(C_STOP, fmt_num(p.stop), _sentence(p.stop_note))
        elif p.stop_state == om.NO_SOURCE or c.status == ti.OPEN:
            put(C_STOP, "—", _sentence(p.stop_note), muted=True)
        else:   # a trade in doubt isn't looked up: that is not the same as having no stop
            doubtful = c.status == ti.DOUBT or bool(c.doubt)
            put(C_STOP, "Unclear" if doubtful else STOP_WORDS[p.stop_state], _sentence(p.stop_note))

        tips, note = [], p.target_note
        if len(p.targets) > 1:
            listed = " · ".join(fmt_num(v) + " (filled)" * (v in p.targets_hit) for v in p.targets)
            what = "Take profits" if self.preview.parsed.order_source.kind == "columns" else "Take-profit orders"
            tips.append(f"{what}: {listed}. The furthest from the entry is saved as the Take profit; all are kept on "
                        "the trade.")
            note = note.removeprefix(f"from your limit orders at {listed}; the furthest from the entry is the Take "
                                     "profit. ")
        tips.append(note)
        if p.target_check and p.target_check not in note:
            tips.append(p.target_check)
        more = f" +{len(p.targets) - 1}" if len(p.targets) > 1 else ""
        put(C_TP, (fmt_num(p.target) + more if p.targets else "—") + " ?" * bool(p.target_check),
            "\n".join(map(_sentence, tips)), muted=not p.targets and not p.target_check)

        put(C_RISK, "—" if p.risk is None else money(p.risk, signed=False), _sentence(p.risk_note),
            muted=p.risk is None)
        if p.risk and c.pnl is not None:
            put(C_R, f"{c.pnl / p.risk:+.2f}R", "P/L ÷ risk")
        else:
            put(C_R, "—", _sentence(p.risk_note), muted=True)
        u = c.update
        if u is None or c.include:
            return
        # Already in the journal, and the file lists orders: what that trade will have once Import is pressed.
        sets = u.sets if self._fills_in(c) else {}
        for column, name, found, text in ((C_STOP, "stop_price", p.stop, fmt_num),
                                          (C_TP, "target_price", p.target, fmt_num),
                                          (C_RISK, "risk_amount", p.risk, lambda v: money(v, signed=False))):
            if u.own[name] is not None:
                put(column, text(u.own[name]), "What the trade has once it is closed." if u.closes else
                    "Already in your journal: kept.", muted=True)
            elif name in sets:
                if column == C_RISK:
                    put(column, text(sets[name]), _sentence(u.risk_note))
            elif found is not None or name in u.sets:   # there is one, but it isn't filled in
                put(column, "—", _sentence(u.blank.get(name) or u.nothing or "not filled in: the box above the list is "
                                                                             "unticked"), muted=True)
        risk = sets.get("risk_amount", u.own["risk_amount"])
        if risk and u.pnl is not None:
            put(C_R, f"{u.pnl / risk:+.2f}R", "P/L in your journal ÷ risk")
        else:
            put(C_R, "—", "No risk, so no R.", muted=True)

    def _status_tip(self, c: ti.Candidate) -> str:
        """Why a trade is flagged, and what an Orders file adds to it when it is in the journal already."""
        u, lines = c.update, []
        # (a look-alike's reason says how the two differ; one that is ticked is imported a second time instead)
        if u is not None and not c.include and (c.certain or u.closes or u.nothing == ti.LOOK_ALIKE):
            lines.append(f"{'Still open in your journal' if u.closes else 'To fill in'}: {u.added()}"
                         if self._fills_in(c) else
                         "Not filled in: the box above the list is unticked" if u.adds else
                         f"{'Not filled in' if u.blocked else 'Nothing to fill in'}: {u.nothing}")
            if u.kept:
                lines.append(f"Kept: {', '.join(u.kept)}")
        return "\n".join([c.reason[:1].upper() + c.reason[1:] + "."] + [_sentence(line) for line in lines])

    def _fills_in(self, c: ti.Candidate) -> bool:
        """Whether pressing Import fills in this trade, which is already in the journal. (Not when it is ticked: then it
        is imported a second time.)"""
        return c.update is not None and c.update.adds and not c.include and self.fill_in.isChecked()

    def _brief(self, c: ti.Candidate, column: int) -> str:
        """Date as '8 Dec', Time as '12:30 am' (when the trade began)."""
        return f"{c.start_at.day} {c.start_at:%b}" if column == C_DATE else self._times(c).partition(" →")[0]

    def _fit_columns(self):
        """Keeps the Status column inside the window: the other columns take the width they would like, and give way
        when there isn't room for all of them."""
        t, header, widths = self.rows, self.rows.horizontalHeader(), list(self._widths)
        room = t.viewport().width()

        def give_way(status: int, steps):
            for c, least in steps:
                over = sum(widths) + status - room
                if over > 0:
                    widths[c] -= min(over, max(widths[c] - max(least, header.sectionSizeHint(c)), 0))

        spaced = range(C_DATE, C_STATUS)
        each = min(max(-((room - sum(widths) - STATUS_W) // len(spaced)), 0), M)   # the spacing, evenly
        give_way(STATUS_W, [(c, widths[c] - each) for c in spaced])
        give_way(STATUS_W, GIVE_WAY)
        held = min(max(t.sizeHintForColumn(C_STATUS), header.sectionSizeHint(C_STATUS)), STATUS_W)
        give_way(held, self._least.items())
        for column in CAN_BE_BRIEF:
            brief = widths[column] < self._whole[column]
            if brief != self._briefly[column]:
                self._briefly[column] = brief
                for r, c in enumerate(self.preview.candidates):
                    whole = _day(c.start_at) if column == C_DATE else self._times(c)
                    t.item(r, column).setText(self._brief(c, column) if brief else whole)
        self._fitting = True
        try:
            header.setStretchLastSection(sum(widths) + held <= room)
            for c, width in enumerate([*widths, max(room - sum(widths), held)]):
                t.setColumnWidth(c, width)
        finally:
            self._fitting = False

    def _column_dragged(self, column: int, _old: int, new: int):
        if not self._fitting and column < len(self._widths):
            self._widths[column] = new   # the width you gave it is the one it would like from now on

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Resize and self._widths and obj is self.rows.viewport():
            self._fit_columns()
        elif event.type() == QEvent.FocusIn and event.reason() in (Qt.TabFocusReason, Qt.BacktabFocusReason):
            for r in range(self.rows.rowCount()):   # a tick box reached with Tab: never one you can't see
                if self.rows.cellWidget(r, C_TICK) is obj.parentWidget():
                    self.rows.scrollTo(self.rows.model().index(r, C_TICK))
        return super().eventFilter(obj, event)

    @staticmethod
    def _times(c: ti.Candidate) -> str:
        if not c.has_entry_time:
            return "no time in the file"
        if not c.entries:   # only closing fills
            return "… → " + fmt_clock(c.exit_at, False)
        text = fmt_clock(c.entry_at, False)
        if c.exit_at is None:
            return text + " → still open"
        if not c.has_exit_time:
            return text
        text += " → " + fmt_clock(c.exit_at, False)
        days = c.days_later
        return text + (f"  (+{days} day{'s' * (days != 1)})" if days else "")

    def _ticked(self, c: ti.Candidate, on: bool):
        c.include = on
        self._count_changed()

    def _select_all(self):
        """Ticks every new trade; a second click unticks everything. Trades flagged as already in the journal (or as
        possibly wrong) are never ticked from here, only one by one."""
        fresh = [(tick, c) for tick, c in self._ticks if c.status == ti.NEW]
        on = not (fresh and all(c.include for _, c in fresh))
        for tick, c in self._ticks:
            want = on and c.status == ti.NEW
            tick.blockSignals(True)
            tick.setChecked(want)
            tick.blockSignals(False)
            c.include = want
        self._count_changed()

    def _show_updates(self):
        """The tick box that fills in the blanks of trades already in the journal, and the cells that go with it. Which
        lines there are above the list doesn't follow the ticks: the rows would move away under the mouse."""
        known = [(r, c) for r, c in enumerate(self.preview.candidates) if c.update is not None]
        for tick, c in self._ticks:   # one that closes a trade of the journal can't be a second trade as well
            closes = c.update is not None and c.update.closes is not None
            tick.setEnabled(not closes)
            tick.setToolTip("Use the box above the list to close this trade" if closes else "")
            if closes and c.include:
                c.include = False
                tick.blockSignals(True)
                tick.setChecked(False)
                tick.blockSignals(False)
        n = sum(c.update.adds and not c.include for _, c in known)
        closes = sum(c.update.closes is not None for _, c in known)
        asks = any(c.update.ask for _, c in known)
        self.fill_in.setText(f"Close {closes} trade{'s' * (closes != 1)} still open in your journal"
                             + (", and fill in what’s missing on the others" if n > closes else "")
                             + (". Tick this only if you’re out of the whole position: this kind of file doesn’t show "
                                "contracts that are still open." if asks else "") if closes else
                             f"Fill in what’s missing on {n} trade{'s' * (n != 1)} already in your journal (stop loss, "
                             "take profit, risk" + ", partials" * any(c.update.ending is not None for _, c in known)
                             + "). Nothing already there is changed.")
        self.fill_in.setEnabled(n > 0)
        self.fill_in.setVisible(any(c.update.adds for _, c in known))
        left = _grouped([(c.update.label, c.update.nothing) for _, c in known if c.update.blocked], 3)
        self.left_alone.setText("\n".join(f"Not filled in on {line}" for line in left))
        self.left_alone.setVisible(bool(left))
        if not known:
            return
        for r, c in known:
            self._fill_protection(r, c)   # (these depend on the tick boxes)
            self.rows.item(r, C_STATUS).setToolTip(as_written(self._status_tip(c)))
            if c.update.closes is not None:
                self.rows.item(r, C_STATUS).setText(CLOSES_IT if self._fills_in(c) else OPEN_HERE)
        for column in (C_STOP, C_TP, C_RISK, C_R):
            self._widths[column] = max(self._widths[column], self.rows.sizeHintForColumn(column))
        self._fit_columns()

    def _count_changed(self):
        self._show_updates()
        n = sum(c.include for _, c in self._ticks)
        done = [c.update for c in self.preview.candidates if self._fills_in(c)]
        closes = sum(u.closes is not None for u in done)
        k = len(done) - closes
        fresh = [c for _, c in self._ticks if c.status == ti.NEW]
        does_what = [x for x in (("Import", n), ("Close", closes), ("Fill in", k)) if x[1]]
        only_closes = not fresh and any(c.update is not None and c.update.closes is not None for _, c in self._ticks)
        (does, count), *rest = does_what or [("Close" if only_closes else "Import", 0)]
        self.go.setText(f"{does} {count} trade{'s' * (count != 1)}"
                        + "".join(f", {also.lower()} {more}" for also, more in rest))
        self.go.setEnabled(n > 0 or bool(done))
        self.select_all.setEnabled(bool(fresh))
        self.select_all.blockSignals(True)
        self.select_all.setChecked(bool(fresh) and all(c.include for c in fresh))
        self.select_all.blockSignals(False)
        self.select_all.setText(f"Select all  ({n} of {len(self._ticks)} ticked)" if self._ticks else "Select all")

    # ---- importing -------------------------------------------------------------------------------------------------

    def _import(self):
        chosen = [c for _, c in self._ticks if c.include]
        updates = [c.update for c in self.preview.candidates if self._fills_in(c)]
        if not chosen and not updates:
            return
        # The journal may have changed while this window was open (the fill review): check once more. (The trades
        # to fill in are checked one by one as they are written.)
        late = self.preview.mark_late(self.db, chosen, self._chosen_accounts()) if chosen else []
        if late:
            self._loading = True
            try:
                self._fill_counts()
                self._fill_rows()
            finally:
                self._loading = False
            self._count_changed()
            n = len(late)
            QMessageBox.information(
                self, "Import",
                f"{n} of these trades {'was' if n == 1 else 'were'} added to your journal while this window was open, "
                f"so {'it is' if n == 1 else 'they are'} now flagged and unticked. Check the list and press Import "
                "again.")
            return
        doubles = [c for c in chosen if c.status == ti.DUPLICATE]
        if doubles:
            n = len(doubles)
            ask = QMessageBox.question(
                self, "Import",
                f"{n} of the ticked trades look{'s' * (n == 1)} like {'a trade' if n == 1 else 'trades'} already in "
                "your journal. Import " + ("it" if n == 1 else "them") + " anyway? You’d have "
                + ("it" if n == 1 else "them") + " twice.",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if ask != QMessageBox.Yes:
                return
        accounts = self._chosen_accounts()
        for c in self.preview.candidates:   # only what is ticked on screen is saved
            c.include = c in chosen
        self.go.setEnabled(False)
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            total = len(chosen)

            def progress(done: int, of: int):
                if done % 10 == 0 or done == of:
                    self.go.setText(f"Importing {done} of {of}…")
                    QApplication.processEvents()

            saved = ti.save(self.db, self.preview.candidates, accounts, progress=progress if total > 20 else None,
                            updates=updates)
        except Exception as e:  # noqa: BLE001 (e.g. the database is locked): say so, and let them try again
            QApplication.restoreOverrideCursor()
            QMessageBox.warning(self, "Import", as_written(f"Nothing was imported: {e}"))
            self._count_changed()
            return
        self.saved = saved   # from here on the journal has changed, whatever else happens
        forgotten = self._remember(accounts) if chosen else []
        QApplication.restoreOverrideCursor()
        n = len(saved.trade_ids)
        lines = [f"Imported {n} trade{'s' * (n != 1)}, tagged “{ti.TAG_NAME}”."] if chosen else []
        if n:
            lines.append(self._still_to_do([c.protection for c in chosen if c.saved_id is not None]))
        if updates:
            lines += self._filled_in(updates, saved)
        # Every ticked trade is either saved or listed with its reason: one that is neither must not vanish unseen.
        told = {id(c) for c, _why in saved.failed}
        failed = saved.failed + [(c, "it wasn’t saved, and no reason was given") for c in chosen
                                 if c.saved_id is None and id(c) not in told]
        if failed:
            lines.append("")
            lines.append("Couldn’t import:")
            lines += [f"•  {_day(c.entry_at)} {c.symbol}: {why}" for c, why in failed]
        no_copy = bool(n) and saved.backup is None
        if no_copy or forgotten:
            lines.append("")
        if no_copy:
            lines.append("No safety copy of your journal could be made before this import.")
        if forgotten:
            lines.append(f"Couldn’t be remembered for next time: {', '.join(forgotten)}.")
        show = QMessageBox.warning if failed or no_copy or saved.update_skipped else QMessageBox.information
        show(self, "Import", as_written("\n".join(lines)))   # (symbols and reasons from the file among them)
        self.accept()

    def _filled_in(self, updates: list[ti.Update], saved: ti.Saved) -> list[str]:
        """What was filled in on the trades already in the journal, and every one of them that was left alone, with the
        reason."""
        written = set(saved.updated_ids)
        closed = [u for u in updates if u.trade_id in written and u.closes is not None]
        done = [u for u in updates if u.trade_id in written and u.closes is None]
        lines = [f"The trade of {u.label} was still open in your journal. {' '.join(u.said)}" for u in closed]
        if not (done or closed):
            lines = ["Nothing was filled in on the trades already in your journal."]
        if done:
            k = len(done)
            counts = [(word, sum(column in u.sets for u in done)) for column, word in ti.FILLED_IN.items()]
            counts.append(("the list of take-profit prices",
                           sum(not set(ti.FILLED_IN) & set(u.sets) and u.take_profits is not None for u in done)))
            counts.append(("partials", sum(u.ending is not None for u in done)))
            lines.append(f"Filled in on {k} trade{'s' * (k != 1)} already in your journal: "
                         + ", ".join(word + f" on {n}" * (k > 1) for word, n in counts if n) + ".")
            missing = sum(u.unfinished for u in done)
            if missing:
                lines[-1] += (" It" if k == 1 else f" {missing} of them") + (
                    f" still need{'s' * (missing == 1)} a stop loss or risk.")
        left = [(u.label, why) for u, why in saved.update_skipped]
        for c in self.preview.candidates:
            u = c.update
            if u is not None and not u.adds and not c.include:
                # (the whole reason can be about one order of one trade: a few words do for a list of trades)
                short = (NOT_FOUND[c.protection.stop_state] if "stop_price" in u.blank else
                         "no take profit that can be used in the Orders file" if "target_price" in u.blank else "")
                left.append((u.label, short if short and not u.blocked else u.nothing))
        if left:
            lines += ["", "Not filled in:"] + [f"•  {line}" for line in _grouped(left, 30)]
        return lines

    @staticmethod
    def _still_to_do(saved: list[om.Protection]) -> str:
        """What was filled in on the trades just imported, and what is left for you."""
        missing = sum(p.stop is None or p.risk is None for p in saved)
        done = len(saved) - missing
        if not any(p.stop is not None or p.targets for p in saved):
            return ("Stop loss, take profit, risk, strategy and notes are blank. To find them, tick "
                    f"“{ti.TODO_LABEL}” above the Journal list.")
        where = f": tick “{ti.TODO_LABEL}” above the Journal list."
        if not missing:
            text = "Stop loss and risk were filled in" + (f" on all {done}." if done > 1 else ".")
        elif done:
            text = (f"Stop loss and risk were filled in on {done}; {missing} still need{'s' * (missing == 1)} them"
                    + where)
        else:
            text = f"{missing} still need{'s' * (missing == 1)} a stop loss or risk" + where
        return text + " Strategy and notes are blank for you to add."

    def _remember(self, accounts: dict[str, int]) -> list[str]:
        """Keeps this import's choices for the next one. The trades are saved by now, so a choice that can't be kept
        stops nothing: it is returned, to be mentioned in the result."""
        jobs = [("the account you chose", lambda: ti.remember_accounts(self.db, accounts))]
        if self._mapping is not None and self.format == "generic":
            jobs.append(("which column is which", lambda: ti.remember_mapping(self.db, self.table, self._mapping)))
        forgotten = []
        for what, job in jobs:
            try:
                job()
            except Exception:  # noqa: BLE001 (e.g. the database is locked)
                log_error(f"remembering {what} after an import")
                forgotten.append(what)
        return forgotten


def downloads_folder() -> Path:
    """Where Windows says downloads go (the folder may have been moved, to OneDrive or another drive), else the usual
    Downloads folder, or the home folder when neither is there."""
    found = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DownloadLocation)
    for folder in ([Path(found)] if found else []) + [Path.home() / "Downloads"]:
        if folder.is_dir():
            return folder
    return Path.home()


def pick_files(parent, source: str) -> list[str]:
    """The file chooser, always opening in Downloads. Several files can be picked: an Orders report goes with a Fills
    report."""
    what = ("choose the Tradovate file (hold Ctrl to pick Fills and Orders together)" if source == "tradovate" else
            f"choose the {ti.SOURCES[source]} file")
    paths, _ = QFileDialog.getOpenFileNames(parent, f"Import trades · {what}", str(downloads_folder()), FILE_FILTER)
    return paths


def run_import(parent, db, source: str, path: str | list[str] | None = None,
               busy_id: int | None = None) -> ti.Saved | None:
    """The whole import, from choosing the file (or the Fills and Orders reports together) to the result. Returns what
    was saved, or None if nothing was. `busy_id`: see ImportDialog."""
    paths = pick_files(parent, source) if path is None else [path] if isinstance(path, (str, Path)) else list(path)
    if not paths:
        return None
    about = ""   # the file (or files) a message is about
    try:
        if len(paths) > 2:
            raise ti.too_many_files(len(paths))
        tables = []
        for p in paths:
            about = Path(p).name
            tables.append(ti.read_table(p))
            if ti.detect_format(tables[-1]) is None and (why := ti.not_trades_reason(tables[-1])):
                raise ti.CsvError(why)
        about = " + ".join(t.name for t in tables)
        table, orders_table = ti.sort_files(tables)
        about = table.name
        fmt = ti.detect_format(table)
        if fmt is not None:   # a known export that still can't be used (e.g. re-saved in a spreadsheet): say so now
            ti.parse(table, fmt)
    except ti.CsvError as e:
        QMessageBox.warning(parent, "Import", as_written(f"{about}\n\n{e}" if about else str(e)))
        return None
    dialog = ImportDialog(db, table, source, parent, orders_table=orders_table, busy_id=busy_id)
    dialog.exec()
    return dialog.saved
