"""Review › Missed Reads: setups you read but didn't take.

Stored in their own tables (missed_reads / missed_read_images), so they never touch real
trades or any trade stat. The tab has its own hypothetical numbers: count, win rate, average R.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

from PySide6.QtCore import QDate, Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QApplication, QDateEdit, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QMessageBox, QPlainTextEdit, QPushButton, QSplitter, QVBoxLayout,
    QWidget,
)

import home_zone
import price_reader
from config import (
    DEFAULT_PARTIAL_PCT, MISSED_OUTCOMES, MISSED_PARTIAL_OUTCOMES, SHOTS_DIR, direction, fmt_num, fmt_time,
    parse_number, parse_time, risk_reward,
)
from db import Database, MissedRead
from stats import missed_outcome_breakdown, missed_summary
from style import L, M, S, XL, XS, caps
from strategies_view import StrategyRow
from widgets import (
    IMAGE_EXTS, IMAGE_FILTER, Card, ChoiceRow, DropImageBox, ElidedLabel, FormScroll, ImagePasteFilter, ImageTabs, ImageViewer,
    NumberValidator, card, clear_layout, field_box, repolish, select_by_id, short_symbol,
)

DIRECTIONS = {"long": "Long", "short": "Short"}
SUMMARY_TIP = ("Hypothetical — what these setups would have done. With f = share closed at the partial "
               f"(default {DEFAULT_PARTIAL_PCT}%), Rp = R at the partial TP and Rt = R at the full TP: stopped out = "
               "−1R; full TP, no partial = Rt; partial then full TP = f·Rp + (1−f)·Rt; partial then breakeven = "
               "f·Rp; partial then original stop = f·Rp − (1−f). Win rate = reads above 0R ÷ reads above or below "
               "0R. Missed reads are never included in your real trade stats.")


def _r_text(r: float | None) -> str:
    return "—" if r is None else f"{r:+.2f}R"


class MissedEditor(QWidget):
    saved = Signal(int)
    deleted = Signal(int)
    edited = Signal()  # there are unsaved changes

    def __init__(self, db: Database, parent=None):
        super().__init__(parent)
        self.db = db
        self.read = MissedRead()
        self.dirty = False
        self._loading = False
        self._images: list[dict] = []  # {"name": saved filename or None, "source": new file/image, "pixmap"}
        self._removed: list[str] = []
        self._current = 0
        self._build()
        self.load(MissedRead())

    def _build(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(M)
        header = QHBoxLayout()
        header.setSpacing(S)
        titles = QVBoxLayout()
        titles.setSpacing(2)
        self.title = QLabel(objectName="h1", textFormat=Qt.PlainText)   # the symbol: shown as written, never HTML
        self.subtitle = QLabel(objectName="muted", textFormat=Qt.PlainText)
        titles.addWidget(self.title)
        titles.addWidget(self.subtitle)
        header.addLayout(titles)
        header.addStretch()
        self.delete_btn = QPushButton("Delete", objectName="danger")
        self.delete_btn.clicked.connect(self.delete)
        self.save_btn = QPushButton("Save missed read", objectName="primary")
        self.save_btn.setToolTip("Ctrl+S")
        self.save_btn.clicked.connect(self.save)
        header.addWidget(self.delete_btn)
        header.addWidget(self.save_btn)
        outer.addLayout(header)

        scroll = FormScroll()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        body = QWidget(objectName="page")
        scroll.setWidget(body)
        lay = QVBoxLayout(body)
        lay.setContentsMargins(0, 0, M, L)
        lay.setSpacing(Card.STACK_GAP)
        outer.addWidget(scroll)

        details, dl = card("The read", spacing=L)
        grid = QGridLayout()
        grid.setHorizontalSpacing(L)
        grid.setVerticalSpacing(L + XS)
        self.date = QDateEdit(calendarPopup=True, displayFormat="ddd d MMM yyyy")
        self.time = QLineEdit(placeholderText="9:30 am")
        self.time.editingFinished.connect(
            lambda: self.time.setText(fmt_time(parse_time(self.time.text()))) if parse_time(self.time.text()) else None)
        add_symbol = QPushButton("+")
        add_symbol.setToolTip("Add a symbol to the quick-pick list")
        add_symbol.setFixedWidth(34)
        add_symbol.clicked.connect(self._add_symbol)
        # Only your own symbols and "+": a new journal has none, and you add yours.
        self.symbol = ChoiceRow(None, trailing=add_symbol)
        self.symbol.set_options(self.db.symbols())
        self.direction = ChoiceRow(None)
        self.direction.set_options(list(DIRECTIONS.values()))
        self.setup = StrategyRow(self.db)
        self.entry = QLineEdit(placeholderText="Planned entry")
        self.stop = QLineEdit(placeholderText="Planned stop loss")
        self.target = QLineEdit(placeholderText="Planned take profit")
        v = NumberValidator(0, 1e12, 8, self)
        for box in (self.entry, self.stop, self.target):
            box.setValidator(v)
            box.textChanged.connect(self._refresh_result)
            box.textEdited.connect(lambda _t, b=box: self._clear_autofill(b))
        # optional planned partial take profit and how much it closes (needed for the "Partial hit…" outcomes)
        self.partial_tp = QLineEdit(placeholderText="Optional")
        self.partial_tp.setValidator(v)
        self.partial_tp.setToolTip("Where you'd have taken a partial — between the entry and the full take profit")
        self.partial_tp.textChanged.connect(self._refresh_result)
        self.partial_pct = QLineEdit(placeholderText=f"{DEFAULT_PARTIAL_PCT}")
        self.partial_pct.setValidator(NumberValidator(1, 99, 2, self))
        self.partial_pct.setToolTip(f"Share of the position closed at the partial TP — leave blank for "
                                    f"{DEFAULT_PARTIAL_PCT}%")
        self.partial_pct.textChanged.connect(self._refresh_result)
        self.rr = QLabel("—", objectName="rowTitle")
        grid.addLayout(field_box("Instrument", self.symbol), 0, 0, 1, 4)
        grid.addLayout(field_box("Date", self.date), 1, 0)
        grid.addLayout(field_box("Time", self.time), 1, 1)
        grid.addLayout(field_box("Direction", self.direction), 1, 2, 1, 2)
        grid.addLayout(field_box("Strategy", self.setup), 2, 0, 1, 4)
        grid.addLayout(field_box("Planned entry", self.entry), 3, 0)
        grid.addLayout(field_box("Planned stop loss", self.stop), 3, 1)
        grid.addLayout(field_box("Planned take profit", self.target), 3, 2)
        grid.addLayout(field_box("Planned risk : reward", self.rr), 3, 3)
        grid.addLayout(field_box("Planned partial TP", self.partial_tp), 4, 0)
        grid.addLayout(field_box("Partial size (% closed)", self.partial_pct), 4, 1)
        for c in range(4):
            grid.setColumnStretch(c, 1)
        dl.addLayout(grid)
        lay.addWidget(details)

        shot_card, sl = card("Screenshots — with entry, stop and target marked")
        self.image_tabs = ImageTabs(thumbnails=True)
        self.image_tabs.selected.connect(self._select_image)
        sl.addWidget(self.image_tabs)
        self.shot = DropImageBox("Drop chart screenshots here, click to browse,\nor press Ctrl+V to paste", height=320)
        self.shot.clicked.connect(lambda: self.view_screenshot() if self.shot.has_image() else self.browse())
        self.shot.fileDropped.connect(self._add_file)
        sl.addWidget(self.shot)
        btns = QHBoxLayout()
        btns.setSpacing(S)
        add_btn = QPushButton("Add image…")
        add_btn.clicked.connect(self.browse)
        paste_btn = QPushButton("Paste")
        paste_btn.setToolTip("Ctrl+V")
        paste_btn.clicked.connect(self.paste)
        self.view_btn = QPushButton("View full size")
        self.view_btn.clicked.connect(self.view_screenshot)
        self.remove_btn = QPushButton("Remove this image", objectName="danger")
        self.remove_btn.clicked.connect(self.remove_image)
        for b in (add_btn, paste_btn, self.view_btn):
            btns.addWidget(b)
        btns.addStretch()
        btns.addWidget(self.remove_btn)
        sl.addLayout(btns)
        self.read_info = QLabel(objectName="caption", textFormat=Qt.PlainText)
        self.read_info.setWordWrap(True)
        self.read_info.hide()
        sl.addWidget(self.read_info)
        lay.addWidget(shot_card)

        out_card, ol = card("Outcome — fill in later")
        clear_btn = QPushButton("Clear", objectName="link")
        clear_btn.setToolTip("Not known yet")
        clear_btn.clicked.connect(lambda: (self.outcome.set_value(""), self._refresh_result(), self._mark_dirty()))
        self.outcome = ChoiceRow(None, trailing=clear_btn)
        self.outcome.set_options(list(MISSED_OUTCOMES.values()))
        self.outcome.changed.connect(self._refresh_result)
        ol.addWidget(self.outcome)
        self.result = QLabel(objectName="muted")
        ol.addWidget(self.result)
        lay.addWidget(out_card)

        notes_card, nl = card("Notes")
        self.notes = QPlainTextEdit(placeholderText="Why didn't you take it? What did you see?")
        self.notes.setMinimumHeight(140)
        nl.addWidget(self.notes)
        lay.addWidget(notes_card)
        lay.addStretch()

        for sig in (self.date.dateChanged, self.time.textChanged, self.symbol.changed, self.direction.changed,
                    self.setup.changed, self.entry.textChanged, self.stop.textChanged, self.target.textChanged,
                    self.partial_tp.textChanged, self.partial_pct.textChanged,
                    self.outcome.changed, self.notes.textChanged):
            sig.connect(self._mark_dirty)

    # ---- values ------------------------------------------------------------------------

    def _prices(self):
        return parse_number(self.entry.text()), parse_number(self.stop.text()), parse_number(self.target.text())

    def _outcome_key(self) -> str:
        return next((k for k, v in MISSED_OUTCOMES.items() if v == self.outcome.value()[0]), "")

    def _direction_key(self) -> str:
        return next((k for k, v in DIRECTIONS.items() if v == self.direction.value()[0]), "")

    def reload_strategies(self):
        """The strategies were edited."""
        self.setup.reload()
        if not self.dirty:
            self.read.setup = self.setup.value()[0]
            self._refresh_header()
        self.time.setToolTip(f"When you saw the setup, {home_zone.label()}, e.g. 9:30 am")

    def _refresh_result(self, *_):
        rr, note = risk_reward(*self._prices())
        text = f"{rr:.2f}R  ·  {note}" if rr is not None else (note or "—")
        entry, stop, _target = self._prices()
        partial = parse_number(self.partial_tp.text())
        if partial is not None and entry is not None and stop is not None and entry != stop:
            text += f"  ·  partial at {(partial - entry) / (entry - stop):.2f}R"
        self.rr.setText(text)
        # direction follows the prices if you haven't picked one
        side = direction(self._prices()[0], self._prices()[1])
        if side and not self._direction_key() and not self._loading:
            self.direction.set_value(DIRECTIONS[side])
        key = self._outcome_key()
        r = MissedRead(entry_price=entry, stop_price=stop, target_price=_target, partial_tp=partial,
                       partial_pct=parse_number(self.partial_pct.text()), outcome=key).r
        if not key:
            self.result.setText("Pick the outcome once you know how it played out.")
        elif r is None and key in MISSED_PARTIAL_OUTCOMES:
            self.result.setText("Hypothetical result: — (add entry, stop loss, take profit and a planned partial TP "
                                "between the entry and the take profit)")
        elif r is None:
            self.result.setText("Hypothetical result: — (add entry, stop and take profit on opposite sides)")
        else:
            split = parse_number(self.partial_pct.text()) or DEFAULT_PARTIAL_PCT
            how = f"  ·  {split:g}% closed at the partial" if key in MISSED_PARTIAL_OUTCOMES else ""
            self.result.setText(f"Hypothetical result: {_r_text(r)}{how}")

    def load(self, m: MissedRead):
        self._loading = True
        self.read = m
        self.date.setDate(QDate.fromString(m.read_date, "yyyy-MM-dd"))
        self.time.setText(fmt_time(m.read_time))
        self._set_symbol(m.symbol)
        self.direction.set_value(DIRECTIONS.get(m.direction, ""))
        self.setup.pick(m.setup)
        for box, v in ((self.entry, m.entry_price), (self.stop, m.stop_price), (self.target, m.target_price)):
            box.setText(fmt_num(v) if v is not None else "")
            self._clear_autofill(box)
        self.partial_tp.setText(fmt_num(m.partial_tp) if m.partial_tp is not None else "")
        self.partial_pct.setText(fmt_num(m.partial_pct) if m.partial_pct is not None else "")
        self.outcome.set_value(MISSED_OUTCOMES.get(m.outcome, ""))
        self.notes.setPlainText(m.notes)
        self._images = [{"name": n, "source": None, "pixmap": QPixmap(str(SHOTS_DIR / n))} for n in m.images]
        self._removed = []
        self._current = 0
        self._refresh_images()
        self._show_info("")
        self._refresh_result()
        self._loading = False
        self.dirty = False
        self._refresh_header()

    def collect(self) -> MissedRead:
        e, s, t = self._prices()
        return MissedRead(id=self.read.id, read_date=self.date.date().toString("yyyy-MM-dd"),
                          read_time=parse_time(self.time.text()) or "",
                          symbol=self.symbol.value()[0], direction=self._direction_key(),
                          setup=self.setup.value()[0], entry_price=e, stop_price=s, target_price=t,
                          partial_tp=parse_number(self.partial_tp.text()),
                          partial_pct=parse_number(self.partial_pct.text()),
                          outcome=self._outcome_key(), notes=self.notes.toPlainText().strip(),
                          images=[im["name"] or "" for im in self._images])

    def _set_symbol(self, symbol: str):
        """Picks this read's symbol. One that isn't on your list (archived, or renamed since) gets a button of its own
        while this read is open, so saving keeps it as it is."""
        self.symbol.offer_and_pick(self.db.symbols(), symbol)

    def _add_symbol(self):
        name, ok = QInputDialog.getText(self, "Add symbol", "Symbol name (shown as a quick-pick button):")
        name = name.strip()
        if not ok or not name:
            return
        if name not in self.db.symbols(active_only=False):
            self.db.add_symbol(name)
        else:
            self.db.set_symbol_active(name, True)
        self._set_symbol(name)
        self._mark_dirty()

    def _mark_dirty(self, *_):
        if not self._loading:
            self.dirty = True
            self._refresh_header()
            self.edited.emit()

    def _refresh_header(self):
        m = self.read
        if m.id is None:
            self.title.setText("New missed read")
        else:
            d = QDate.fromString(m.read_date, "yyyy-MM-dd").toString("dddd d MMMM yyyy")
            self.title.setText(f"{m.symbol or 'Missed read'}  ·  {d}")
        if self.dirty:
            self.subtitle.setText("Unsaved changes")
        elif m.id is None:
            self.subtitle.setText("A setup you read but didn't take — never counted in your trade stats")
        else:
            bits = [DIRECTIONS.get(m.direction, ""), m.setup,
                    MISSED_OUTCOMES.get(m.outcome, "Outcome not set yet"),
                    _r_text(m.r) if m.outcome else ""]
            self.subtitle.setText("  ·  ".join(b for b in bits if b))
        self.delete_btn.setEnabled(m.id is not None)

    def _validate(self) -> str | None:
        if not self.symbol.value()[0]:
            return "Pick the symbol, or add yours with +."
        if parse_time(self.time.text()) is None:
            return "Enter the time like 9:30 am — or leave it blank."
        return None

    def save(self) -> bool:
        problem = self._validate()
        if problem:
            QMessageBox.information(self, "Before saving", problem)
            return False
        try:
            for im in self._images:
                if im["name"] is None:
                    kind, data = im["source"]
                    if kind == "file":
                        im["name"] = self.db.import_screenshot(data)
                    else:
                        name = self.db.new_screenshot_name(".png")
                        if not data.save(str(SHOTS_DIR / name), "PNG"):
                            raise OSError("could not write PNG")
                        im["name"] = name
                    im["source"] = None
        except OSError as e:
            QMessageBox.warning(self, "Screenshot", f"Couldn't save a screenshot:\n{e}")
            return False
        m = self.collect()
        m.images = [im["name"] for im in self._images]
        try:
            read_id = self.db.save_missed_read(m)
        except (ValueError, sqlite3.Error) as e:
            QMessageBox.warning(self, "Not saved", f"Couldn’t save: {e}.\n\nWhat you typed is still here.")
            return False
        for name in self._removed:
            if name not in m.images:
                self.db.remove_screenshot(name)
        self.load(self.db.missed_read(read_id))
        self.saved.emit(read_id)
        return True

    def delete(self):
        if self.read.id is None:
            return
        if QMessageBox.question(self, "Delete missed read", "Delete this missed read and its screenshots?") \
                != QMessageBox.Yes:
            return
        rid = self.read.id
        self.db.delete_missed_read(rid)
        self.load(MissedRead())
        self.deleted.emit(rid)

    # ---- screenshots ------------------------------------------------------------------

    def browse(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "Add screenshots", "", IMAGE_FILTER)
        for p in paths:
            self._add_file(p)

    def _add_file(self, path: str):
        pix = QPixmap(path)
        if pix.isNull():
            QMessageBox.warning(self, "Screenshot", "That file couldn't be opened as an image.")
            return
        self._add_image(("file", path), pix)

    def add_pasted_image(self, img):
        self._add_image(("image", img), QPixmap.fromImage(img))

    def paste(self):
        clipboard = QApplication.clipboard()
        mime = clipboard.mimeData()
        if mime.hasImage() and not clipboard.image().isNull():
            self.add_pasted_image(clipboard.image())
            return
        for url in mime.urls():
            if url.isLocalFile() and Path(url.toLocalFile()).suffix.lower() in IMAGE_EXTS:
                self._add_file(url.toLocalFile())
                return
        QMessageBox.information(self, "Paste", "There's no image on the clipboard.\n"
                                "Tip: Win+Shift+S captures part of the screen to the clipboard.")

    def _add_image(self, source, pix: QPixmap):
        self._images.append({"name": None, "source": source, "pixmap": pix})
        self._current = len(self._images) - 1
        self._refresh_images()
        self._mark_dirty()
        self._auto_read(pix)

    def _auto_read(self, pix: QPixmap):
        """Fill empty price boxes from the screenshot's red / grey / green labels (same reader as trades)."""
        if not price_reader.find_tesseract():
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            result = price_reader.read_prices(pix.toImage())
        finally:
            QApplication.restoreOverrideCursor()
        if result.error:
            self._show_info(f"Read prices: {result.error}")
            return
        filled, notes = [], []
        for key, box in (("entry", self.entry), ("stop", self.stop), ("target", self.target)):
            name = price_reader.FIELDS[key].lower()
            values, unread = result.values[key], result.unreadable[key]
            if len(values) == 1 and not unread and not box.text().strip():
                box.setText(fmt_num(values[0]))
                box.setProperty("autofilled", True)
                repolish(box)
                filled.append(f"{name} {fmt_num(values[0])}")
            elif len(values) + unread > 1:
                notes.append(f"several labels for {name} — type it in")
            elif unread:
                notes.append(f"couldn't read the {name} label clearly")
        parts = (["Filled " + ", ".join(filled) + " — check the highlighted boxes"] if filled else []) + notes
        self._show_info("  ·  ".join(p[0].upper() + p[1:] for p in parts))

    def _clear_autofill(self, box):
        if box.property("autofilled"):
            box.setProperty("autofilled", False)
            repolish(box)

    def _show_info(self, text: str):
        self.read_info.setText(text)
        self.read_info.setVisible(bool(text))

    def remove_image(self):
        if not self._images:
            return
        im = self._images.pop(self._current)
        if im["name"]:
            self._removed.append(im["name"])
        self._current = max(0, min(self._current, len(self._images) - 1))
        self._refresh_images()
        self._mark_dirty()

    def _select_image(self, i: int):
        self._current = i
        self._refresh_images()

    def _refresh_images(self):
        cur = self._images[self._current] if self._images else None
        self.image_tabs.set_items([(f"Image {i + 1}", im["pixmap"]) for i, im in enumerate(self._images)],
                                  self._current)
        self.shot.set_pixmap(cur["pixmap"] if cur else None)
        self.view_btn.setEnabled(cur is not None and not cur["pixmap"].isNull())
        self.remove_btn.setEnabled(cur is not None)

    def view_screenshot(self):
        if not self._images or self._images[self._current]["pixmap"].isNull():
            return
        im = self._images[self._current]
        path = str(SHOTS_DIR / im["name"]) if im["name"] else ""
        ImageViewer(im["pixmap"], f"{self.title.text()}  ·  Image {self._current + 1}", path, self).exec()


class MissedRow(QWidget):
    def __init__(self, m: MissedRead, parent=None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(M, 10, M, 10)
        lay.setSpacing(M)
        col = QVBoxLayout()
        col.setSpacing(3)
        d = QDate.fromString(m.read_date, "yyyy-MM-dd").toString("ddd d MMM")
        title = ElidedLabel("  ·  ".join(b for b in (d, fmt_time(m.read_time), m.symbol or "—") if b),
                            compact=" · ".join(b for b in (d, fmt_time(m.read_time), short_symbol(m.symbol) or "—") if b),
                            objectName="rowTitle")
        sub = "   ".join(b for b in (m.setup, DIRECTIONS.get(m.direction, ""),
                                     MISSED_OUTCOMES.get(m.outcome, "Outcome not set")) if b)
        caption = ElidedLabel(sub, objectName="caption")
        for lbl in (title, caption):  # long text ends in "…" and gives way, so the R on the right always shows in full
            col.addWidget(lbl)
        lay.addLayout(col, 1)
        r = m.r
        result = QLabel(_r_text(r) if m.outcome else "…",
                        objectName="muted" if r is None or r == 0 else "pnlPos" if r > 0 else "pnlNeg")
        result.setMinimumWidth(result.fontMetrics().horizontalAdvance(result.text()) + XS)  # never squeezed
        lay.addWidget(result)


class MissedView(QWidget):
    """List + editor, with the tab's own hypothetical numbers on top."""

    def __init__(self, db: Database, parent=None):
        super().__init__(parent)
        self.db = db
        root = QVBoxLayout(self)
        root.setContentsMargins(XL, L, XL, XL - 6)
        root.setSpacing(L)

        bar = QHBoxLayout()
        bar.setSpacing(S)
        titles = QVBoxLayout()
        titles.setSpacing(2)
        titles.addWidget(QLabel("Missed reads", objectName="h1"))
        self.summary = QLabel(objectName="muted")
        self.summary.setToolTip(SUMMARY_TIP)
        titles.addWidget(self.summary)
        bar.addLayout(titles, 1)
        new_btn = QPushButton("+  New missed read", objectName="primary")
        new_btn.clicked.connect(self.new_read)
        bar.addWidget(new_btn, 0, Qt.AlignTop)
        root.addLayout(bar)

        tiles = QHBoxLayout()
        tiles.setSpacing(Card.GRID_HGAP)
        # breakdown by outcome (with the total count in its heading)
        outcome_card, ocl = card(None, spacing=XS, padding=L + 2)
        outcome_card.setToolTip(SUMMARY_TIP)
        self.outcome_title = QLabel(objectName="section")
        ocl.addWidget(self.outcome_title)
        self.outcome_grid = QGridLayout()
        self.outcome_grid.setHorizontalSpacing(M)
        self.outcome_grid.setVerticalSpacing(XS)
        ocl.addLayout(self.outcome_grid)
        ocl.addStretch()
        tiles.addWidget(outcome_card, 3)
        self.tiles = {}
        for key, title in (("win_rate", "Hypothetical win rate"), ("avg_r", "Hypothetical average R")):
            tile, tl = card(title, spacing=XS, padding=L + 2)
            value = QLabel(objectName="statValue")
            sub = QLabel(objectName="caption")
            sub.setWordWrap(True)
            tl.addWidget(value)
            tl.addWidget(sub)
            tile.setToolTip(SUMMARY_TIP)
            tiles.addWidget(tile, 1)
            self.tiles[key] = (value, sub)
        root.addLayout(tiles)

        splitter = self.splitter = QSplitter(Qt.Horizontal)
        splitter.setHandleWidth(XL)
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        list_card = Card(padding=6)
        list_lay = QVBoxLayout(list_card)
        self.list = QListWidget()
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.currentItemChanged.connect(self._on_select)
        list_lay.addWidget(self.list)
        self.empty = QLabel("No missed reads yet.\nLog a setup you saw but didn't take.", objectName="listEmpty",
                            alignment=Qt.AlignHCenter | Qt.AlignTop)
        self.empty.setWordWrap(True)
        list_lay.addWidget(self.empty)
        ll.addWidget(list_card, 1)
        left.setMinimumWidth(240)
        splitter.addWidget(left)
        self.editor = MissedEditor(db)
        self.editor.saved.connect(lambda rid: QTimer.singleShot(0, lambda: self.refresh(rid)))
        self.editor.deleted.connect(lambda _rid: QTimer.singleShot(0, self.refresh))
        splitter.addWidget(self.editor)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([340, 1000])
        root.addWidget(splitter, 1)

        for keys, fn in ((QKeySequence.Save, self.editor.save), (QKeySequence.Paste, self.editor.paste),
                         (QKeySequence.New, self.new_read)):
            sc = QShortcut(QKeySequence(keys), self)
            sc.setContext(Qt.WidgetWithChildrenShortcut)
            sc.activated.connect(fn)
        # Ctrl+V with the cursor in Notes or a price box: a screenshot on the clipboard is still added.
        self._image_paste = ImagePasteFilter(self.editor, self.editor.paste)

    def refresh(self, select_id: int | None = None):
        """Reload the list and the numbers (an edit in progress is left alone)."""
        select_id = select_id if select_id is not None else self.editor.read.id
        self.editor.reload_strategies()
        if not self.editor.dirty:   # a symbol may have been renamed, and a new one starts now
            self.editor.load(self.db.missed_read(self.editor.read.id) or MissedRead())
        reads = self.db.missed_reads()
        self.list.blockSignals(True)
        self.list.clear()
        for m in reads:
            item = QListWidgetItem()
            item.setData(Qt.UserRole, m.id)
            row = MissedRow(m)
            item.setSizeHint(row.sizeHint())
            self.list.addItem(item)
            self.list.setItemWidget(item, row)
            if m.id == select_id:
                self.list.setCurrentItem(item)
        self.list.blockSignals(False)
        self.list.setVisible(bool(reads))
        self.empty.setVisible(not reads)

        s = missed_summary(reads)
        self.summary.setText(f"{s['count']} logged  ·  {s['pending']} waiting for an outcome  ·  "
                             "hypothetical only — never part of your trade stats")
        self.outcome_title.setText(caps(f"Missed reads by outcome  ·  {s['count']}"))
        self._fill_grid(self.outcome_grid, missed_outcome_breakdown(reads) if reads else [],
                        "No missed reads yet.")
        value, sub = self.tiles["win_rate"]
        value.setText("—" if s["win_rate"] is None else f"{s['win_rate'] * 100:.1f}%")
        sub.setText(f"Reads above 0R ÷ reads above or below 0R · {s['decided']} counted")
        value, sub = self.tiles["avg_r"]
        value.setText(_r_text(s["avg_r"]))
        sub.setText(f"Over {s['with_r']} read{'s' * (s['with_r'] != 1)} with an outcome")
        for key in ("win_rate", "avg_r"):
            v = s[key]
            value = self.tiles[key][0]
            value.setProperty("tone", "" if v is None else
                              ("pos" if v >= 0.5 else "neg") if key == "win_rate" else ("pos" if v > 0 else "neg" if v < 0 else ""))
            repolish(value)

    @staticmethod
    def _fill_grid(grid: QGridLayout, rows: list[tuple[str, dict]], empty: str):
        """A small table: label · reads · hypothetical win rate · average R."""
        clear_layout(grid)
        if not rows:
            grid.addWidget(QLabel(empty, objectName="caption", textFormat=Qt.PlainText), 0, 0)
            return
        for c, head in enumerate(("", "Reads", "Win rate", "Avg R")):
            grid.addWidget(QLabel(head, objectName="caption"), 0, c, Qt.AlignRight if c else Qt.AlignLeft)
        for r, (label, rs) in enumerate(rows, start=1):
            cells = (label, str(rs["count"]),
                     "—" if rs["win_rate"] is None else f"{rs['win_rate'] * 100:.0f}%",
                     _r_text(rs["avg_r"]) if rs["count"] else "—")
            for c, text in enumerate(cells):
                grid.addWidget(QLabel(text, objectName="rowTitle" if c == 0 else "", textFormat=Qt.PlainText), r, c,
                               Qt.AlignRight if c else Qt.AlignLeft)
        grid.setColumnStretch(0, 1)

    def _on_select(self, current, _previous):
        if current is None:
            return
        rid = current.data(Qt.UserRole)
        if rid == self.editor.read.id:
            return
        previous = self.editor.read.id
        if not self.confirm_leave():
            QTimer.singleShot(0, lambda: select_by_id(self.list, previous))
            return
        m = self.db.missed_read(rid)
        if m:
            self.editor.load(m)

    def new_read(self):
        if not self.confirm_leave():
            return
        self.editor.load(MissedRead())
        self.list.setCurrentItem(None)

    def confirm_leave(self) -> bool:
        if not self.editor.dirty:
            return True
        choice = QMessageBox.question(
            self, "Unsaved changes", "Save changes to the current missed read first?",
            QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel, QMessageBox.Save)
        if choice == QMessageBox.Save:
            return self.editor.save()
        if choice == QMessageBox.Discard:
            self.editor.load(self.db.missed_read(self.editor.read.id) or MissedRead())
            return True
        return False
