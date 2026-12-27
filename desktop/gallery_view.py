"""Review tab: a gallery of screenshots with their notes underneath."""
from __future__ import annotations

import threading

from PySide6.QtCore import QDate, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget,
)

import chart_link
import contracts
from config import OTHER_STRATEGY, SHOTS_DIR, is_mistake, money, quality_label
from db import Database, Trade
from questions import Question, asked
from style import (
    ACCENT, ACCENT_HOVER, ACCENT_TINT, BORDER_STRONG, L, M, MUTED, PHONE, RADIUS_CARD, RADIUS_CONTROL, S, SURFACE,
    SURFACE_2, XL, XS, asset, caps,
)
from widgets import (
    Card, FlowLayout, ImageBox, ImageTabs, ImageViewer, TitleAndCaption, as_written, chip, clear_layout, image_label,
    load_image, short_symbol, stars_text, toggle_pill,
)

CARD_MIN_WIDTH = 380
THUMB_WIDTH = 640   # enough for a card; every picture in the gallery stays in memory


class _Heading(QWidget):
    """The "Gallery" heading with the Isolate button beside it. It asks for exactly the room the heading alone did,
    so the button can never make the toolbar (or the window) wider or taller: it sits in space that was empty."""

    def __init__(self, title: QLabel, button: QPushButton, parent=None):
        super().__init__(parent)
        self._title = title
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(M)
        lay.addWidget(title)
        lay.addWidget(button)
        lay.addStretch()

    def minimumSizeHint(self) -> QSize:
        return self._title.minimumSizeHint()

    def sizeHint(self) -> QSize:
        return QSize(super().sizeHint().width(), self._title.sizeHint().height())


class _PickOverlay(QWidget):
    """Lies over a gallery card while you pick trades to isolate. A click anywhere on the card picks or unpicks it
    (the picture, links and buttons underneath don't react meanwhile), and the tick box and outline that show it is
    picked are painted here. Every colour is the look's own (style.py): the same ones as the app's tick boxes."""

    clicked = Signal()
    BOX = 22  # the tick box in the card's top right corner

    def __init__(self, card: Card):
        super().__init__(card)
        self.picked = False
        self._armed = False
        self.setAttribute(Qt.WA_Hover)  # repaint on enter / leave: the empty box brightens under the mouse
        self.setCursor(Qt.PointingHandCursor)
        self.setGeometry(card.rect())

    def set_picked(self, on: bool):
        self.picked = on
        self.update()

    def mousePressEvent(self, e):
        self._armed = e.button() == Qt.LeftButton
        e.accept()

    def mouseReleaseEvent(self, e):
        if self._armed and e.button() == Qt.LeftButton and self.rect().contains(e.position().toPoint()):
            self.clicked.emit()
        self._armed = False
        e.accept()

    def paintEvent(self, _e):
        l, t, r, b = Card.SHADOW
        vis = QRectF(self.rect()).adjusted(l, t, -r, -b)  # the card as you see it, without its shadow margin
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        if self.picked:
            p.setPen(QPen(QColor(ACCENT), 2))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(vis.adjusted(1, 1, -1, -1), RADIUS_CARD, RADIUS_CARD)
        box = QRectF(vis.right() - M - self.BOX, vis.top() + M, self.BOX, self.BOX)
        if self.picked:
            p.setPen(QPen(QColor(ACCENT), 1))
            p.setBrush(QColor(ACCENT))
        else:
            p.setPen(QPen(QColor(MUTED if self.underMouse() else BORDER_STRONG), 1))
            p.setBrush(QColor(SURFACE_2))
        p.drawRoundedRect(box.adjusted(0.5, 0.5, -0.5, -0.5), RADIUS_CONTROL, RADIUS_CONTROL)
        if self.picked:
            p.drawPixmap(box.toRect(), QPixmap(asset("check")))  # the look's own tick (as in its tick boxes)
        p.end()


class GalleryCard(Card):
    pickClicked = Signal(int)  # the card was clicked while picking trades to isolate (the trade's id)

    def __init__(self, t: Trade, tags: dict, questions: list[Question], thumb: QPixmap, on_view, on_open, on_reviewed, get_thumb=None,
                 get_contract=None, parent=None):
        super().__init__(padding=M, hoverable=True, parent=parent)
        self.setMinimumWidth(CARD_MIN_WIDTH - 20)
        self.trade_id = t.id
        self._pick: _PickOverlay | None = None  # only there while picking trades to isolate
        lay = QVBoxLayout(self)
        lay.setSpacing(S)
        self._shown = 0  # which of the trade's screenshots is showing

        img = ImageBox("No screenshot", height=230, object_name="thumb")
        img.set_pixmap(thumb)
        if t.screenshot:
            img.setCursor(Qt.PointingHandCursor)
            img.setToolTip("Click to view full size")
            img.clicked.connect(lambda: on_view(t, self._shown))
        # several screenshots: a labelled tab for each (e.g. 4H · 15m · 1m); pick one to show it
        if len(t.images) > 1 or any(im.timeframe for im in t.images):
            tabs = ImageTabs(thumbnails=False, parent=self)  # parented now, so showing it can't pop up a window
            tabs.set_items([(image_label(im.timeframe, i), None) for i, im in enumerate(t.images)])

            def show(i, img=img):
                self._shown = i
                img.set_pixmap(get_thumb(t.images[i].filename) if get_thumb else None)
            tabs.selected.connect(show)
            lay.addWidget(tabs)
        lay.addWidget(img)
        lay.addSpacing(XS)

        head = QHBoxLayout()
        head.setSpacing(S)
        d = QDate.fromString(t.trade_date, "yyyy-MM-dd").toString("ddd d MMM yyyy")
        # when the card is narrow the symbol falls back to its ticker, then the date ends in "…" (full text on hover);
        # the result on the right always shows in full
        head.addWidget(TitleAndCaption(f"{t.symbol or 'Trade'}", f"{d}  ·  {t.times_label}" if t.times_label else d,
                                       compact=short_symbol(t.symbol) or None), 1)
        if t.is_breakeven:
            head.addWidget(QLabel(caps("Breakeven"), objectName="chip"))
            head.addWidget(QLabel(money(0), objectName="muted"))
        else:
            head.addWidget(QLabel("WIN" if t.is_win else "LOSS", objectName="pillWin" if t.is_win else "pillLoss"))
            pnl = QLabel(money(t.pnl) + (" ✎" if t.pnl_typed else ""),
                         objectName="pnlPos" if t.is_win else "pnlNeg")
            if t.pnl_typed:
                pnl.setToolTip("P/L typed by hand (overridden)")
            head.addWidget(pnl)
        lay.addLayout(head)

        stars = QHBoxLayout()
        stars.setSpacing(S)
        if t.quality:
            stars.addWidget(QLabel(stars_text(t.quality), objectName="stars"))
            stars.addWidget(QLabel(quality_label(t.quality), objectName="caption"))
        stars.addStretch()
        extra = [t.account_name, f"{t.r_multiple:+.2f}R" if t.r_multiple is not None else "",
                 f"{t.rr:.2f}R planned" if t.rr is not None else "", " / ".join(t.sessions), t.duration_label]
        stars.addWidget(QLabel("  ·  ".join(e for e in extra if e), objectName="caption",
                               textFormat=Qt.PlainText))   # (the account's name: shown as written, never HTML)
        lay.addLayout(stars)

        trade_tags = [tag for tid, tag in tags.items() if tid in t.tag_ids]
        if trade_tags or t.other_reason or t.strategy or t.needs_review:
            holder = QWidget()
            flow = FlowLayout(holder, 6, 6)
            if t.needs_review:
                flow.addWidget(chip("⚑  Needs review", review=True))
            if t.strategy:
                flow.addWidget(chip(t.strategy_label, strategy=True))
            for tag in trade_tags:
                flow.addWidget(chip(tag.name, mistake=is_mistake(tag)))
            if t.other_reason:
                flow.addWidget(chip(f"Other: {t.other_reason}", other=True))
            lay.addWidget(holder)

        # your answers for this trade, once any question has one: the questions left blank show a dash
        if any(q.key in t.checklist for q in questions):
            lay.addWidget(QLabel(caps("Your answers"), objectName="section"))
            answers = QLabel("\n".join(f"{q.text}  {q.answer_text(t.checklist[q.key]) if q.key in t.checklist else '—'}"
                                       for q in questions), objectName="caption", textFormat=Qt.PlainText)
            answers.setWordWrap(True)
            lay.addWidget(answers)

        notes = QLabel(t.notes or "No review notes yet.", objectName="notes" if t.notes else "muted",
                       textFormat=Qt.PlainText)
        notes.setWordWrap(True)
        notes.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lay.addWidget(notes)
        lay.addStretch()

        footer = QHBoxLayout()
        open_btn = QPushButton("Open entry  →", objectName="link")
        open_btn.clicked.connect(lambda: on_open(t.id))
        footer.addWidget(open_btn)
        # open this trade on TradingView; greyed out until it has a symbol
        problem = chart_link.chart_problem(t.symbol)
        # the exact futures contract, else the continuous chart (a trade without a saved contract, e.g. one typed
        # in by hand, has it worked out from its date here and saved by get_contract when the button is pressed)
        contract = t.contract or contracts.resolve(t.symbol, t.trade_date, t.trade_time)[0]
        tv, note = contracts.chart_symbol(t.symbol, contract)
        timeframes = [im.timeframe for im in t.images]
        chart_url = chart_link.chart_url(t.symbol, timeframes, tv_override=tv)
        label = f"View on chart · {problem}" if problem else (
            f"View on chart · {note}  ↗" if note else "View on chart  ↗")
        chart_btn = QPushButton(label, objectName="link")
        chart_btn.setEnabled(chart_url is not None)
        chart_btn.setToolTip(as_written(f"Opens {tv} on TradingView.") if chart_url else "The chart link needs a symbol.")

        def open_on_chart(_=False):
            exact = contracts.chart_symbol(t.symbol, get_contract(t))[0] if get_contract else tv
            chart_link.open_chart(chart_link.chart_url(t.symbol, timeframes, tv_override=exact))

        if chart_url:
            chart_btn.clicked.connect(open_on_chart)
        footer.addSpacing(M)
        footer.addWidget(chart_btn)
        footer.addStretch()
        if t.needs_review:
            done_btn = QPushButton("Mark as reviewed  ✓", objectName="link")
            done_btn.setToolTip("Clear the review flag")
            done_btn.clicked.connect(lambda: on_reviewed(t.id))
            footer.addWidget(done_btn)
        lay.addLayout(footer)

    def set_picking(self, on: bool, picked: bool = False):
        """Picking trades to isolate: the whole card becomes one click-to-pick target (on), or goes back to normal."""
        if on and self._pick is None:
            self._pick = _PickOverlay(self)
            self._pick.clicked.connect(lambda: self.pickClicked.emit(self.trade_id))
            self._pick.show()
            self._pick.raise_()
        elif not on and self._pick is not None:
            self._pick.hide()
            self._pick.deleteLater()
            self._pick = None
        self.set_picked(on and picked)

    def set_picked(self, on: bool):
        """The picked look: the look's "chosen" tint and edge on the card, plus the tick box and outline on top."""
        if self._pick is not None:
            self._pick.set_picked(on)
        if on:  # (the new look's own "chosen" grey is the same as its strategy chip, so the quiet surface is used)
            self.set_colors(SURFACE if PHONE else ACCENT_TINT, ACCENT, ACCENT_HOVER)
        else:
            self.set_colors()  # the look's plain card again

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._pick is not None:
            self._pick.setGeometry(self.rect())


class GalleryView(QWidget):
    openTrade = Signal(int)
    reviewChanged = Signal(int)
    _preloadDone = Signal()  # the background thumbnail thread finished

    def __init__(self, db: Database, top_margin: int = L + XS, parent=None):
        super().__init__(parent)
        self.db = db
        self.account_id: int | None = None  # set by the Review tab's account filter (None = all)
        self._thumbs: dict[str, QPixmap] = {}
        self._preloaded: dict[str, QImage] = {}  # thumbnails shrunk in the background, not yet turned into pixmaps
        self._built_for = None  # change stamp the cards were built for (see refresh)
        self._preloadDone.connect(self.refresh)  # build the cards once the thumbnails are ready
        self._cards: list[GalleryCard] = []
        self._cols = 0
        # Isolate: pick some trades ("picking"), then show only those ("isolated"). View only: nothing is saved.
        self._picking = False
        self._isolated = False
        self._picked: set[int] = set()  # ids of the picked trades; kept while you change filters
        self._scroll_before = 0  # how far down the full gallery was when Go was pressed
        self._scroll_back: int | None = None  # that position, while it is being put back after Exit
        # The full gallery's own cards, set aside (hidden) while trades are isolated, so Exit can put the very same
        # cards back at once instead of building them all again: (what they were built for, cards, count line).
        self._stash: tuple | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(XL, top_margin, XL, 0)
        root.setSpacing(L + XS)

        bar = QHBoxLayout()
        bar.setSpacing(S)
        title = QVBoxLayout()
        title.setSpacing(2)
        self.isolate_btn = toggle_pill("Isolate")  # beside the heading, where it takes no room from the filters
        self.isolate_btn.setToolTip("Pick some trades and show only those")
        self.isolate_btn.clicked.connect(self._isolate_clicked)
        title.addWidget(_Heading(QLabel("Gallery", objectName="h1"), self.isolate_btn))
        self.count_label = QLabel(objectName="muted")
        title.addWidget(self.count_label)
        bar.addLayout(title)
        bar.addStretch()
        self.outcome = QComboBox()
        self.outcome.addItem("Wins & losses", None)
        self.outcome.addItem("Wins only", "win")
        self.outcome.addItem("Losses only", "loss")
        self.outcome.addItem("Breakeven only", "breakeven")
        self.outcome.setFixedWidth(150)   # the filters keep their width, whatever the names in them
        self.strategy = QComboBox()
        self.strategy.setFixedWidth(150)
        self.symbol = QComboBox()
        self.symbol.setFixedWidth(150)
        self.tag = QComboBox()
        self.tag.setFixedWidth(170)
        self.year = QComboBox()
        self.year.setFixedWidth(120)
        self.with_shots = QCheckBox("Only with screenshots")
        self.with_shots.setChecked(True)
        self.review_only = QCheckBox("Needs review only")
        self.review_only.setToolTip("Show only trades flagged “Needs review — come back later”")
        self.review_only.toggled.connect(lambda on: self.with_shots.setEnabled(not on))
        self.review_only.toggled.connect(self._populate)
        checks = QVBoxLayout()
        checks.setSpacing(XS)
        checks.addWidget(self.review_only)
        checks.addWidget(self.with_shots)
        bar.addLayout(checks)
        bar.addSpacing(M)
        combos = (self.outcome, self.strategy, self.symbol, self.tag, self.year)
        filters = QWidget()   # on a small screen they wrap onto a second line, so the window still fits on it
        flow = FlowLayout(filters, S, S)
        for combo in combos:
            flow.addWidget(combo)
            combo.currentIndexChanged.connect(self._populate)
        bar.addWidget(filters, 0, Qt.AlignVCenter)
        self.with_shots.toggled.connect(self._populate)
        root.addLayout(bar)
        self._filters = (self.review_only, self.with_shots, *combos)  # paused while trades are isolated

        # Only there while you pick trades ("2 selected · Go · Cancel") or look at the isolated ones
        # ("Isolated (2) · Exit"). Hidden otherwise, when it takes no room at all.
        self.isolate_bar = Card(padding=M)
        self.isolate_bar.hide()
        root.addWidget(self.isolate_bar)
        strip = QHBoxLayout(self.isolate_bar)
        inset = strip.contentsMargins()  # keep the sideways inset the cards below have; drop the extra height
        strip.setContentsMargins(inset.left(), 0, inset.right(), 0)
        strip.setSpacing(S)
        self.isolate_title = QLabel(objectName="h2")
        self.isolate_hint = QLabel(objectName="muted")
        self.go_btn = QPushButton("Go", objectName="primary")
        self.go_btn.setMinimumWidth(72)
        self.go_btn.setToolTip("Show only the selected trades")
        self.go_btn.clicked.connect(self._go)
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.setToolTip("Stop selecting and forget the selection")
        self.cancel_btn.clicked.connect(self._cancel_picking)
        self.exit_btn = QPushButton("Exit")
        self.exit_btn.setMinimumWidth(72)
        self.exit_btn.setToolTip("Back to the full gallery, where you were")
        self.exit_btn.clicked.connect(self._exit_isolated)
        strip.addWidget(self.isolate_title)
        strip.addSpacing(S)
        strip.addWidget(self.isolate_hint, 1)
        for b in (self.go_btn, self.cancel_btn, self.exit_btn):
            strip.addWidget(b)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        body = QWidget(objectName="page")
        self.grid = QGridLayout(body)
        self.grid.setContentsMargins(0, 0, M, XL - 6)
        self.grid.setHorizontalSpacing(Card.GRID_HGAP)
        self.grid.setVerticalSpacing(Card.STACK_GAP)
        self.scroll.setWidget(body)
        root.addWidget(self.scroll, 1)
        vbar = self.scroll.verticalScrollBar()
        vbar.rangeChanged.connect(self._keep_scroll_back)
        vbar.actionTriggered.connect(self._stop_scroll_back)  # you scrolled yourself: leave it where you put it
        self._scroll_settle = QTimer(self, singleShot=True, interval=1000)
        self._scroll_settle.timeout.connect(self._stop_scroll_back)

    def refresh(self):
        """Reload filter choices and cards from the database — skipped when nothing has changed since the cards
        were last built (no trade, tag or screenshot saved, same account), so opening the Review tab is instant."""
        if self._built_for == self._stamp():
            return
        combos = (self.strategy, self.tag, self.year, self.symbol)
        chosen = [combo.currentData() for combo in combos]
        for combo in combos:
            combo.blockSignals(True)
            combo.clear()
        self.strategy.addItem("All strategies", None)
        for s in [*(s.name for s in self.db.strategies(active_only=False)), OTHER_STRATEGY]:
            self.strategy.addItem(s, s)
        self.symbol.addItem("All symbols", None)
        for s in self.db.traded_symbols():
            self.symbol.addItem(s, s)
        self.tag.addItem("Any tag", None)
        for category, tags in self.db.categories().items():
            for tag in tags:
                self.tag.addItem(f"{category} · {tag.name}", tag.id)
        self.year.addItem("All years", None)
        for y in sorted(self.db.years(), reverse=True):
            self.year.addItem(str(y), y)
        for combo, sel in zip(combos, chosen):
            i = combo.findData(sel)
            combo.setCurrentIndex(max(i, 0))
            combo.blockSignals(False)
        self._populate()

    def _thumb(self, t: Trade) -> QPixmap:
        return self._thumb_file(t.screenshot) if t.screenshot else QPixmap()

    def _thumb_file(self, filename: str) -> QPixmap:
        if filename not in self._thumbs:
            img = self._preloaded.pop(filename, None)  # already shrunk in the background (preload)
            if img is None:
                img = load_image(str(SHOTS_DIR / filename), THUMB_WIDTH)
            self._thumbs[filename] = QPixmap.fromImage(img) if not img.isNull() else QPixmap()
            # The background thread may have finished this same picture while it was loaded here: drop its copy.
            # (Between this and its own check in preload, no copy is left over whichever finishes first.)
            self._preloaded.pop(filename, None)
        return self._thumbs[filename]

    def _stamp(self):
        return self.db.change_stamp(), self.account_id

    def preload(self):
        """Shrinks every screenshot to its thumbnail on a background thread (the slow part of the first opening of
        the Review tab), then builds the cards so the tab is ready before you click it."""
        # Only the picture each card shows first; a trade's other screenshots load when you pick their tab, as before.
        names = list(dict.fromkeys(t.screenshot for t in self.db.trades() if t.screenshot and t.screenshot not in self._thumbs))

        def work():
            for name in names:
                if name not in self._thumbs and name not in self._preloaded:
                    self._preloaded[name] = load_image(str(SHOTS_DIR / name), THUMB_WIDTH)
                    if name in self._thumbs:  # the cards were built meanwhile and loaded it themselves
                        self._preloaded.pop(name, None)
            try:
                self._preloadDone.emit()  # back on the main thread (queued)
            except RuntimeError:  # the window was closed meanwhile
                pass

        threading.Thread(target=work, name="gallery-thumbnails", daemon=True).start()

    def _populate(self, *_):
        trades = self.db.trades()
        in_use = {im.filename for t in trades for im in t.images}   # a picture replaced or deleted isn't kept in memory
        self._thumbs = {name: pix for name, pix in self._thumbs.items() if name in in_use}
        trades = [t for t in trades if self.account_id is None or t.account_id == self.account_id]
        total = len(trades)
        outcome, tag_id, year = self.outcome.currentData(), self.tag.currentData(), self.year.currentData()
        strategy, symbol = self.strategy.currentData(), self.symbol.currentData()
        review_only = self.review_only.isChecked()
        trades = [
            t for t in trades
            # flagged trades always show in "Needs review only", screenshot or not
            if (t.needs_review if review_only else (not self.with_shots.isChecked() or t.screenshot))
            and (outcome is None or t.outcome == outcome)
            and (strategy is None or t.strategy == strategy)
            and (symbol is None or t.symbol == symbol)
            and (tag_id is None or tag_id in t.tag_ids)
            and (year is None or t.year == year)
        ]
        gone_back = False
        if self._picking or self._isolated:
            everything = self.db.trades()
            self._picked &= {t.id for t in everything}  # a picked trade that was deleted meanwhile is forgotten
            if self._isolated and not self._picked:  # none of them is left: back to the full gallery
                self._isolated, gone_back = False, True
                self._set_filters_enabled(True)
            if self._stash and (gone_back or self._stash[0] != self._stamp()):
                self._drop_stash()  # something changed meanwhile: the cards set aside are out of date
            if self._isolated:
                # Only the picked trades, in the gallery's usual order. No filter (or account) hides one of them.
                outside = [t for t in everything if t.id in self._picked
                           and not (self.account_id is None or t.account_id == self.account_id)]
                trades = [t for t in everything if t.id in self._picked]
                total += len(outside)
        tags, questions = self.db.tags_by_id(), self.db.questions()
        strategy_ids = {s.name: s.id for s in self.db.strategies(active_only=False)}

        clear_layout(self.grid)
        self._cards = [GalleryCard(t, tags, asked(questions, strategy_ids.get(t.strategy), t.checklist), self._thumb(t),
                                   self._view, self.openTrade.emit, self._mark_reviewed, self._thumb_file,
                                   self.db.ensure_contract)
                       for t in trades]
        for card in self._cards:
            card.pickClicked.connect(self._toggle_pick)
            if self._picking:
                card.set_picking(True, card.trade_id in self._picked)
        self._cols = 0
        self._relayout()
        if self._picking or self._isolated or gone_back:
            self._sync_isolate_bar()
        if gone_back:
            self._put_scroll_back(self._scroll_before)

        if not self._cards:
            if not total:
                msg = "No trades logged yet — add one on the Journal tab."
            elif review_only:
                msg = "Nothing flagged for review — you're all caught up."
            else:
                msg = "No trades match these filters."
            self.grid.addWidget(QLabel(msg, objectName="empty", alignment=Qt.AlignCenter), 0, 0)
        wins = sum(t.is_win for t in trades)
        losses = sum(t.is_loss for t in trades)
        be = len(trades) - wins - losses
        flagged = sum(t.needs_review for t in self.db.trades()
                      if self.account_id is None or t.account_id == self.account_id)
        self.count_label.setText(
            f"{len(trades)} of {total} trades  ·  {wins} wins  ·  {losses} losses  ·  "
            + (f"{be} breakeven  ·  " if be else "") +
            f"{money(sum(t.pnl for t in trades))}" + (f"  ·  ⚑ {flagged} need review" if flagged else "")
        )
        self._built_for = self._stamp()  # what these cards show; refresh() skips rebuilding until it changes

    def _mark_reviewed(self, trade_id: int):
        self.db.set_needs_review(trade_id, False)
        self.reviewChanged.emit(trade_id)
        self._populate()

    # ---- Isolate: pick some trades, then look at only those (view only: nothing is saved or changed) ----------

    def _isolate_clicked(self, on: bool):
        """The Isolate button: on starts picking; off leaves whichever stage you are in."""
        if on:
            self._picking = True
            for card in self._cards:
                card.set_picking(True)
            self._sync_isolate_bar()
        elif self._isolated:
            self._exit_isolated()
        else:
            self._cancel_picking()

    def _toggle_pick(self, trade_id: int):
        if not self._picking:
            return
        self._picked.symmetric_difference_update({trade_id})
        for card in self._cards:
            if card.trade_id == trade_id:
                card.set_picked(trade_id in self._picked)
        self._sync_isolate_bar()

    def _cancel_picking(self):
        self._picking = False
        self._picked.clear()
        for card in self._cards:
            card.set_picking(False)
        self._sync_isolate_bar()

    def _go(self):
        """Show only the picked trades. Where the full gallery was scrolled to is remembered for Exit."""
        if not self._picking or not self._picked:
            return
        self._stop_scroll_back()
        self._scroll_before = self.scroll.verticalScrollBar().value()
        if self._cards:  # set the gallery's cards aside, as they are, for Exit
            for card in self._cards:
                card.set_picking(False)
                self.grid.removeWidget(card)
                card.hide()
            self._stash = (self._built_for, self._cards, self.count_label.text())
            self._cards = []
        self._picking, self._isolated = False, True
        self._set_filters_enabled(False)
        self._populate()
        self.scroll.verticalScrollBar().setValue(0)

    def _exit_isolated(self):
        """Back to the full gallery: same filters and order, scrolled to where it was, nothing picked any more."""
        if not self._isolated:
            return
        self._isolated = False
        self._picked.clear()
        self._set_filters_enabled(True)
        stash, self._stash = self._stash, None
        if stash and stash[0] == self._stamp():  # nothing was saved meanwhile: the same cards go straight back
            clear_layout(self.grid)  # (the isolated copies)
            _, self._cards, count = stash
            for card in self._cards:
                card.show()
            self._cols = 0
            self._relayout()
            self.count_label.setText(count)
        else:
            self._stash = stash
            self._drop_stash()
            self._populate()
        self._sync_isolate_bar()
        self._put_scroll_back(self._scroll_before)

    def _drop_stash(self):
        if self._stash:
            for card in self._stash[1]:
                card.deleteLater()
        self._stash = None

    def _set_filters_enabled(self, on: bool):
        """The filters are paused while trades are isolated, so they are exactly as you left them on Exit."""
        for w in self._filters:
            w.setEnabled(on)
        if on:  # as always: "Needs review only" greys out "Only with screenshots"
            self.with_shots.setEnabled(not self.review_only.isChecked())

    def _sync_isolate_bar(self):
        n = len(self._picked)
        active = self._picking or self._isolated
        self.isolate_btn.setChecked(active)
        self.isolate_btn.setToolTip("Back to the full gallery" if self._isolated else "Stop selecting" if active
                                    else "Pick some trades and show only those")
        if self._isolated:
            self.isolate_title.setText(f"Isolated ({n})")
            self.isolate_hint.setText("Showing only the trades you picked. The filters are paused until you exit.")
        else:
            hidden = n - sum(card.trade_id in self._picked for card in self._cards)
            self.isolate_title.setText(f"{n} selected")
            self.isolate_hint.setText(
                f"{hidden} of them {'is' if hidden == 1 else 'are'} hidden by the filters and will still be included."
                if hidden else "Click a trade to select it, click again to unselect it. Then press Go.")
        self.go_btn.setVisible(self._picking)
        self.go_btn.setEnabled(n > 0)
        self.cancel_btn.setVisible(self._picking)
        self.exit_btn.setVisible(self._isolated)
        self.isolate_bar.setVisible(active)

    def _put_scroll_back(self, value: int):
        """Scroll the rebuilt gallery to where it was. Its cards were only just made, so how far it can scroll isn't
        known yet: the position is set again whenever that changes, for the moment it takes to settle."""
        self._scroll_back = value
        self.scroll.verticalScrollBar().setValue(value)
        self._scroll_settle.start()

    def _keep_scroll_back(self, *_):
        if self._scroll_back is not None:
            self.scroll.verticalScrollBar().setValue(self._scroll_back)

    def _stop_scroll_back(self, *_):
        self._scroll_back = None
        self._scroll_settle.stop()

    def _relayout(self):
        cols = max(1, self.scroll.viewport().width() // CARD_MIN_WIDTH)
        if cols == self._cols or not self._cards:
            return
        self._cols = cols
        for card in self._cards:
            self.grid.removeWidget(card)
        for c in range(self.grid.columnCount()):
            self.grid.setColumnStretch(c, 0)
        for r in range(self.grid.rowCount()):
            self.grid.setRowStretch(r, 0)
        for i, card in enumerate(self._cards):
            self.grid.addWidget(card, i // cols, i % cols, Qt.AlignTop)
        for c in range(cols):
            self.grid.setColumnStretch(c, 1)
        self.grid.setRowStretch((len(self._cards) - 1) // cols + 1, 1)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._relayout()

    def showEvent(self, event):
        super().showEvent(event)
        self._relayout()

    def _view(self, t: Trade, index: int = 0):
        """Enlarge the screenshot showing on the card (the first one by default)."""
        im = t.images[index] if index < len(t.images) else None
        path = str(SHOTS_DIR / im.filename) if im else t.screenshot_path
        pix = QPixmap(path)
        if not pix.isNull():
            label = f"  ·  {image_label(im.timeframe, index)}" if im and (im.timeframe or len(t.images) > 1) else ""
            ImageViewer(pix, f"{t.symbol or 'Trade'} · {t.trade_date}{label}", path, self).exec()
