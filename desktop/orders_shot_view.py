"""The "Import from Orders screenshot" window: add pictures of TradingView's trading panel (a file, a paste, or dropped
in), see what was read from each, correct anything marked, then Continue: the trade review opens with it.
Nothing is saved here (and nothing is saved there until Apply).
"""
from __future__ import annotations

from collections import Counter
from datetime import date
from pathlib import Path

from PySide6.QtCore import QStandardPaths, Qt
from PySide6.QtGui import QColor, QGuiApplication, QImage, QKeySequence, QPainter, QPixmap, QShortcut
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QComboBox, QDialog, QFileDialog, QHBoxLayout,
                               QHeaderView, QLabel, QListWidget, QListWidgetItem, QMessageBox, QPushButton, QSplitter,
                               QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

import orders_shot as osh
import home_zone
from price_reader import INSTALL_HELP
from style import L, M, S, WARN, WARN_TINT
from widgets import as_written

PICTURES = "Pictures (*.png *.jpg *.jpeg *.bmp *.webp)"
COMMON_ZONES = ("UTC", "Europe/London", "America/New_York", "America/Chicago", "Asia/Singapore", "Asia/Tokyo",
                "Australia/Sydney", "Pacific/Auckland")


def zones() -> list[str]:
    """Your home time zone first, then this PC's, then the ones charts are often set to."""
    out = []
    for z in (home_zone.name(), home_zone.pc_zone(), *COMMON_ZONES):
        if z not in out:
            out.append(z)
    return out
INTRO = ("Take a screenshot of TradingView’s trading panel on Orders, with All chosen (Order history works too), its "
         "column names showing. Paper trading: add a picture of the Activity log as well, for the fill times. "
         "Pictures are read on this PC; nothing is sent anywhere.")
NEEDS_LOG = ("These Orders show no fill time (paper trading shows only when an order was placed). Take the screenshot "
             "on Order history instead (it shows when each order filled), or add a picture of the Activity log with the "
             "same orders in it: the fill times are taken from there.")
CANT_USE = "{what}: can’t be used ({why}). Use Orders, or Order history."
NO_FILLS = ("None of the orders in this picture filled ({statuses}), so there’s no trade in it to fill in. Take "
            "the screenshot after your order has filled: Orders with All chosen, or Order history.")
WHY_NOT = "Continue to review is off: {why}"
FILL_ANYWAY = ("None of the orders in this picture filled ({statuses}). Fill in the trade puts what they asked for into "
               "the trade (symbol, entry, stop, take profit, size, time) and says in its notes that the order never "
               "filled. Nothing is saved until you press Save trade.")


class OrdersShotDialog(QDialog):
    """After exec(): `payload` is the message for the trade review, or None when cancelled."""

    def __init__(self, parent=None, today: date | None = None, pictures: list[osh.Picture] | None = None,
                 title: str = "Import from Orders screenshot", allow_unfilled: bool = False):
        """`pictures`: already read (a pasted screenshot), shown for checking; more can be added as usual.
        `allow_unfilled`: pictures whose orders never filled can still be continued with: the payload then carries
        "unfilled" (orders_shot.unfilled_plan), for the trade being edited."""
        super().__init__(parent)
        self.allow_unfilled = allow_unfilled
        self.payload: dict | None = None
        self.pictures: list[osh.Picture] = []
        self.today = today or home_zone.today()   # the journal's own day: a time read without a date is on it
        self._filling = False
        self.setWindowTitle(title)
        self.setAcceptDrops(True)
        width, height = 1180, 760
        screen = (parent.screen() if parent is not None else None) or QGuiApplication.primaryScreen()
        if screen is not None:
            room = screen.availableGeometry()
            width, height = min(width, room.width() - 40), min(height, room.height() - 60)
        self.resize(width, height)

        root = QVBoxLayout(self)
        root.setContentsMargins(L, L, L, L)
        root.setSpacing(M)
        root.addWidget(QLabel(title, objectName="h2"))
        intro = QLabel(INTRO, objectName="muted", wordWrap=True)
        root.addWidget(intro)

        tools = QHBoxLayout()
        tools.setSpacing(S)
        self.add_btn = QPushButton("Add picture…")
        self.add_btn.clicked.connect(self.add_files)
        self.paste_btn = QPushButton("Paste picture")
        self.paste_btn.setToolTip("Ctrl+V: a screenshot you just took (Windows + Shift + S)")
        self.paste_btn.clicked.connect(self.paste)
        self.remove_btn = QPushButton("Remove picture")
        self.remove_btn.clicked.connect(self.remove_current)
        for b in (self.add_btn, self.paste_btn, self.remove_btn):
            tools.addWidget(b)
        tools.addStretch()
        self.summary = QLabel("", objectName="muted", textFormat=Qt.PlainText)   # (names the picture's file)
        tools.addWidget(self.summary)
        root.addLayout(tools)

        split = QSplitter(Qt.Horizontal)
        self.list = QListWidget(objectName="plainList")
        self.list.currentRowChanged.connect(self._show_picture)
        split.addWidget(self.list)
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(S)
        self.empty = QLabel("Add a picture to begin: Add picture…, Paste picture (Ctrl+V), or drop a file here.",
                            objectName="empty", alignment=Qt.AlignCenter, wordWrap=True)
        rl.addWidget(self.empty, 1)
        self.table = QTableWidget(0, 0)
        self.table.setSelectionBehavior(QAbstractItemView.SelectItems)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.itemChanged.connect(self._edited)
        self.table.currentCellChanged.connect(lambda r, c, *_: self._show_row(r, c))
        rl.addWidget(self.table, 1)
        self.strip_title = QLabel("The selected cell in your picture, with its column name", objectName="caption")
        rl.addWidget(self.strip_title)
        self.strip = QLabel(objectName="imageBox", alignment=Qt.AlignLeft | Qt.AlignVCenter)
        self.strip.setMinimumHeight(40)
        rl.addWidget(self.strip)
        self.picture_note = QLabel("", objectName="overrideMark", wordWrap=True, textFormat=Qt.PlainText)
        rl.addWidget(self.picture_note)
        split.addWidget(right)
        split.setStretchFactor(1, 1)
        split.setSizes([240, width - 240])
        root.addWidget(split, 1)

        self.note = QLabel("", objectName="overrideMark", wordWrap=True, textFormat=Qt.PlainText)
        root.addWidget(self.note)
        bottom = QHBoxLayout()
        bottom.setSpacing(S)
        bottom.addWidget(QLabel("Times in the pictures are in", objectName="caption"))
        self.zone = QComboBox()
        for z in zones():
            self.zone.addItem(z.replace("_", " ") + (" (your home time zone)" if z == home_zone.name() else ""), z)
        self.zone.setToolTip("TradingView shows the trading panel’s times in your chart’s time zone")
        bottom.addWidget(self.zone)
        bottom.addStretch()
        self.checked_btn = QPushButton("Mark selected as checked")
        self.checked_btn.setToolTip("You compared the marked readings with the picture and they are right")
        self.checked_btn.clicked.connect(self.mark_checked)
        bottom.addWidget(self.checked_btn)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        bottom.addWidget(cancel)
        self.go = QPushButton("Continue to review", objectName="primary")
        self.go.setDefault(True)
        self.go.clicked.connect(self._continue)
        bottom.addWidget(self.go)
        root.addLayout(bottom)

        QShortcut(QKeySequence.Paste, self, activated=self._paste_unless_editing)
        for pic in pictures or []:
            self.add_read(pic)
        self._refresh()

    # ---- adding pictures ---------------------------------------------------------------------------------------
    def add_files(self):
        start = QStandardPaths.writableLocation(QStandardPaths.PicturesLocation)
        files, _ = QFileDialog.getOpenFileNames(self, "Add a screenshot of TradingView's trading panel", start, PICTURES)
        for f in files:
            self.add_image(QImage(f), Path(f).name)

    def _paste_unless_editing(self):
        if self.table.state() != QAbstractItemView.EditingState:
            self.paste()

    def paste(self):
        img = QApplication.clipboard().image()
        if img.isNull():
            QMessageBox.information(self, "Paste picture", "There’s no picture to paste. Take a screenshot first "
                                    "(Windows + Shift + S), then press Paste picture.")
            return
        self.add_image(img, f"Pasted picture {sum(1 for p in self.pictures if p.label.startswith('Pasted')) + 1}")

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls() or event.mimeData().hasImage():
            event.acceptProposedAction()

    def dropEvent(self, event):
        data = event.mimeData()
        if data.hasImage():
            self.add_image(QImage(data.imageData()), "Dropped picture")
        for url in data.urls():
            if url.isLocalFile():
                self.add_image(QImage(url.toLocalFile()), Path(url.toLocalFile()).name)

    def add_image(self, img: QImage, label: str):
        if osh.find_tesseract() is None:
            QMessageBox.information(self, "Tesseract needed", INSTALL_HELP)
            return
        taken = {p.label for p in self.pictures}
        name, n = label, 2
        while name in taken:
            name, n = f"{label} ({n})", n + 1
        self.summary.setText(f"Reading {name}…")
        QApplication.setOverrideCursor(Qt.WaitCursor)
        QApplication.processEvents()
        try:
            pic = osh.read_picture(img, name, self.today)
        finally:
            QApplication.restoreOverrideCursor()
        self.add_read(pic)

    def add_read(self, pic: osh.Picture):
        """A picture that has been read already."""
        self.pictures.append(pic)
        osh.cross_check_pictures(self.pictures)
        self.list.addItem(QListWidgetItem(""))
        self._refresh()
        self.list.setCurrentRow(len(self.pictures) - 1)

    def remove_current(self):
        i = self.list.currentRow()
        if 0 <= i < len(self.pictures):
            del self.pictures[i]
            self.list.takeItem(i)
            self._refresh()
            self._show_picture(self.list.currentRow())

    # ---- showing one picture -----------------------------------------------------------------------------------
    def _shown_columns(self, pic: osh.Picture) -> list[int]:
        if pic.activity:
            return list(range(len(pic.headers)))
        cols = pic.columns
        return sorted(set(cols.values()))

    def _show_picture(self, i: int):
        pic = self.pictures[i] if 0 <= i < len(self.pictures) else None
        self.empty.setVisible(pic is None)
        for w in (self.table, self.strip_title, self.strip):
            w.setVisible(pic is not None and not pic.error)
        self.picture_note.setText(self._picture_problem(pic) if pic else "")
        self.picture_note.setVisible(bool(self.picture_note.text()))
        if pic is None or pic.error:
            return
        shown = self._shown_columns(pic)
        self._filling = True
        self.table.clear()
        self.table.setColumnCount(len(shown))
        self.table.setRowCount(len(pic.rows))
        self.table.setHorizontalHeaderLabels([pic.headers[c] for c in shown])
        for r, row in enumerate(pic.rows):
            for j, c in enumerate(shown):
                self.table.setItem(r, j, self._item(row[c], c))
        self._filling = False
        self.table.setCurrentCell(0, 0) if pic.rows else self.strip.clear()

    def _item(self, cell: osh.Cell, col: int) -> QTableWidgetItem:
        item = QTableWidgetItem(cell.text)
        item.setData(Qt.UserRole, col)
        if cell.open_doubt:
            item.setBackground(QColor(WARN_TINT))
            item.setForeground(QColor(WARN))
            item.setToolTip(as_written(f"“{cell.text}” {cell.open_doubt}" if cell.text else
                                       f"Nothing read: {cell.open_doubt}"))   # (what was read: shown as written)
        else:
            item.setToolTip("")
        if col in self._number_columns():
            item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
        return item

    def _number_columns(self) -> set[int]:
        pic = self._current()
        if pic is None:
            return set()
        return {i for k, i in pic.columns.items() if k in osh.NUMBERS or k == "orderId"}

    def _current(self) -> osh.Picture | None:
        i = self.list.currentRow()
        return self.pictures[i] if 0 <= i < len(self.pictures) else None

    def _show_row(self, r: int, c: int = 0):
        """The picture's header row and the selected row, around the selected cell, at full size (enlarged when the
        picture is small): what was read can be compared with what TradingView showed."""
        pic = self._current()
        item = self.table.item(r, max(c, 0)) if r >= 0 else None
        if pic is None or pic.image is None or item is None or not 0 <= r < len(pic.bands) or not pic.edges:
            self.strip.clear()
            return
        col = item.data(Qt.UserRole)
        zoom = 1.5 if pic.image.height() < 1200 else 1.0
        room = int(max(300, self.strip.width() - 8) / zoom)
        middle = (pic.edges[col] + pic.edges[col + 1]) // 2
        left = max(pic.span[0], min(middle - room // 2, pic.span[1] - room))
        width = min(room, pic.span[1] - left)

        def band(y0, y1):
            pad = max(3, (y1 - y0) // 2)
            return pic.image.copy(left, max(0, y0 - pad), width, (y1 - y0) + 2 * pad)

        head, row = band(*pic.header_band), band(*pic.bands[r])
        both = QImage(width, head.height() + row.height(), QImage.Format_RGB32)
        both.fill(QColor("#000000"))
        painter = QPainter(both)
        painter.drawImage(0, 0, head)
        painter.drawImage(0, head.height(), row)
        painter.setPen(QColor(WARN))
        x0, x1 = pic.edges[col] - left, pic.edges[col + 1] - left
        painter.drawRect(max(0, x0), head.height(), min(width - 1, x1) - max(0, x0), row.height() - 1)
        painter.end()
        self.strip.setPixmap(QPixmap.fromImage(both.scaled(int(both.width() * zoom), int(both.height() * zoom),
                                                           Qt.KeepAspectRatio, Qt.SmoothTransformation)))

    def _picture_problem(self, pic: osh.Picture) -> str:
        if pic.error == osh.TESSERACT_MISSING:
            return "Tesseract isn’t installed, so the picture can’t be read. " + INSTALL_HELP.split("\n\n")[0]
        if pic.error:
            return pic.error
        if pic.activity:
            return ""
        cols = pic.columns
        if osh.never_filled(pic):
            counts = Counter(row[cols["status"]].text or "status not read" for row in pic.rows)
            statuses = ", ".join(f"{n} {status}" for status, n in counts.most_common())
            return (FILL_ANYWAY if self.allow_unfilled else NO_FILLS).format(statuses=statuses)
        missing = [k for k in osh.FILL_NEEDS if k not in cols] + (["quantity"] if not ({"qty", "filledQty"} & set(cols))
                                                                 else [])
        if missing == ["time"] and "orderId" in cols:
            return "" if any(p.activity for p in self.pictures) else NEEDS_LOG
        if missing:
            return CANT_USE.format(what=pic.what(), why="no " + ", ".join(missing) + " column")
        return ""

    # ---- corrections -------------------------------------------------------------------------------------------
    def _edited(self, item: QTableWidgetItem):
        if self._filling:
            return
        pic = self._current()
        if pic is None:
            return
        cell = pic.rows[item.row()][item.data(Qt.UserRole)]
        cell.text, cell.doubt, cell.checked = " ".join(item.text().split()), "", True
        if self._comma_decimal(pic, item.data(Qt.UserRole), cell):   # typed the way it was shown: still not a number
            cell.doubt, cell.checked = osh.COMMA_DECIMAL, False
        self._restyle(item, cell)
        self._refresh()

    @staticmethod
    def _comma_decimal(pic: osh.Picture, col: int, cell: osh.Cell) -> bool:
        """A number cell written with a comma for its decimals: it can't be marked as checked, only typed again."""
        kind = next((k for k, i in pic.columns.items() if i == col), "")
        return kind in osh.NUMBERS and osh.comma_decimal(cell.text)

    def mark_checked(self):
        """The selected cells, or (when none of them has a mark) the cell shown in the strip below the table: a click
        on the table's empty part clears the selection but leaves that cell shown. Then on to the next marked cell."""
        pic = self._current()
        if pic is None:
            return
        cell_of = lambda item: pic.rows[item.row()][item.data(Qt.UserRole)]
        items = self.table.selectedItems()
        if not any(cell_of(item).open_doubt for item in items):
            current = self.table.currentItem()
            items = [current] if current is not None else []
        for item in items:
            cell = cell_of(item)
            if self._comma_decimal(pic, item.data(Qt.UserRole), cell):
                continue   # 29.875,25 would be read as another number: its mark says to type it with a full stop
            cell.checked = True
            self._restyle(item, cell)
        self._refresh()
        if items:
            self._go_to_next_mark(items[-1].row(), items[-1].column())

    def _go_to_next_mark(self, row: int, col: int):
        """Select the next cell still marked (left to right, top to bottom, round to the start), so checking goes
        compare, press, compare, press."""
        pic = self._current()
        cells = [(r, j) for r in range(self.table.rowCount()) for j in range(self.table.columnCount())]
        after = [rc for rc in cells if rc > (row, col)] + [rc for rc in cells if rc <= (row, col)]
        for r, j in after:
            item = self.table.item(r, j)
            if item is not None and pic.rows[r][item.data(Qt.UserRole)].open_doubt:
                self.table.setCurrentCell(r, j)
                return

    def _restyle(self, item: QTableWidgetItem, cell: osh.Cell):
        self._filling = True
        fresh = self._item(cell, item.data(Qt.UserRole))
        item.setBackground(fresh.background())
        item.setForeground(fresh.foreground())
        item.setToolTip(fresh.toolTip())
        self._filling = False

    # ---- the whole --------------------------------------------------------------------------------------------
    def _refresh(self):
        for i, pic in enumerate(self.pictures):
            if pic.error:
                said = f"{pic.label}\nnot read"
            else:
                doubts = pic.doubts()
                said = (f"{pic.label}\n{pic.what()} · {len(pic.rows)} row{'s' * (len(pic.rows) != 1)}"
                        + (f" · {doubts} to check" if doubts else ""))
            self.list.item(i).setText(said)
        usable = [p for p in self.pictures if not p.error and not p.activity and not self._picture_problem(p)]
        doubts = sum(p.doubts() for p in self.pictures if not p.error)
        unfilled = (self.allow_unfilled and not usable and osh.unfilled_plan(self.pictures) is not None
                    and all(osh.never_filled(p) for p in self.pictures if not p.error and not p.activity))
        self.go.setText("Fill in the trade" if unfilled else "Continue to review")
        self.go.setEnabled(bool(usable) or unfilled)
        why = next((self._picture_problem(p) for p in self.pictures if not p.activity and self._picture_problem(p)), "")
        self.go.setToolTip("Puts what the orders asked for into the trade; its notes say the order never filled"
                           if unfilled else "" if usable else WHY_NOT.format(why=why[:1].lower() + why[1:]) if why
                           else "Add a picture of TradingView’s Orders first")
        self.remove_btn.setEnabled(bool(self.pictures))
        self.checked_btn.setEnabled(doubts > 0)
        notes = []
        if doubts:
            notes.append(f"{doubts} reading{'s' * (doubts != 1)} marked to check. Compare each with the picture below "
                         "the table: type the right value, or select it and press Mark selected as checked. A row with "
                         "a mark left on it isn’t used to create a new trade.")
        self.note.setText("\n".join(notes))
        self.note.setVisible(bool(notes))
        orders = sum(len(p.rows) for p in self.pictures if not p.error and not p.activity)
        self.summary.setText(f"{len(self.pictures)} picture{'s' * (len(self.pictures) != 1)} · "
                             f"{orders} order row{'s' * (orders != 1)} read" if self.pictures else "")

    def _continue(self):
        self.payload = osh.payload(self.pictures, self.zone.currentData())
        if self.allow_unfilled and not self.payload["fills"]:
            self.payload["unfilled"] = osh.unfilled_plan(self.pictures)
        self.accept()
