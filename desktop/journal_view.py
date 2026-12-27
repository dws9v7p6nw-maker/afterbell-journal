"""Journal tab: year tabs → month tabs → dated entries, plus the trade editor."""
from __future__ import annotations

import sqlite3
from dataclasses import replace
from datetime import date, datetime
from functools import partial
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QDate, QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtGui import QIcon, QImage, QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QCheckBox, QDateEdit, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QInputDialog,
    QLabel,
    QLineEdit, QListWidget, QListWidgetItem, QMenu, QMessageBox, QPlainTextEdit, QPushButton, QSplitter,
    QTabBar, QVBoxLayout, QWidget,
)

from config import (
    CURRENCY, EXIT_OUTCOMES, OTHER_STRATEGY, OTHER_TIMEFRAME, SHOTS_DIR, direction, fmt_num, fmt_time, money,
    outcome_pnl, parse_number, parse_time, risk_reward, session_for, short_money,
)
import chart_link
import closing
import contracts
import fill_review
import home_zone
import positions
import price_reader
import recovery
import time_reader
import tracking
import sources
import trade_exits
import trade_import
from checklist_window import ChecklistWindow, ChoiceButtons, question_buttons
from db import DELETED_MEANWHILE, Account, Database, Trade, TradeImage
from orders_panel import ENTER_IT, OrdersPanel, flag_text, order_rows
from partials import ExitsPanel
from questions import Question, asked
from strategies_view import StrategyRow
from suggestion_box import SuggestionBox
from style import CONTROL_H, L, M, S, XL, XS, caps
import style as _style
from widgets import (
    IMAGE_EXTS, IMAGE_FILTER, Card, ChoiceRow, DropImageBox, ElidedLabel, FormScroll, ImagePasteFilter, ImageTabs,
    ImageViewer, LockedTagButton, NumberValidator, StarRating, TagButton,
    add_tag_groups, as_written, card, clear_layout, field_box, image_label, plain, repolish, select_by_id,
    short_symbol, stars_text,
)

MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
MONTH_NAMES = ["January", "February", "March", "April", "May", "June", "July", "August", "September",
               "October", "November", "December"]


ORDERS_SHOT = "orders-screenshot"   # the Import menu's "Orders screenshot…" (orders_shot_view)

class TradeEditor(QWidget):
    saved = Signal(int)
    deleted = Signal(int)
    edited = Signal()  # there are unsaved changes
    flagChanged = Signal(int)

    def __init__(self, db: Database, parent=None):
        super().__init__(parent)
        self.db = db
        # set by the main window: a picture that shows the Orders table -> True when it made the trade from it
        self.orders_picture: Callable[[QImage], bool] | None = None
        self.trade = Trade()
        self._track: tracking.Track | None = None  # what the fill review or an import kept of its stops, targets and exits
        self._exits_track: tracking.Track | None = None   # see _show_how_it_went
        self._last_seen: datetime | None = None    # see _show_fills
        self._imported = False                     # whether its fills came from a CSV import, not a screenshot
        self._readings: list[recovery.Suggestion] = []   # what was read from its screenshots, answered or not
        self._chosen: dict[str, float] = {}        # the readings you took over since it was loaded: field -> price
        self._risk_worked_out: str | None = None   # the risk put in with one of those; None: the risk is yours
        self._was_picked = False                   # whether the result button being clicked was already picked
        self._before_partials: tuple[str, str] | None = None   # the result and amount they replaced: back when unticked
        self.dirty = False
        self._loading = False
        # screenshots being edited: {"name": saved filename or None, "source": new file/image,
        # "timeframe": label, "pixmap": image}; saved together when you press Save
        self._images: list[dict] = []
        self._removed_images: list[str] = []
        self._current_image = 0
        self._checklist: dict[str, int] = {}  # this trade's answers to your questions: Question.key -> answer
        self._checklist_win: ChecklistWindow | None = None  # the floating checklist window, once opened
        self._editing_saved = False  # True while "Edit answers" has the window open on an already-saved trade
        self._amount_before_be = ""  # the amount to put back if Breakeven is switched off again
        self._tag_buttons: dict[int, TagButton] = {}
        self._source_buttons: dict[int, LockedTagButton] = {}   # Source tags: set by the journal, shown locked
        self._source_box: QWidget | None = None
        self._hidden_tag_ids: set[int] = set()
        self._build()
        self.rebuild_tags()
        self.load(Trade())
        self._clock = QTimer(self, interval=60_000)
        self._clock.timeout.connect(self._keep_time)
        self._clock.start()

    def _keep_time(self):
        """A new trade nobody has started on stays on today's date and the time now, however long the app is open."""
        if self.trade.id is None and not self.dirty:
            self.load(Trade())

    # ---- layout -------------------------------------------------------------

    def _build(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(M)

        self._build_header(outer)

        scroll = FormScroll()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        body = QWidget(objectName="page")
        scroll.setWidget(body)
        lay = QVBoxLayout(body)
        lay.setContentsMargins(0, 0, M, L)
        lay.setSpacing(Card.STACK_GAP)
        outer.addWidget(scroll)

        self._build_trade(lay)
        self._build_orders(lay)
        self._build_partials(lay)
        self._build_screenshots(lay)
        self._build_tags(lay)
        self._build_notes(lay)
        lay.addStretch()

        self._connect_inputs()

    def _build_header(self, outer):
        header = QHBoxLayout()
        header.setSpacing(S)
        titles = QVBoxLayout()
        titles.setSpacing(2)
        # These can be long: they wrap, or the window could get wider than the screen.
        # names (symbol, strategy, account...) can come from a file or a restored backup: shown as written, never HTML
        self.title = QLabel(objectName="h1", wordWrap=True, textFormat=Qt.PlainText)
        self.subtitle = QLabel(objectName="muted", wordWrap=True,
                               textFormat=Qt.RichText if _style.LAB else Qt.PlainText)
        titles.addWidget(self.title)
        titles.addWidget(self.subtitle)
        header.addLayout(titles, 1)
        header.addStretch()
        # opens this trade's chart on TradingView (a plain link, chart_link.py)
        self.chart_btn = QPushButton("View on chart")
        self.chart_btn.clicked.connect(self.view_on_chart)
        header.addWidget(self.chart_btn)
        header.addSpacing(XS)
        self.flag_btn = QPushButton(objectName="flag", checkable=True)
        self.flag_btn.setToolTip("Flag trades you haven't fully analysed yet. Saves straight away — "
                                 "find them with “Needs review only” on the Review tab.")
        self.flag_btn.toggled.connect(self._on_flag)
        header.addWidget(self.flag_btn)
        header.addSpacing(XS)
        self.delete_btn = QPushButton("Delete", objectName="danger")
        self.delete_btn.clicked.connect(self.delete)
        self.save_btn = QPushButton("Save trade", objectName="primary")
        self.save_btn.setToolTip("Ctrl+S")
        self.save_btn.clicked.connect(self.save)
        header.addWidget(self.delete_btn)
        header.addWidget(self.save_btn)
        outer.addLayout(header)

    def _build_trade(self, lay):
        # Trade details
        details, dl = card("Trade", spacing=L)
        grid = QGridLayout()
        grid.setHorizontalSpacing(L)
        grid.setVerticalSpacing(L + XS)

        # Account: pick one. Sticky — new trades start on the last account you chose.
        add_account = QPushButton("+")
        add_account.setToolTip("Create a new account")
        add_account.setFixedWidth(34)
        add_account.clicked.connect(self._add_account)
        self.account = ChoiceRow(None, trailing=add_account)
        self.account.changed.connect(self._on_account_changed)
        self._accounts: dict[str, Account] = {}
        self.reload_accounts()

        # Strategy: pick exactly one; "Other" reveals a name field
        self.strategy = StrategyRow(self.db, OTHER_STRATEGY, "Name this strategy…")
        # The Checklist button (top right of the Trade card) opens the floating checklist for the chosen strategy.
        self.checklist_btn = QPushButton("✓  Open checklist")
        self.checklist_btn.clicked.connect(self.open_checklist)
        self.add_question_btn = QPushButton("+")
        self.add_question_btn.setFixedWidth(34)
        self.add_question_btn.clicked.connect(self.add_question)
        checklist_row = QHBoxLayout()
        checklist_row.setContentsMargins(0, 0, 0, 0)
        checklist_row.setSpacing(S)
        checklist_row.addWidget(self.checklist_btn, 1)
        checklist_row.addWidget(self.add_question_btn)
        self.checklist_note = QLabel(objectName="caption", textFormat=Qt.PlainText)
        self.checklist_note.setWordWrap(True)
        checklist_box = QWidget()
        cb = QVBoxLayout(checklist_box)
        cb.setContentsMargins(0, 0, 0, 0)
        cb.setSpacing(XS)
        cb.addLayout(checklist_row)
        cb.addWidget(self.checklist_note)
        # Once the trade is saved the button is replaced by this block: every answer, in place, nothing to open.
        self.checklist_block = QWidget()
        bl = QVBoxLayout(self.checklist_block)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(S)
        self.checklist_answers = QLabel(objectName="caption", textFormat=Qt.PlainText)
        self.checklist_answers.setWordWrap(True)
        self.checklist_edit = QPushButton("Edit answers", objectName="link")
        self.checklist_edit.setToolTip("Opens the checklist window again to change this trade's answers")
        self.checklist_edit.clicked.connect(self.edit_saved_checklist)
        bl.addWidget(self.checklist_answers)
        bl.addWidget(self.checklist_edit)
        self.checklist_block.hide()
        cb.addWidget(self.checklist_block)
        cb.addStretch()
        add_symbol = QPushButton("+")
        add_symbol.setToolTip("Add a symbol to the quick-pick list")
        add_symbol.setFixedWidth(34)
        add_symbol.clicked.connect(self._add_symbol)
        # Only your own symbols and "+": a new journal has none, and you add yours.
        self.symbol = ChoiceRow(None, trailing=add_symbol)
        self.symbol.set_options(self.db.symbols())

        self.date = QDateEdit(calendarPopup=True, displayFormat="ddd d MMM yyyy")
        # Entry and exit times (HH:MM). Entry decides the session; both give the duration.
        self.time = QLineEdit(placeholderText="9:30 am")
        self.exit_time = QLineEdit()
        self.exit_time.setToolTip("Exit time, e.g. 10:45 am. An exit earlier than the entry counts as the next day.")
        for w in (self.time, self.exit_time):
            w.textChanged.connect(self._refresh_time_label)
            w.textEdited.connect(lambda _t, w=w: self._clear_marks(w))  # you've checked / typed it
            w.editingFinished.connect(lambda w=w: w.setText(fmt_time(parse_time(w.text())))
                                      if parse_time(w.text()) else None)
        self.date.dateChanged.connect(self._refresh_time_label)
        time_w = QWidget()
        time_w.setFixedHeight(CONTROL_H)  # full-height boxes even with the "Filled …" line under them
        time_row = QHBoxLayout(time_w)
        time_row.setContentsMargins(0, 0, 0, 0)
        time_row.setSpacing(XS)
        time_row.addWidget(self.time, 1)
        time_row.addWidget(QLabel("→", objectName="caption"))
        time_row.addWidget(self.exit_time, 1)
        self.win_btn = QPushButton("Win", objectName="win", checkable=True)
        self.loss_btn = QPushButton("Loss", objectName="loss", checkable=True)
        self.be_btn = QPushButton("Breakeven", objectName="be", checkable=True)
        self.be_btn.setToolTip("A $0 result — left out of win rate and average win / loss")
        self.be_btn.toggled.connect(self._on_breakeven)
        self.outcome_group = QButtonGroup(self)
        self.outcome_group.setExclusive(True)
        result = QHBoxLayout()
        result.setSpacing(S)
        for b in (self.win_btn, self.loss_btn, self.be_btn):
            self.outcome_group.addButton(b)
            b.pressed.connect(lambda b=b: setattr(self, "_was_picked", b.isChecked()))
            b.clicked.connect(self._unpick_result)
            b.clicked.connect(self._refresh_pnl)
            result.addWidget(b)
        result_w = QWidget()
        result_w.setLayout(result)
        result.setContentsMargins(0, 0, 0, 0)
        self.amount = QLineEdit(placeholderText="0.00")
        self.amount.setValidator(NumberValidator(0, 1e9, 2, self.amount))
        self.amount.setToolTip("Enter the size of the win or loss; Win/Loss sets the sign")
        # With an Outcome picked, the amount is worked out; "Override" lets you type it instead.
        self.pnl_override = QCheckBox("Override")
        self.pnl_override.setObjectName("inline")
        self.pnl_override.setToolTip("Type the P/L yourself instead of using the worked-out value")
        self.pnl_override.toggled.connect(self._refresh_pnl)
        self.pnl_override.hide()
        amount_head = QHBoxLayout()
        amount_head.setContentsMargins(0, 0, 0, 0)
        self.amount_label = QLabel(caps(f"Amount gained / lost ({CURRENCY})"), objectName="fieldLabel")
        amount_head.addWidget(self.amount_label)
        amount_head.addStretch()
        amount_head.addWidget(self.pnl_override)
        amount_field = QVBoxLayout()
        amount_field.setSpacing(S)
        amount_field.addLayout(amount_head)
        amount_field.addWidget(self.amount)

        # Outcome: how the trade ended. Works out the P/L and the result automatically.
        clear_outcome = QPushButton("Clear", objectName="link")
        clear_outcome.setToolTip("No outcome — pick the result and type the amount yourself")
        clear_outcome.clicked.connect(lambda: (self.exit_outcome.set_value(""), self._refresh_pnl(), self._mark_dirty()))
        self.exit_outcome = ChoiceRow(None, trailing=clear_outcome)
        self.exit_outcome.set_options(list(EXIT_OUTCOMES.values()))
        self.exit_outcome.changed.connect(self._on_outcome_picked)
        self.pnl_info = QLabel(objectName="caption")
        self.pnl_info.setWordWrap(True)
        outcome_box = QVBoxLayout()
        outcome_box.setSpacing(XS)
        outcome_box.addWidget(self.exit_outcome)
        outcome_box.addWidget(self.pnl_info)
        outcome_w = QWidget()
        outcome_w.setLayout(outcome_box)
        outcome_box.setContentsMargins(0, 0, 0, 0)
        self.exit_price = QLineEdit(placeholderText="Price you closed at")
        self.exit_price.textChanged.connect(self._refresh_pnl)

        # Risk-reward: worked out from prices, or typed in
        self.entry = QLineEdit(placeholderText="Entry price")
        self.stop = QLineEdit(placeholderText="Stop-loss price")
        self.target = QLineEdit(placeholderText="Take-profit price")
        price_validator = NumberValidator(0, 1e12, 8, self)
        for w in (self.entry, self.stop, self.target, self.exit_price):
            w.setValidator(price_validator)
        for w in (self.entry, self.stop, self.target):
            w.textChanged.connect(self._refresh_rr)
            w.textEdited.connect(lambda _t, w=w: self._clear_marks(w))  # you've checked / changed it
        # Every take profit the import found (Trade.take_profits), when that says more than the box does.
        self.take_profits_note = QLabel(objectName="caption")
        self.take_profits_note.setWordWrap(True)
        self.take_profits_note.setToolTip("Every take profit the import found for this trade, nearest to the entry "
                                          "first. The furthest is saved as the Take profit, unless the trade already "
                                          "had one.")
        self.take_profits_note.hide()
        self.target.textChanged.connect(self._refresh_take_profits_note)
        self.rr = QLineEdit()
        self.rr.setValidator(NumberValidator(0, 1000, 2, self))
        self.rr.textChanged.connect(self._refresh_rr)
        self.rr_manual = QCheckBox("Type manually")
        self.rr_manual.setObjectName("inline")
        self.rr_manual.toggled.connect(self._on_rr_manual)
        rr_head = QHBoxLayout()
        rr_head.setContentsMargins(0, 0, 0, 0)
        self.rr_label = QLabel(caps("Risk : reward"), objectName="fieldLabel")
        rr_head.addWidget(self.rr_label)
        rr_head.addStretch()
        rr_head.addWidget(self.rr_manual)
        rr_field = QVBoxLayout()
        rr_field.setSpacing(S)
        rr_field.addLayout(rr_head)
        rr_field.addWidget(self.rr)

        # Risk: type the dollars; the % of the account is worked out (read-only)
        self.risk = QLineEdit(placeholderText="Dollars risked")
        self.risk.setValidator(NumberValidator(0, 1e9, 2, self.risk))
        self.risk.setToolTip("How much you risked on this trade, in dollars")
        self.risk.textChanged.connect(self._refresh_risk)
        self.risk_pct = QLineEdit(readOnly=True, placeholderText="Worked out from the risk")
        self.risk_pct.setFocusPolicy(Qt.NoFocus)
        self.risk_pct.setToolTip("Risk as a percentage of this trade's account size — calculated automatically")
        # Position size. The screenshot review and the CSV import fill it in.
        # The exact futures contract "View on chart" opens (e.g. MGCZ2026): filled in from the fills, else the date.
        # Type over it to change it; clear it to have it worked out again.
        self.contract = QLineEdit(placeholderText="e.g. MGCZ2026")
        self.contract.setToolTip("The futures contract this trade was taken on. View on chart opens this contract, "
                                 "so the prices line up even after a roll. Worked out from the fills, else from the "
                                 "date; type over it to change it, or clear it to work it out again.")
        self.contract_note = QLabel(objectName="caption", textFormat=Qt.PlainText)
        self._contract_auto = ""  # what was last worked out (followed while the box still shows it)
        self._contract_source = ""  # "fills" / "date" / ""
        self.contracts = QLineEdit(placeholderText="e.g. 2")
        self.contracts.setValidator(NumberValidator(0, 1e9, 4, self.contracts))
        self.contracts.setToolTip("How many contracts (or units) you traded")

        self.stars = StarRating()
        time_field = field_box("Entry → exit", time_w)
        self.time_label = time_field.itemAt(0).widget()
        # The exact times of the fills read from TradingView, to the second, right under the time boxes.
        self.exact_times = QLabel(objectName="caption", textFormat=Qt.PlainText)
        self.exact_times.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.exact_times.hide()
        time_field.addWidget(self.exact_times)
        # Said under an empty box of a trade whose orders were looked at (see _refresh_orders).
        self.stop_flag, self.target_flag, self.risk_flag = (QLabel(ENTER_IT, objectName="fieldFlag") for _ in range(3))
        for flag in (self.stop_flag, self.target_flag, self.risk_flag):
            flag.hide()
        risk_pct_field = field_box("Risk % of account", self.risk_pct)
        self.risk_pct_label = risk_pct_field.itemAt(0).widget()
        grid.addLayout(field_box("Account", self.account), 0, 0, 1, 3)
        grid.addLayout(field_box("Strategy", self.strategy), 1, 0, 1, 3)
        grid.addLayout(field_box("Checklist", checklist_box), 0, 3, 2, 1, Qt.AlignTop)
        symbol_field = field_box("Symbol", self.symbol)
        if _style.LOOK != "classic":
            symbol_field.addStretch()  # level with the Contract box, which has a note under it
        grid.addLayout(symbol_field, 2, 0, 1, 3)
        contract_field = field_box("Contract", self.contract)
        contract_field.addWidget(self.contract_note)
        contract_field.addStretch()
        grid.addLayout(contract_field, 2, 3)
        date_field = field_box("Date", self.date)
        grid.addLayout(date_field, 3, 0)
        grid.addLayout(time_field, 3, 1)
        result_field = field_box("Result", result_w)
        self.result_label = result_field.itemAt(0).widget()
        grid.addLayout(result_field, 3, 2)
        grid.addLayout(amount_field, 3, 3)
        self.beside_times = (date_field, result_field, amount_field)
        target_field = field_box("Take profit", self.target)
        target_field.addWidget(self.target_flag)
        target_field.addWidget(self.take_profits_note)
        stop_field = field_box("Stop loss", self.stop)
        stop_field.addWidget(self.stop_flag)
        entry_field = field_box("Entry price", self.entry)
        # Under each price: which method found it, or what was read from a screenshot and waits for your answer.
        self.price_sources: dict[str, QLabel] = {}
        self.suggestions: dict[str, SuggestionBox] = {}
        for name, field, box in ((recovery.ENTRY, entry_field, self.entry), (recovery.STOP, stop_field, self.stop),
                                 (recovery.TARGET, target_field, self.target)):
            self.price_sources[name] = QLabel(objectName="caption", textFormat=Qt.PlainText)
            self.price_sources[name].hide()
            self.suggestions[name] = SuggestionBox(box)
            self.suggestions[name].answered.connect(self._answer)
            field.addWidget(self.price_sources[name])
            field.addWidget(self.suggestions[name])
        price_fields = (entry_field, stop_field, target_field, rr_field)
        for c, field in enumerate(price_fields):
            field.addStretch()  # the four boxes stay on one line when the note shows under Take profit
            grid.addLayout(field, 4, c)
        risk_field = field_box(f"Risk ({CURRENCY})", self.risk)
        risk_field.addWidget(self.risk_flag)
        self.beside_risk = (field_box("Setup quality", self.stars),)
        size_fields = (risk_field, risk_pct_field, field_box("Contracts", self.contracts))
        for c, field in enumerate(size_fields):
            field.addStretch()  # on one line too when the risk is flagged (the stars: see _level)
            grid.addLayout(field, 5, c)
        grid.addLayout(self.beside_risk[0], 5, 3)
        grid.addLayout(field_box("Outcome", outcome_w), 6, 0, 1, 3)
        exit_field = field_box("Exit price", self.exit_price)
        self.exit_price_label = exit_field.itemAt(0).widget()
        grid.addLayout(exit_field, 6, 3, Qt.AlignTop)

        self.reduced_risk = ChoiceRow(None)
        self.reduced_risk.set_options(["No", "Yes"],
                                      {"Yes": "A valid setup you took at smaller size because you didn't fully like it"})
        clear_rules = QPushButton("Clear", objectName="link")
        clear_rules.setToolTip("Leave it unanswered")
        clear_rules.clicked.connect(lambda: (self.rules_followed.set_value(""), self._mark_dirty()))
        self.rules_followed = ChoiceRow(None, trailing=clear_rules)
        self.rules_followed.set_options(["Yes", "No"])
        self.rules_followed.setToolTip("Trades marked Yes make up the rules-followed Sharpe ratio on Stats")
        grid.addLayout(field_box("Reduced risk", self.reduced_risk), 7, 0)
        grid.addLayout(field_box("Rules followed", self.rules_followed), 7, 1, 1, 3)
        # Your own questions that are asked on every trade (Tags > Manage questions…)
        self.questions_box = QWidget()
        self._questions_grid = QGridLayout(self.questions_box)
        self._questions_grid.setContentsMargins(0, 0, 0, 0)
        self._questions_grid.setHorizontalSpacing(L)
        self._questions_grid.setVerticalSpacing(M)
        for c in range(2):
            self._questions_grid.setColumnStretch(c, 1)
        grid.addWidget(self.questions_box, 8, 0, 1, 4)
        for c in range(4):
            grid.setColumnStretch(c, 1)
        dl.addLayout(grid)
        # The exact fills read from TradingView for this trade (to the second); hidden when there are none.
        self.fills_info = QLabel(objectName="caption", textFormat=Qt.PlainText)
        self.fills_info.setWordWrap(True)
        self.fills_info.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.fills_info.hide()
        dl.addWidget(self.fills_info)
        lay.addWidget(details)

    def _build_orders(self, lay):
        # Orders: what the fill review or an import kept of its stops, targets and exits (hidden when there is nothing)
        self.orders_card, ol = card("Orders", spacing=S)
        self.orders = OrdersPanel()
        ol.addWidget(self.orders)
        self.orders_card.hide()
        lay.addWidget(self.orders_card)
        for w in (self.entry, self.stop, self.contracts):
            w.textChanged.connect(self._follow_risk)
        for w in (self.entry, self.stop, self.target, self.risk, self.contracts):
            w.textChanged.connect(self._refresh_orders)

    def _build_partials(self, lay):
        # Partials: several exits, plus the runner; the trade's P/L is their total
        partials_card, pl = card("Partials")
        self.exits = ExitsPanel(lambda: (parse_number(self.risk.text()), *self._prices()))
        pl.addWidget(self.exits)
        lay.addWidget(partials_card)

    def _build_screenshots(self, lay):
        # Screenshots: several per trade, each labelled with its timeframe
        shot_card, sl = card("Screenshots")
        self.image_tabs = ImageTabs(thumbnails=True)
        self.image_tabs.selected.connect(self._select_image)
        sl.addWidget(self.image_tabs)
        self.shot = DropImageBox(
            "Drop chart screenshots here, click to browse,\nor press Ctrl+V to paste from the clipboard", height=340
        )
        self.shot.clicked.connect(self._shot_clicked)
        self.shot.fileDropped.connect(self._set_pending_file)
        sl.addWidget(self.shot)
        edit_labels = QPushButton("Edit labels…", objectName="link")
        edit_labels.setToolTip("Change the list of timeframe labels")
        edit_labels.clicked.connect(self._edit_timeframes)
        self.timeframe = ChoiceRow(OTHER_TIMEFRAME, "Type a timeframe, e.g. 30m", trailing=edit_labels)
        self.timeframe.set_options(self.db.timeframes())
        self.timeframe.changed.connect(self._timeframe_changed)
        self.timeframe_field = QWidget()
        tf_lay = field_box("Timeframe of this screenshot", self.timeframe)
        tf_lay.setContentsMargins(0, 0, 0, 0)
        self.timeframe_field.setLayout(tf_lay)
        sl.addWidget(self.timeframe_field)
        shot_btns = QHBoxLayout()
        shot_btns.setSpacing(S)
        self.upload_btn = QPushButton("Add image…")
        self.upload_btn.setToolTip("Add one or more screenshots from files")
        self.upload_btn.clicked.connect(self.browse_screenshot)
        self.paste_btn = QPushButton("Paste")
        self.paste_btn.setToolTip("Ctrl+V — adds the clipboard image as another screenshot")
        self.paste_btn.clicked.connect(self.paste_screenshot)
        self.view_btn = QPushButton("View full size")
        self.view_btn.clicked.connect(self.view_screenshot)
        self.remove_btn = QPushButton("Remove this image", objectName="danger")
        self.remove_btn.clicked.connect(self.remove_screenshot)
        self.read_btn = QPushButton("Read prices && times")   # (one & would underline the next letter)
        self.read_btn.clicked.connect(lambda: (self.read_prices(auto=False), self.read_times(auto=False)))
        self.read_btn.setToolTip("Read Stop loss / Entry / Take profit from the red / grey / green price labels on "
                                 "this screenshot's price axis, for you to accept, and fill in the entry / exit times "
                                 "from the Candle Times labels under the trade arrows (works offline)")
        for b in (self.upload_btn, self.paste_btn, self.view_btn, self.read_btn):
            shot_btns.addWidget(b)
        shot_btns.addStretch()
        shot_btns.addWidget(self.remove_btn)
        sl.addLayout(shot_btns)
        # what "Read prices" found
        self.read_info = QLabel(objectName="caption", textFormat=Qt.PlainText)
        self.read_info.setWordWrap(True)
        self.read_info.hide()
        sl.addWidget(self.read_info)
        # what reading the entry / exit times found
        self.time_info = QLabel(objectName="caption", textFormat=Qt.PlainText)
        self.time_info.setWordWrap(True)
        self.time_info.hide()
        sl.addWidget(self.time_info)
        lay.addWidget(shot_card)

    def _build_tags(self, lay):
        # Tags
        tags_card, tl = card(None, spacing=0)
        self.tags_box = QVBoxLayout()
        self.tags_box.setSpacing(S)
        tl.addLayout(self.tags_box)
        self.other = QLineEdit(placeholderText="Anything the tags above don't cover…")
        tl.addLayout(field_box("Other", self.other))
        lay.addWidget(tags_card)

    def _build_notes(self, lay):
        # Review notes
        notes_card, nl = card("Review notes")
        self.notes = QPlainTextEdit(
            placeholderText="Why did it win or lose? What went wrong — even if it was a winner? "
                            "What would you do differently next time?"
        )
        self.notes.setMinimumHeight(170)
        nl.addWidget(self.notes)
        lay.addWidget(notes_card)

    def _connect_inputs(self):
        self.strategy.changed.connect(self._refresh_checklist_button)
        for sig in (self.time.textChanged, self.date.dateChanged, self.symbol.changed, self.timeframe.changed,
                    self.entry.textChanged, self.stop.textChanged, self.target.textChanged, self.exits.changed):
            sig.connect(self._refresh_chart_button)
        for sig in (self.date.dateChanged, self.time.textChanged, self.symbol.changed):
            sig.connect(self._refresh_contract)
        for sig in (self.symbol.changed, self.contract.textChanged):   # (after the contract has followed the symbol)
            sig.connect(self._follow_risk)
            sig.connect(self._refresh_orders)
        self.contract.textChanged.connect(self._refresh_contract_note)
        self.contract.textChanged.connect(self._refresh_chart_button)
        for sig in (self.account.changed, self.risk.textChanged, self.contract.textChanged,
                    self.date.dateChanged, self.time.textChanged, self.exit_time.textChanged, self.symbol.changed,
                    self.strategy.changed,
                    self.outcome_group.buttonToggled, self.amount.textChanged, self.entry.textChanged,
                    self.stop.textChanged, self.target.textChanged, self.rr.textChanged, self.rr_manual.toggled,
                    self.contracts.textChanged,
                    self.stars.changed, self.other.textChanged, self.notes.textChanged,
                    self.exit_outcome.changed, self.exit_price.textChanged, self.pnl_override.toggled,
                    self.reduced_risk.changed, self.rules_followed.changed, self.exits.changed):
            sig.connect(self._mark_dirty)
        # every input the P/L depends on
        for sig in (self.risk.textChanged, self.entry.textChanged, self.stop.textChanged, self.target.textChanged,
                    self.rr.textChanged, self.rr_manual.toggled, self.exits.changed, self.amount.textEdited):
            sig.connect(self._refresh_pnl)

    # ---- account / risk helpers -------------------------------------------------

    def reload_accounts(self):
        was_loading, self._loading = self._loading, True
        accounts = self.db.accounts()
        current = self.trade.account_id if hasattr(self, "trade") else None
        archived = self.db.accounts_by_id().get(current)
        if archived and not archived.active:  # an archived account stays selectable on its own trades
            accounts.append(archived)
        self._accounts = {a.name: a for a in accounts}
        self.account.set_options(list(self._accounts),
                                 {a.name: f"Account size {money(a.size, signed=False)}" for a in accounts if a.size})
        self._loading = was_loading

    def _account(self) -> Account | None:
        return self._accounts.get(self.account.value()[0])

    def _set_account(self, account_id: int | None):
        name = next((n for n, a in self._accounts.items() if a.id == account_id), "")
        if not name and account_id is not None:
            self.reload_accounts()
            name = next((n for n, a in self._accounts.items() if a.id == account_id), "")
        self.account.set_value(name)
        self._refresh_risk()

    def _on_account_changed(self):
        # Sticky for the next new trade — but only when picked on a new trade. On an
        # existing trade it becomes sticky when that change is saved (see save()).
        if not self._loading and self._account() and self.trade.id is None:
            self.db.set_sticky_account(self._account().id)
        self._refresh_risk()

    # ---- result (win / loss / breakeven) ------------------------------------------

    def _outcome(self) -> str:
        for name, b in (("win", self.win_btn), ("loss", self.loss_btn), ("breakeven", self.be_btn)):
            if b.isChecked():
                return name
        return ""

    def _set_outcome(self, outcome: str):
        self.outcome_group.setExclusive(False)  # allow "nothing picked" for new trades
        for name, b in (("win", self.win_btn), ("loss", self.loss_btn), ("breakeven", self.be_btn)):
            b.setChecked(name == outcome)
        self.outcome_group.setExclusive(True)
        self._on_breakeven(outcome == "breakeven")

    def _unpick_result(self):
        """A second click on the result of an open trade takes it back: the trade stays open."""
        if self.trade.is_open and self._was_picked:
            self._set_outcome("")
            self._mark_dirty()

    def _on_breakeven(self, on: bool):
        """Breakeven is always $0, so the amount box is cleared and disabled. Switching
        back to Win / Loss puts back the amount that was there before."""
        if on:
            if self.amount.text():
                self._amount_before_be = self.amount.text()
            self.amount.clear()
        elif not self.amount.text() and self._amount_before_be:
            self.amount.setText(self._amount_before_be)
            self._amount_before_be = ""
        self.amount.setEnabled(not on)
        self.amount.setPlaceholderText("$0 — breakeven" if on else "0.00")

    def _add_account(self):
        from tag_manager import AccountDialog
        dlg = AccountDialog(self.db, parent=self)
        if dlg.exec() and dlg.account_id:
            self.reload_accounts()
            self._set_account(dlg.account_id)
            self.db.set_sticky_account(dlg.account_id)
            self._mark_dirty()

    def _refresh_risk(self, *_):
        account = self._account()
        risk = parse_number(self.risk.text())
        if account:
            self.risk_pct_label.setText(caps("Risk % of account" + (f"  ·  {short_money(account.size)}" if account.size
                                                                     else "")))
        if account and risk is not None and account.size:
            self.risk_pct.setText(f"{risk / account.size * 100:.2f}%")
        else:
            self.risk_pct.setText("")

    # ---- symbol / RR helpers -------------------------------------------------

    def _plus_tag(self, category: str) -> QPushButton:
        """The "+" that ends a tag row: adds a tag of your own to that row (a mistake, a setup...)."""
        b = QPushButton("+", objectName="tag")
        b.setToolTip(as_written(f"Add your own to {category}"))
        b.clicked.connect(lambda: self.add_tag(category))
        return b

    def add_tag(self, category: str):
        name, ok = QInputDialog.getText(self, f"Add to {category}", "Name (shown as a button you can tick):")
        name = name.strip()
        if not ok or not name:
            return
        same = next((t for t in self.db.tags() if t.category == category and t.name.lower() == name.lower()), None)
        if same is None:
            tag_id = self.db.add_tag(category, name)
        else:   # one you archived comes back, so its old trades keep it
            tag_id = same.id
            self.db.set_tag_active(tag_id, True)
        self.rebuild_tags()
        if tag_id in self._tag_buttons:
            self._tag_buttons[tag_id].setChecked(True)   # ticked on this trade, which is why you added it
        self._mark_dirty()

    def add_question(self):
        """Adds a question of your own to the chosen strategy's checklist, and shows it in the checklist window."""
        from strategies_view import QuestionDialog   # (here: strategies_view's widgets need the app's style first)
        sid = self.strategy.strategy_id()
        if sid is None:
            return
        parent = self._checklist_win if self._checklist_win is not None and self._checklist_win.isVisible() else self
        dialog = QuestionDialog(Question(strategy_id=sid), 0, parent)
        if not dialog.exec():
            return
        self.db.save_question(dialog.question)
        self._refresh_checklist_button()

    def _add_symbol(self):
        name, ok = QInputDialog.getText(self, "Add symbol", "Symbol name (shown as a quick-pick button):")
        name = name.strip()
        if not ok or not name:
            return
        if name not in self.db.symbols(active_only=False):
            self.db.add_symbol(name)
        else:
            self.db.set_symbol_active(name, True)
        self.reload_symbols()
        self.symbol.set_value(name)
        self._mark_dirty()

    def reload_symbols(self):
        symbol = self._symbol_text()
        saved = self.db.trade(self.trade.id) if self.trade.id is not None else None
        if saved and symbol == self.trade.symbol:
            self.trade.symbol = symbol = saved.symbol   # it may have been renamed
        was_loading, self._loading = self._loading, True
        self.symbol.set_options(self.db.symbols())
        self._set_symbol(symbol)   # still this trade's, also when it was archived
        self._loading = was_loading

    def _symbol_text(self) -> str:
        return self.symbol.value()[0]

    def _set_symbol(self, symbol: str):
        """Picks this trade's symbol. One that isn't on your list (from an import or a screenshot, or one you archived) gets a
        button of its own while this trade is open, so saving keeps it as it is; "+" adds it to your list."""
        self.symbol.offer_and_pick(self.db.symbols(), symbol)

    def _prices(self):
        return parse_number(self.entry.text()), parse_number(self.stop.text()), parse_number(self.target.text())

    def _on_rr_manual(self, manual: bool):
        self.rr.setReadOnly(not manual)
        self.rr.setPlaceholderText("e.g. 2.5" if manual else "Fill in the prices")
        if not manual:
            self._refresh_rr()
        elif not self._loading:
            self.rr.selectAll()
            self.rr.setFocus()

    def _refresh_rr(self, *_):
        """Keep the RR box in sync with the prices (auto mode) and label it."""
        if self.rr_manual.isChecked():
            value = parse_number(self.rr.text())
            self.rr_label.setText(caps("Risk : reward  ·  manual") if value is not None else caps("Risk : reward"))
            return
        rr, note = risk_reward(*self._prices())
        blocker = QSignalBlocker(self.rr)
        self.rr.setText(f"{rr:.2f}" if rr is not None else "")
        blocker.unblock()
        self.rr_label.setText(caps(f"Risk : reward  ·  {note}") if note else caps("Risk : reward"))

    def _refresh_take_profits_note(self, *_):
        """The small line under Take profit: hidden when the import found nothing the box doesn't already say."""
        found = [fmt_num(p) for p in self.trade.take_profits]
        typed = parse_number(self.target.text())
        self.take_profits_note.setText("TP orders in the file: " + "\u00a0· ".join(found) if found else "")
        self.take_profits_note.setVisible(bool(found) and found != [fmt_num(typed) if typed is not None else ""])

    def _rr_value(self) -> float | None:
        if self.rr_manual.isChecked():
            return parse_number(self.rr.text())
        return risk_reward(*self._prices())[0]

    # ---- setup checklist -------------------------------------------------------------

    def reload_strategies(self):
        """The strategies or the questions were edited."""
        was_loading, self._loading = self._loading, True
        self.strategy.reload()
        self._show_questions()
        self._refresh_checklist_button()
        self._loading = was_loading
        if not self.dirty:
            self.trade.strategy = self.strategy.value()[0]
            self._refresh_header()

    def _asked(self) -> list[Question]:
        return asked(self.db.questions(), self.strategy.strategy_id(), self._checklist)

    def _show_questions(self):
        """The questions asked on every trade, with this trade's answers."""
        clear_layout(self._questions_grid)
        questions = [q for q in self._asked() if q.strategy_id is None]
        for i, q in enumerate(questions):
            buttons = question_buttons(q, self._checklist.get(q.key))
            buttons.changed.connect(partial(self._answer_question, q, buttons))
            field = field_box(q.text, buttons)
            text = field.itemAt(0).widget()
            text.setTextFormat(Qt.PlainText)
            text.setWordWrap(True)
            field.addStretch()
            self._questions_grid.addLayout(field, i // 2, i % 2)
        self.questions_box.setVisible(bool(questions))

    def _answer_question(self, q: Question, buttons: ChoiceButtons):
        self._keep_answers([q], {q.key: buttons.value()})

    def _keep_answers(self, questions: list[Question], answers: dict[str, int | None]):
        """Replaces this trade's answers to these questions. Its answers to others, another strategy's say, stay."""
        new = {key: value for key, value in self._checklist.items() if key not in {q.key for q in questions}}
        new |= {key: value for key, value in answers.items() if value is not None}
        if new != self._checklist:
            self._checklist = new
            self._mark_dirty()

    def unsaved_answers(self) -> set[str]:
        """The questions answered on this trade since it was saved: Question.key."""
        return self._checklist.keys() - self.trade.checklist.keys()

    def _checklist_for(self) -> tuple[str, list[Question]]:
        """(strategy, the questions of its checklist) for the chosen strategy."""
        return self.strategy.value()[0], [q for q in self._asked() if q.strategy_id is not None]

    def _refresh_checklist_button(self, *_, sync_window: bool = True):
        strategy, questions = self._checklist_for()
        # A saved trade shows its answers in place (the pop-up is only for filling one in); a new trade has the button.
        show_block = self.trade.id is not None and bool(questions)
        for w_ in (self.checklist_btn, self.checklist_note):
            w_.setVisible(not show_block)
        self.checklist_block.setVisible(show_block)
        answered = sum(q.key in self._checklist for q in questions)
        if show_block:
            self.checklist_answers.setText("\n".join(f"{q.text}  {q.answer_text(self._checklist.get(q.key))}"
                                                     for q in questions) if answered else "No answers saved yet")
            self.checklist_edit.setText("Edit answers" if answered else "Fill in answers")
        self.checklist_btn.setEnabled(bool(questions))
        self.add_question_btn.setEnabled(self.strategy.strategy_id() is not None)
        self.add_question_btn.setToolTip(as_written(f"Add a question of your own to the {strategy} checklist")
                                         if self.strategy.strategy_id() is not None else "Pick a strategy first")
        if not questions:
            self.checklist_note.setText(f"No checklist for {strategy} yet: press + to add a question." if strategy
                                        else "Pick a strategy first.")
            self.checklist_btn.setToolTip("Press + to add your own questions")
        else:
            self.checklist_note.setText(f"{answered} of {len(questions)} answered" if answered
                                        else f"{strategy} · not started")
            self.checklist_btn.setToolTip(plain(f"Opens the {strategy} checklist in its own window — leave it open beside "
                                                "TradingView. Your answers are saved with the trade."))
        if sync_window:
            self._sync_checklist_window()

    def edit_saved_checklist(self):
        """'Edit answers' on a saved trade: opens the window again (it closes when you save)."""
        self._editing_saved = True
        self.open_checklist()

    def _checklist_subtitle(self) -> str:
        """Which trade the floating window is for: the one in the form right now."""
        name = self._symbol_text() or "New trade"
        day = self.date.date().toString("ddd d MMM yyyy")
        return f"{name} · {day}" + (" · not saved yet" if self.trade.id is None else "")

    def _sync_checklist_window(self):
        """Keep an open checklist window showing this trade's answers: refresh it when the trade or strategy
        changes, close it if the strategy has no checklist."""
        win = self._checklist_win
        if win is None or not win.isVisible():
            return
        strategy, questions = self._checklist_for()
        # The pop-up is for a trade you're filling in. A saved trade doesn't use it (unless you chose "Edit answers").
        if not questions or (self.trade.id is not None and not self._editing_saved):
            win.close()
            return
        win.set_state(strategy, questions, self._checklist, self._checklist_subtitle())

    def open_checklist(self):
        """Opens (or brings forward) the floating checklist window for the chosen strategy."""
        strategy, questions = self._checklist_for()
        if not questions:
            return
        if self._checklist_win is None:
            # No parent: an independent window with its own taskbar button. (A window owned by the journal
            # would bring the whole journal forward whenever you click it.) close_checklist() closes it with the app.
            self._checklist_win = ChecklistWindow()
            self._checklist_win.answersChanged.connect(self._apply_checklist)
            self._checklist_win.add_question = self.add_question
        win = self._checklist_win
        win.set_state(strategy, questions, self._checklist, self._checklist_subtitle())
        win.show()
        win.raise_()
        win.activateWindow()

    def _apply_checklist(self, answers: dict):
        """A click in the checklist window: update this trade's answers straight away."""
        self._keep_answers(self._checklist_win.questions, answers)
        self._refresh_checklist_button(sync_window=False)

    def close_checklist(self):
        """Close the floating checklist window (it has no parent, so the app calls this when the journal closes)."""
        self._editing_saved = False
        if self._checklist_win is not None:
            self._checklist_win.close()

    # ---- view on chart --------------------------------------------------------------

    def _chart_args(self):
        """What the chart link is built from: this form's symbol, date (for the contract) and screenshot timeframes
        (the selected screenshot's first), so it works on unsaved edits too."""
        labels = [im["timeframe"] for im in self._images]
        if self._images and self._current_image < len(self._images):
            labels.insert(0, self._images[self._current_image]["timeframe"])
        symbol = self._symbol_text()
        tv, _note = contracts.chart_symbol(symbol, self.contract.text().strip() or self._contract_auto)
        return symbol, self.date.date().toString("yyyy-MM-dd"), labels, tv

    def _refresh_chart_button(self, *_):
        symbol, _day, _labels, tv = self._chart_args()
        problem = chart_link.chart_problem(symbol)
        self.chart_btn.setEnabled(not problem)
        self.chart_btn.setText(f"View on chart · {problem}" if problem else "View on chart")
        self.chart_btn.setToolTip("The chart link needs a symbol." if problem else f"Opens {tv} on TradingView.")

    def view_on_chart(self):
        symbol, day, labels, tv = self._chart_args()
        url = chart_link.chart_url(symbol, labels, tv_override=tv)
        if not url:
            return
        # A saved trade with no contract yet keeps the one worked out here, once.
        t = self.trade
        if t.id is not None and not t.contract and self.contract.text().strip() == self._contract_auto \
                and t.symbol == symbol and t.trade_date == day:
            self.db.ensure_contract(t)
        chart_link.open_chart(url)

    # ---- futures contract ----------------------------------------------------------

    def _work_out_contract(self, trade_id: int | None) -> tuple[str, str]:
        """(contract, 'fills' / 'date' / '') for what the form shows now: the saved fills first, then the date."""
        fills = self.db.trade_fills(trade_id) if trade_id is not None else []
        return contracts.resolve(self._symbol_text(), self.date.date().toString("yyyy-MM-dd"),
                                 parse_time(self.time.text()) or "", fills)

    def _refresh_contract(self, *_):
        """Symbol, date or time changed: the box follows the newly worked-out contract while it still shows the
        old worked-out one (or nothing). A contract you typed yourself is left alone."""
        if self._loading:
            return
        auto, source = self._work_out_contract(self.trade.id)
        old_auto, self._contract_auto, self._contract_source = self._contract_auto, auto, source
        text = self.contract.text().strip()
        if text in ("", old_auto) and text != auto:
            self.contract.setText(auto)
        self._refresh_contract_note()

    def _refresh_contract_note(self, *_):
        """The small line under the box: where the contract came from, or that the chart will be continuous."""
        text = self.contract.text().strip()
        symbol = self._symbol_text()
        exact, note = contracts.chart_symbol(symbol, text or self._contract_auto)
        if text and not contracts.canonical(text, self.date.date().year()):
            msg = "Type it like MGCZ2026 or MGCZ6"
        elif note:
            msg = ("Exchange not known: " if text else "") + note[0].upper() + note[1:]
        elif not text:
            msg = f"Left blank: uses {self._contract_auto}" if self._contract_auto else ""
        elif contracts.canonical(text, self.date.date().year()) == self._contract_auto and self._contract_source:
            msg = "From the fills" if self._contract_source == "fills" else "From the trade date"
        else:
            msg = "Typed by you"
        self.contract_note.setText(msg)
        self.contract_note.setToolTip(as_written(f"View on chart opens {exact}") if exact else "")
        self.contract_note.setVisible(bool(msg))

    def _refresh_time_label(self, *_):
        """'ENTRY → EXIT · LONDON · 1H 25M' — the session and how long the trade ran."""
        entry, exit_ = parse_time(self.time.text()), parse_time(self.exit_time.text())
        if entry is None or exit_ is None:
            bits = ["use e.g. 9:30 am"]
        else:
            bits = [session_for(entry, self.date.date().toString("yyyy-MM-dd")),
                    Trade(trade_time=entry, exit_time=exit_, exit_days=self.trade.exit_days).duration_label]
        hint = "  ·  ".join(b for b in bits if b)
        self.time_label.setText(caps(f"Entry → exit  ·  {hint}") if hint else caps("Entry → exit"))

    def _on_flag(self, flagged: bool):
        self.flag_btn.setText("⚑  Needs review — come back later" if flagged else "⚐  Flag for review")
        if self._loading:
            return
        self.trade.needs_review = flagged
        if self.trade.id is not None:  # saved trades: the flag saves on its own
            self.db.set_needs_review(self.trade.id, flagged)
            self.flagChanged.emit(self.trade.id)
        else:
            self._mark_dirty()

    def rebuild_tags(self):
        """(Re)create tag toggles from the database, keeping current selections."""
        keep = self._checked_tag_ids()
        was_loading, self._loading = self._loading, True
        clear_layout(self.tags_box)
        self._tag_buttons = {}

        def make(tag):
            b = TagButton(tag)
            b.setChecked(tag.id in keep)
            b.toggled.connect(self._mark_dirty)
            self._tag_buttons[tag.id] = b
            return b

        # Source tags (Imported, Screenshot) say where the trade came from: the journal sets them from the trade's fills,
        # so they sit in their own section, locked, and only the ones this trade has are shown.
        tips = sources.source_tips(self.db)
        categories = self.db.categories(active_only=True)
        rest = {c: [t for t in tags if t.id not in tips] for c, tags in categories.items()}
        add_tag_groups(self.tags_box, {c: tags for c, tags in rest.items() if tags}, make, add_button=self._plus_tag)
        self._source_buttons = {}
        self._source_box = None
        source = [t for tags in categories.values() for t in tags if t.id in tips]
        if source:
            def make_locked(tag):
                b = LockedTagButton(tag, tips[tag.id])
                b.setChecked(tag.id in keep)
                self._tag_buttons[tag.id] = b
                self._source_buttons[tag.id] = b
                return b

            box = QWidget()
            lay = QVBoxLayout(box)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(self.tags_box.spacing())
            if any(rest.values()):
                lay.addSpacing(M)
            add_tag_groups(lay, {source[0].category: source}, make_locked)
            self.tags_box.addWidget(box)
            self._source_box = box
        self.tags_box.addSpacing(M)
        self._hidden_tag_ids = keep - set(self._tag_buttons)  # archived tags stay attached to the trade
        self._show_sources()
        self._loading = was_loading

    def _show_sources(self):
        """Only the Source tags this trade has are shown; a trade with none (typed by hand) shows no Source section."""
        for b in self._source_buttons.values():
            b.setVisible(b.isChecked())
        if self._source_box is not None:
            self._source_box.setVisible(any(b.isChecked() for b in self._source_buttons.values()))

    @staticmethod
    def _untimed_import(rows) -> bool:
        """Fills imported from a file that gave dates but no times (they are all stored at midnight)."""
        return bool(rows) and all(str(r["fill_key"]).startswith("csv:") and str(r["filled_at"])[11:19] == "00:00:00"
                                  for r in rows)

    def _show_fills(self, trade_id: int | None):
        """Lists the fills read from TradingView for this trade, to the second. When they don't add up to a closed
        trade that you closed yourself, what its orders show is only how it stood when a screenshot last saw it."""
        rows = self.db.trade_fills(trade_id) if trade_id is not None else []
        self._imported = bool(rows) and all(str(r["fill_key"]).startswith("csv:") for r in rows)
        held = sum(r["qty"] if r["side"] == "buy" else -r["qty"] for r in rows)
        unseen = bool(rows) and abs(held) > positions.EPS
        self._last_seen = fill_review.last_seen_open(self.db, trade_id) if unseen and not self.trade.is_open else None
        if not rows:
            self.fills_info.hide()
            self.exact_times.hide()
            return

        def clock(filled_at: str) -> str:
            h, m, s = map(int, filled_at[11:19].split(":"))
            return f"{h % 12 or 12}:{m:02d}:{s:02d} {'am' if h < 12 else 'pm'}"

        imported = self._imported  # from a CSV import, not the fill review
        untimed = self._untimed_import(rows)
        parts = [f"{r['side'].title()} {fmt_num(r['qty'])} @ {fmt_num(r['price'])}"
                 + ("" if untimed else f" at {clock(r['filled_at'])}") for r in rows]
        origin = "the imported file" if imported else "TradingView"
        self.fills_info.setText(f"Fills from {origin} ({rows[0]['symbol']}):  " + "   ·   ".join(parts))
        self.fills_info.show()
        if untimed:
            self.exact_times.hide()
            return
        first, last = clock(rows[0]["filled_at"]), clock(rows[-1]["filled_at"])
        self.exact_times.setText(f"Filled {first}" + (" → still open" if self.trade.is_open else
                                                      f" → {last}" if len(rows) > 1 and not unseen else ""))
        self.exact_times.setToolTip("Exact fill times from the imported file" if imported else
                                    "Exact fill times from your Orders screenshot")
        self.exact_times.show()

    def _level(self, fields, note: QLabel):
        """Keeps a tracked trade's boxes on one line when the box beside them has a note under it."""
        room = 0 if self._track is None or note.isHidden() else note.sizeHint().height() + S
        for field in fields:
            field.setContentsMargins(0, 0, 0, room)

    def _refresh_orders(self, *_):
        """The Orders section, and the flag beside each box it couldn't fill in. Both follow what you type."""
        t, track = self.trade, recovery.with_more(self._track, self._answers())
        stop, target, risk = (parse_number(w.text()) for w in (self.stop, self.target, self.risk))
        if track is not None:
            self.stop_flag.setText(flag_text([] if track.stop is None else [track.stop]))
            self.target_flag.setText(flag_text(tracking.distinct(x.price for x in track.targets)))
            self.risk_flag.setText(self._risk_flag_text(track, stop) if risk is None else "")
        self._refresh_readings()
        for flag, value, name in ((self.stop_flag, stop, recovery.STOP), (self.target_flag, target, recovery.TARGET),
                                  (self.risk_flag, risk, recovery.STOP)):   # (the risk follows the stop you accept)
            flag.setVisible(track is not None and value is None and not self.suggestions[name].suggestions)
        self._level(self.beside_risk, self.risk_flag)
        self._level(self.beside_times, self.exact_times)
        self.orders_card.setVisible(track is not None)
        if track is not None:
            self.orders.show_rows(order_rows(track, date.fromisoformat(t.trade_date), t.is_open, stop, target, risk,
                                             self._last_seen, parse_number(self.contracts.text())))

    def _risk_flag_text(self, track: tracking.Track, stop: float | None) -> str:
        """The risk isn't in the orders: it is worked out from the stop."""
        risk = fill_review.trade_risk(self.collect(), self.db.trade_fills(self.trade.id))
        if risk:
            return f"Works out at {money(risk, signed=False)}"
        if stop is None and not track.risk:
            return "Needs the stop loss"
        return flag_text([track.risk] if track.risk else [], lambda v: money(v, signed=False))

    def _checked_tag_ids(self) -> set[int]:
        return {tid for tid, b in self._tag_buttons.items() if b.isChecked()} | self._hidden_tag_ids

    # ---- state ----------------------------------------------------------------

    def load(self, trade: Trade):
        self._loading = True
        self._amount_before_be = ""  # never carry one trade's amount over to another
        self._before_partials = None
        if trade.id is None and trade.account_id is None:
            trade.account_id = self.db.sticky_account_id()  # new trades start on the last-used account
        self.trade = trade
        self._track = self.db.track(trade.id) if trade.id is not None else None
        self._readings = self.db.readings(trade.id) if trade.id is not None else []
        self._chosen, self._risk_worked_out = {}, None
        self._show_how_it_went()
        # This trade's own Outcome / override / partials state goes in FIRST. Setting the risk and prices below
        # re-runs the P/L logic, and if the form were still in the previous trade's "Outcome" mode it would blank
        # this trade's Amount box (e.g. opening a manual trade right after a Hit Take Profit one).
        self.exit_outcome.set_value(EXIT_OUTCOMES.get(trade.exit_outcome, ""))
        self.pnl_override.setChecked(trade.pnl_override)
        self.exits.set_exits(trade.exits)
        self.reload_accounts()
        self._set_account(trade.account_id)
        self.risk.setText(fmt_num(trade.risk_amount) if trade.risk_amount is not None else "")
        if trade.id is not None and trade.risk_amount is not None \
                and trade.risk_amount == self.db.written(trade.id).get(recovery.RISK):
            self._risk_worked_out = self.risk.text()
        self.date.setDate(QDate.fromString(trade.trade_date, "yyyy-MM-dd"))
        self.time.setToolTip(f"Entry time in {home_zone.label()}, e.g. 9:30 am or 2:15 pm. New trades start at the "
                             "current time — change it if you're logging later. It decides the session.")
        self.time.setText(fmt_time(trade.trade_time))
        self.exit_time.setText(fmt_time(trade.exit_time))
        self.exit_time.setPlaceholderText("" if trade.is_open else "10:45 am")  # an example would look like its exit
        # A new trade's entry time is just "now": reading a screenshot may replace it until you edit it.
        self._default_entry_time = self.time.text() if trade.id is None else None
        self.flag_btn.setChecked(trade.needs_review)
        self._on_flag(trade.needs_review)  # set the label even if the state didn't change
        self.strategy.pick(trade.strategy, trade.strategy_other)
        self._checklist = dict(trade.checklist)
        self._show_questions()
        self._editing_saved = False  # a freshly loaded trade starts without the pop-up open for editing
        self._set_symbol(trade.symbol)
        # new trades: you pick the result (and so you do to close an open one)
        self._set_outcome("" if trade.id is None or trade.is_open else trade.outcome)
        self.result_label.setText(caps("Result  ·  open" if trade.is_open else "Result"))
        self.amount.setText(f"{trade.amount:.2f}" if trade.amount else "")
        self._amount_before_be = ""  # (picking this trade's result above may have noted the previous trade's amount)
        for w, v in ((self.entry, trade.entry_price), (self.stop, trade.stop_price), (self.target, trade.target_price)):
            w.setText(fmt_num(v) if v is not None else "")
        self._refresh_take_profits_note()
        self.contracts.setText(fmt_num(trade.contracts) if trade.contracts is not None else "")
        self._show_fills(trade.id)
        self._refresh_orders()
        self._contract_auto, self._contract_source = self._work_out_contract(trade.id)
        self.contract.setText(trade.contract or self._contract_auto)
        self._refresh_contract_note()
        self.rr_manual.setChecked(trade.rr_manual)
        self._on_rr_manual(trade.rr_manual)
        if trade.rr_manual:
            self.rr.setText(fmt_num(trade.rr) if trade.rr is not None else "")
        self._refresh_rr()
        self.stars.set_value(trade.quality)
        for tid, b in self._tag_buttons.items():
            b.setChecked(tid in trade.tag_ids)
        self._hidden_tag_ids = trade.tag_ids - set(self._tag_buttons)  # archived tags stay attached
        self._show_sources()
        self.other.setText(trade.other_reason)
        self.notes.setPlainText(trade.notes)
        # outcome-based P/L
        self.exit_outcome.set_value(EXIT_OUTCOMES.get(trade.exit_outcome, ""))
        self.exit_price.setText(fmt_num(trade.exit_price) if trade.exit_price is not None else "")
        self.pnl_override.setChecked(trade.pnl_override)
        self.reduced_risk.set_value("Yes" if trade.reduced_risk else "No")
        self.rules_followed.set_value("" if trade.rules_followed is None else "Yes" if trade.rules_followed else "No")
        self.exits.set_exits(trade.exits)
        self._refresh_pnl()
        self._refresh_still_open()
        # screenshots: every image with its timeframe (the stored files are only read here)
        self._images = [{"name": im.filename, "source": None, "timeframe": im.timeframe,
                         "pixmap": QPixmap(str(SHOTS_DIR / im.filename)),
                         "read": {s.key for s in self._readings if im.filename in s.pictures},
                         "tried": self.db.picture_was_read(im.filename)} for im in trade.images]
        self._removed_images = []
        self._current_image = 0
        self._refresh_images()
        for box in self._price_boxes().values():
            self._clear_marks(box)
        for box in (self.time, self.exit_time):
            self._clear_marks(box)
        self._show_read_info("")
        self._show_time_info("")
        self._refresh_checklist_button()
        self._loading = False
        self.dirty = False
        self._refresh_header()

    def _show_how_it_went(self):
        """What its fills say of how a closed trade went, in the Partials section (fill_review.exits_of)."""
        t = self.trade
        track = self._exits_track = fill_review.exits_of(self.db, t)
        seen, self._written_ending = self._track if t.is_open else track, t.filled_ending
        self.exits.show_known(closing.known(t, seen) if seen is not None else [], t.is_open)

        def partials() -> tuple[list, str]:
            t = self.collect()
            made, why = closing.partials(t, track)
            clear = bool(self._exit_outcome_key()) and not self._pnl_is_the_fills()
            if not why:
                if clear:
                    return [], "an Outcome is picked, clear it first"
                if made:    # these are the fills' too, not typed
                    self._written_ending = closing.ending(replace(t, exits=made, exit_outcome=""))
                    self.exits.show_known(closing.known(replace(t, filled_ending=self._written_ending), track), False)
                return made, ""
            result, amount = trade_exits.result(track.pnl or 0), round(abs(track.pnl or 0), 2)
            if track.pnl is None or closing.partials(replace(t, outcome=result, amount=amount), track)[1]:
                return [], why
            steps = ["clear the Outcome"] * clear + [f"change the result to {result.title()}"] * (result != t.outcome)
            if amount and amount != t.amount:
                steps.append(f"change the amount to {fmt_num(amount)}")
            return [], f"{why}. To fill them in, {' and '.join(steps)}"

        self.exits.show_fills(trade_exits.story(track, t.contracts) if track else "",
                              tuple(p.price for p in trade_exits.parts(track)) if track else (), partials,
                              "" if track is None or t.exits or t.exit_outcome else closing.partials(t, track)[1],
                              trade_exits.plan(track) if track else [])

    def _pnl_is_the_fills(self) -> bool:
        """Whether the P/L in the form is what the trade's fills made. Then it isn't an override of yours, and nothing
        works it out again from the planned stop and target."""
        pnl = self._exits_track.pnl if self._exits_track is not None else None
        return (pnl is not None and round(abs(pnl), 2) == self.amount_value()
                and trade_exits.result(pnl) == self._outcome())

    def _on_outcome_picked(self):
        """Saying how the trade ended doesn't change what its fills made."""
        if self._pnl_is_the_fills():
            self.pnl_override.setChecked(True)
        self._refresh_pnl()

    def collect(self) -> Trade:
        return Trade(
            id=self.trade.id,
            account_id=self._account().id if self._account() else None,
            risk_amount=parse_number(self.risk.text()),
            trade_date=self.date.date().toString("yyyy-MM-dd"),
            trade_time=parse_time(self.time.text()) or "",
            exit_time=parse_time(self.exit_time.text()) or "",
            # The days it was held (an import knows them): there's no box for them, so they stay as they were, also
            # when you change the exit time. Clearing the exit time clears them (save_trade).
            exit_days=self.trade.exit_days,
            needs_review=self.flag_btn.isChecked(),
            symbol=self._symbol_text(),
            contract=self.contract.text().strip() or self._contract_auto,  # cleared: the worked-out one
            strategy=self.strategy.value()[0],
            strategy_other=self.strategy.value()[1],
            outcome=self._outcome() or "win",
            amount=self.amount_value(),
            # with partials, the exits below decide the P/L instead of the Outcome row
            exit_outcome="" if self.exits.active() else self._exit_outcome_key(),
            # kept for every trade (the fill review fills it in); only Closed Manually uses it for the P/L
            exit_price=parse_number(self.exit_price.text()),
            contracts=parse_number(self.contracts.text()),
            pnl_override=bool(self._exit_outcome_key()) and self.pnl_override.isChecked() and not self.exits.active(),
            entry_price=self._prices()[0],
            stop_price=self._prices()[1],
            target_price=self._prices()[2],
            take_profits=list(self.trade.take_profits),  # what the import found: never edited here
            is_open=self.trade.is_open,
            filled_ending=self._written_ending,
            rr=self._rr_value(),
            rr_manual=self.rr_manual.isChecked(),
            quality=self.stars.value(),
            reduced_risk=self.reduced_risk.value()[0] == "Yes",
            rules_followed={"Yes": True, "No": False}.get(self.rules_followed.value()[0]),
            exits=self.exits.exits(),
            checklist=dict(self._checklist),
            notes=self.notes.toPlainText().strip(),
            other_reason=self.other.text(),
            screenshot=self.trade.screenshot,
            tag_ids=self._checked_tag_ids() | sources.required(self.db, self.trade.id),  # Source tags always stay
            images=[TradeImage(im["name"] or "", im["timeframe"]) for im in self._images],
        )

    # ---- outcome → P/L ------------------------------------------------------------

    def _exit_outcome_key(self) -> str:
        label = self.exit_outcome.value()[0]
        return next((k for k, v in EXIT_OUTCOMES.items() if v == label), "")

    def _worked_out_pnl(self) -> tuple[float | None, str]:
        return outcome_pnl(self._exit_outcome_key(), parse_number(self.risk.text()), self._prices()[0],
                           self._prices()[1], self._rr_value(), parse_number(self.exit_price.text()))

    def _refresh_pnl(self, *_):
        """With an Outcome picked: work out the P/L, fill in the amount and set Win / Loss /
        Breakeven. 'Override' lets you type the amount (and pick the result) yourself."""
        if self.exits.ends():
            self._refresh_pnl_from_exits()
            return
        if self._before_partials is not None:   # unticked: what was there before is back
            outcome, amount = self._before_partials
            self._before_partials = None
            self._set_outcome(outcome)
            self.amount.setText(amount if outcome != "breakeven" else "")
        self.exit_outcome.setEnabled(True)
        key = self._exit_outcome_key()
        manual = key == "manual"
        self.exit_price.setEnabled(True)
        self.exit_price.setPlaceholderText("Price you closed at")
        self.exit_price.setToolTip("" if manual else "Kept with the trade; the P/L only uses it with “Closed Manually”")
        overridden = bool(key) and self.pnl_override.isChecked()
        by_fills = overridden and self._pnl_is_the_fills()
        self.pnl_override.setVisible(bool(key) and not by_fills)
        for b in (self.win_btn, self.loss_btn, self.be_btn):
            b.setEnabled(not key or overridden)
            b.setToolTip("Set automatically from the Outcome" if key and not overridden else "")
        if not key:  # no outcome: result and amount are picked by hand, as before
            if self.trade.is_open and self.amount.isReadOnly():  # worked out from an outcome or partials now taken back
                self._set_outcome("")
                self.amount.clear()
            self.amount.setReadOnly(False)
            self._mark_amount("")
            self.pnl_info.setText("Pick how the trade ended to work out the P/L automatically (optional).")
            self._refresh_still_open()
            return
        pnl, missing = self._worked_out_pnl()
        risk = parse_number(self.risk.text())
        side = direction(self._prices()[0], self._prices()[1], self.trade.opened)
        if pnl is None:
            info = f"To work out the P/L, add {missing}."
        else:
            r = f"  ·  {pnl / risk:+.2f}R" if risk else ""
            info = f"P/L {money(pnl)}{r}" + (f"  ·  {side}" if side else "")
        if by_fills:
            self.amount.setReadOnly(False)
            self._mark_amount("fills")
            self.pnl_info.setText(f"P/L from the fills{f'  ·  {side}' if side else ''}")
            return
        if overridden:
            self.amount.setReadOnly(False)
            self._mark_amount("override")
            self.pnl_info.setText(info.replace("P/L", "Worked out:", 1) + "  —  you've overridden it"
                                  if pnl is not None else "Overridden — type the amount and pick the result.")
            return
        self.amount.setReadOnly(True)
        self._mark_amount("auto")
        self.pnl_info.setText(info)
        was = self._loading
        self._loading = True  # filling in derived values isn't an edit of its own
        self.amount.setText(f"{abs(pnl):.2f}" if pnl else "")
        if pnl is not None:
            self._set_outcome("breakeven" if round(pnl, 2) == 0 else "win" if pnl > 0 else "loss")
            self.amount.setReadOnly(True)
            self.amount.setEnabled(True)
        self._loading = was

    def _refresh_still_open(self):
        """What saving will do to an open trade whose result isn't worked out."""
        asks = self.trade.is_open and not self._exit_outcome_key() and not self.exits.ends()
        closes = asks and not self._stays_open()
        if asks:
            self.pnl_info.setText(
                "Saving will close this trade. To keep it open, clear its result, amount, exit time and exit price."
                if closes else
                "Still open: no result yet. A screenshot taken after it closes fills it in, or pick the result to close it "
                "yourself.")
        name = "fieldFlag" if closes else "caption"
        if self.pnl_info.objectName() != name:
            self.pnl_info.setObjectName(name)
            repolish(self.pnl_info)

    def _refresh_pnl_from_exits(self):
        """Partials taken: the P/L is the total of every exit, and sets Win / Loss / Breakeven."""
        if self._before_partials is None and not self._loading:
            self._before_partials = self._outcome(), self.amount.text()
        self.exits.refresh()
        self.exit_outcome.setEnabled(False)
        self.exit_price.setEnabled(True)
        self.exit_price.setPlaceholderText("Average exit price")
        self.exit_price.setToolTip("Kept with the trade; with partials the P/L comes from the exits below")
        self.pnl_override.setVisible(False)
        for b in (self.win_btn, self.loss_btn, self.be_btn):
            b.setEnabled(False)
            b.setToolTip("Set from the partial exits")
        self.amount.setReadOnly(True)
        self._mark_amount("exits")
        total, risk = self.exits.total(), parse_number(self.risk.text())
        if total is None:
            self.pnl_info.setText("Using the partial exits below — add each exit's P/L to get the total.")
        else:
            r = f"  ·  {total / risk:+.2f}R" if risk else ""
            self.pnl_info.setText(f"P/L {money(total)}{r} — the total of the partial exits below"
                                  + ": to change it, change theirs" * (self._exits_track is not None))
        was = self._loading
        self._loading = True  # derived values, not an edit of their own
        self.amount.setText(f"{abs(total):.2f}" if total else "")
        if total is not None:
            self._set_outcome("breakeven" if round(total, 2) == 0 else "win" if total > 0 else "loss")
            self.amount.setReadOnly(True)
            self.amount.setEnabled(True)
        self._loading = was

    def _mark_amount(self, mode: str):
        """Label the amount box: worked out, or overridden by hand (shown in amber)."""
        text = f"Amount gained / lost ({CURRENCY})"
        self.amount_label.setText(caps(text + {"auto": "  ·  auto", "override": "  ·  overridden",
                                               "exits": "  ·  from partials",
                                               "fills": "  ·  from the fills"}.get(mode, "")))
        self.amount_label.setObjectName("overrideMark" if mode == "override" else "fieldLabel")
        repolish(self.amount_label)
        if self.amount.property("overridden") != (mode == "override"):
            self.amount.setProperty("overridden", mode == "override")
            repolish(self.amount)

    def amount_value(self) -> float:
        return abs(parse_number(self.amount.text()) or 0.0)

    def _mark_dirty(self, *_):
        if self._loading:
            return
        self.dirty = True
        self._refresh_still_open()
        self._refresh_header()
        self._refresh_chart_button()  # symbol / time / timeframe may have just changed
        self.edited.emit()

    def _refresh_header(self):
        t = self.trade
        if t.id is None:
            self.title.setText("New trade")
        else:
            d = QDate.fromString(t.trade_date, "yyyy-MM-dd").toString("dddd d MMMM yyyy")
            self.title.setText(f"{t.symbol or 'Trade'}  ·  {d}")
        # As high as it was while you type: the form below doesn't move up when this gets shorter.
        self.subtitle.setMinimumHeight(
            self.subtitle.height() if self.dirty and self.subtitle.isVisible() else 0)
        if self.dirty:
            closes = t.is_open and not self._stays_open()
            self.subtitle.setText("Unsaved changes" + "  ·  saving will close this trade" * closes)
        elif t.id is None:
            self.subtitle.setText("Fill in the details and press Save")
        else:
            risk = (f"risked {money(t.risk_amount, signed=False)} ({t.risk_pct:.2f}%)"
                    if t.risk_amount and t.risk_pct is not None else "")
            result = ("Open" if t.is_open else "Breakeven" if t.is_breakeven else
                      f"{'Win' if t.is_win else 'Loss'} {money(t.pnl)}")
            if t.r_multiple is not None:
                result += f" ({t.r_multiple:+.2f}R)"
            if t.exit_outcome:
                result += f" · {EXIT_OUTCOMES[t.exit_outcome]}" + (" · P/L overridden" if t.pnl_override and
                                                                    not self._pnl_is_the_fills() else "")
            partials = sum(x.kind == "partial" for x in t.exits)
            if partials:
                result += f" · {partials} partial{'s' * (partials != 1)}" + (" so far" if t.is_open else " + runner")
            bits = [t.account_name, result, risk, t.strategy_label,
                    f"{t.rr:.2f}R planned" if t.rr is not None else "",
                    " / ".join(t.sessions) if t.trade_time else "",
                    f"held {t.duration_label}" if t.duration_label else "", stars_text(t.quality)]
            if _style.LAB:  # design-lab looks: the result stands out from the rest of the line
                tone = "be" if t.is_open or t.is_breakeven else "win" if t.is_win else "loss"
                self.subtitle.setText(_style.meta_html([b for b in bits if b], strong=result, tone=tone))
            else:   # it can take two lines: only ever split between two of these
                self.subtitle.setText("\u00a0\u00a0·  ".join(b.replace(" ", "\u00a0") for b in bits if b))
        self.delete_btn.setEnabled(t.id is not None)
        cur = self._images[self._current_image] if self._images else None
        self.view_btn.setEnabled(cur is not None and not cur["pixmap"].isNull())
        self.remove_btn.setEnabled(cur is not None)

    def _stays_open(self) -> bool:
        """An open trade with nothing filled in about how it ended: saving keeps it open."""
        return self.trade.is_open and not (
            self._outcome() or self._exit_outcome_key() or self.exits.ends() or self.amount_value()
            or self.exit_time.text().strip() or self.exit_price.text().strip())

    def _validate(self) -> str | None:
        """Problem with the form that blocks saving, or None."""
        if not self._account():
            return "Choose which account this trade was taken on."
        stays_open = self._stays_open()
        key = self._exit_outcome_key()
        if self.exits.active():
            problem = self.exits.problem()
            if problem:
                return problem
            if not stays_open and not self.exits.ends():
                return "Fill in the runner, the trade’s final exit, to close it. Or clear its result to keep it open."
        elif key and not self.pnl_override.isChecked():
            pnl, missing = self._worked_out_pnl()
            if pnl is None:
                return (f"To work out the P/L for “{EXIT_OUTCOMES[key]}”, add {missing}.\n\n"
                        "Or tick Override (by the amount) and type the P/L yourself.")
        if not self._outcome() and not stays_open:
            return "Choose the result: Win, Loss or Breakeven." + (
                "\n\nOr clear the exit time, exit price and amount to keep this trade open."
                if self.trade.is_open else "")
        strategy, strategy_name = self.strategy.value()
        if strategy == OTHER_STRATEGY and not strategy_name:
            return "Give your “Other” strategy a name."
        if self.contract.text().strip() and not contracts.canonical(self.contract.text(), self.date.date().year()):
            return "Type the contract like MGCZ2026 or MGCZ6 — or clear it to have it worked out."
        if parse_time(self.time.text()) is None:
            return "Enter the entry time like 9:30 am or 2:15 pm — or leave it blank."
        if parse_time(self.exit_time.text()) is None:
            return "Enter the exit time like 10:45 am or 3:30 pm — or leave it blank."
        if self.exit_time.text().strip() and not self.time.text().strip():
            return "Add the entry time too, so the trade's duration and session can be worked out."
        return None

    def save(self) -> bool:
        problem = self._validate()
        if problem:
            QMessageBox.information(self, "Before saving", problem)
            return False
        if self._outcome() in ("win", "loss") and not self.amount_value() and not self.exits.active() and \
                (not self._exit_outcome_key() or self.pnl_override.isChecked()):
            answer = QMessageBox.question(
                self, "No amount",
                f"The amount is empty, so this {self._outcome()} will be saved as $0.00.\n\n"
                "Save it anyway? (Choose No to go back and add the amount, or pick Breakeven.)",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if answer != QMessageBox.Yes:
                self.amount.setFocus()
                return False
        t = self.collect()
        closing = t.is_open and not self._stays_open()
        account_changed = self.trade.id is not None and t.account_id != self.trade.account_id
        # write any new screenshots; images you removed go to backups/screenshots
        try:
            for im in self._images:
                if im["name"] is None:
                    kind, data = im["source"]
                    if kind == "file":
                        im["name"] = self.db.import_screenshot(data)
                    else:
                        if data is None:   # a picture kept only as what is shown: save that
                            data = im["pixmap"].toImage()
                        name = self.db.new_screenshot_name(".png")
                        if not data.save(str(SHOTS_DIR / name), "PNG"):
                            raise OSError("could not write PNG")
                        im["name"] = name
                    im["source"] = None
                    if im["tried"]:
                        self.db.set_picture_read(im["name"])
        except (OSError, sqlite3.Error) as e:
            QMessageBox.warning(self, "Screenshot", f"Couldn't save a screenshot:\n{e}")
            return False
        t.images = [TradeImage(im["name"], im["timeframe"]) for im in self._images]
        t.screenshot = ""  # recalculated from the images when saved
        try:
            with self.db.transaction():
                trade_id = t.id if closing else self.db.save_trade(t)
                if closing:
                    self.db.close_trade(t)
                self.db.save_readings(trade_id, [
                    replace(s, pictures=tuple(im["name"] for im in self._images if s.key in im["read"]))
                    for s in self._answers()])
                if self._risk_worked_out == self.risk.text().strip():   # not typed, so it goes on following the trade
                    written = self.db.written(trade_id) | {recovery.RISK: t.risk_amount}
                    self.db.set_written(trade_id, {name: v for name, v in written.items() if v is not None})
        except ValueError as e:  # a screenshot or an import closed it meanwhile (its result is never written over), or it
            # was deleted
            then = ": the trade is no longer in your journal." if str(e) == DELETED_MEANWHILE else \
                ", then open the trade again."
            QMessageBox.warning(self, "Not saved", f"Couldn't save: {e}.\n\nCopy anything you typed{then}")
            return False
        except sqlite3.Error as e:   # the disk is full, say
            QMessageBox.warning(self, "Not saved", f"Couldn’t save: {e}.\n\nWhat you typed is still here.")
            return False
        keep = {im.filename for im in t.images}
        for name in self._removed_images:
            if name not in keep:
                self.db.remove_screenshot(name)
        if account_changed:  # you deliberately moved a trade to another account: that one sticks
            self.db.set_sticky_account(t.account_id)
        self.load(self.db.trade(trade_id))
        self.saved.emit(trade_id)
        return True

    def delete(self):
        if self.trade.id is None:
            return
        if QMessageBox.question(self, "Delete trade", "Delete this trade and its screenshot? This can't be undone.") \
                != QMessageBox.Yes:
            return
        tid = self.trade.id
        self.db.delete_trade(tid)
        self.load(Trade())
        self.deleted.emit(tid)

    # ---- screenshot -------------------------------------------------------------

    def _shot_clicked(self):
        if self.shot.has_image():
            self.view_screenshot()
        else:
            self.browse_screenshot()

    def fill_unfilled(self, values: dict, pix: QPixmap):
        """A pasted Orders picture whose orders never filled (main.MainWindow.paste_orders_picture): the trade they were
        for goes into the form (symbol, contract, date, time, entry, stop, take profit, size), the notes say it never
        filled, and the picture is kept with it. Nothing is saved until Save trade."""
        if values.get("symbol"):
            self._set_symbol(values["symbol"])
        if values.get("date") is not None:
            self.date.setDate(QDate(values["date"].year, values["date"].month, values["date"].day))
        if values.get("time"):
            self.time.setText(fmt_time(values["time"]))
        if values.get("contract"):   # last: setting the date and time works a contract out again by itself
            self.contract.setText(values["contract"])
        for box, key in ((self.entry, "entry"), (self.stop, "stop"), (self.target, "target"),
                         (self.contracts, "contracts")):
            if values.get(key) is not None:
                box.setText(fmt_num(values[key]))
        note = values.get("note", "")
        if note and note not in self.notes.toPlainText():
            self.notes.setPlainText("\n\n".join(t for t in (self.notes.toPlainText().strip(), note) if t))
        self._images.append({"name": None, "source": ("image", pix.toImage()), "timeframe": "", "pixmap": pix, "read": set(),
                             "tried": True})
        self._current_image = len(self._images) - 1
        self._refresh_images()
        self._mark_dirty()

    def browse_screenshot(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "Add screenshots", "", IMAGE_FILTER)
        for path in paths:
            self._set_pending_file(path)

    def _add_image(self, source, pix: QPixmap):
        """Every upload, paste or drop adds another screenshot (it's saved with the trade). One that shows TradingView's
        Orders table makes the whole trade instead, as the fill review does (orders_picture, set by the main window)."""
        if self.orders_picture is not None and self.orders_picture(pix.toImage()):
            return
        self._images.append({"name": None, "source": source, "timeframe": "", "pixmap": pix, "read": set(),
                             "tried": False})
        self._current_image = len(self._images) - 1
        self._refresh_images()
        self._mark_dirty()
        self.read_prices(auto=True)  # pasted / uploaded: look for the prices that are missing
        self.read_times(auto=True)  # …and the entry / exit times

    # ---- read prices from a screenshot ------------------------------------------------

    def _price_boxes(self) -> dict[str, QLineEdit]:
        return {recovery.STOP: self.stop, recovery.ENTRY: self.entry, recovery.TARGET: self.target}

    def read_prices(self, auto: bool = False):
        """Read Stop loss / Entry / Take profit from the selected screenshot's price labels, to be suggested beside the
        boxes that are empty. auto=True (just pasted / uploaded): not when nothing is missing, and it stays quiet if
        Tesseract isn't installed."""
        if not self._images or self._images[self._current_image]["pixmap"].isNull():
            return
        if auto and all(box.text().strip() for box in self._price_boxes().values()):
            return
        im = self._images[self._current_image]
        if not price_reader.find_tesseract():
            if auto:
                self._show_read_info("Tip: install the free Tesseract OCR to read prices from "
                                     "screenshots — click “Read prices & times” for how.")
            else:
                QMessageBox.information(self, "Read prices", price_reader.INSTALL_HELP)
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            result = price_reader.read_prices(im["pixmap"].toImage())
        finally:
            QApplication.restoreOverrideCursor()
        im["tried"] = True
        if im["name"]:
            self.db.set_picture_read(im["name"])
        reading = recovery.screenshot_reading(result.values, result.unreadable, result.error)
        new, said = self._to_suggest(self.collect(), reading, image_label(im["timeframe"], self._current_image))
        self._show_read_info(said)
        self._suggest(new, im)
        if new:
            self._mark_dirty()

    def _to_suggest(self, t: Trade, reading: recovery.Reading, source: str,
                    now: Trade | None = None) -> tuple[list[recovery.Suggestion], str]:
        """What a picture shows for the prices `t` doesn't have, once it has passed the cross-check (recovery.py), and
        what to say about it. `now`: the trade as the boxes have it, when that isn't `t`."""
        fills, track = ([], None) if t.id is None else (self.db.trade_fills(t.id), fill_review.known_track(self.db, t.id))
        kept, dropped = recovery.cross_check(fill_review.trade_case(t, fills, track), reading)
        new, notes = {}, []
        nothing = not reading.values and len(set(reading.why.values())) == 1   # the whole picture: said once
        typed = {name for name in self._price_boxes() if getattr(now or t, name) is not None}
        for name in (*self._price_boxes(), recovery.MORE):
            found = [v for v in kept if v.field == name]
            label = recovery.NAMES[name]
            if found and name in typed:
                notes.append(f"{label}: kept your value (read {' / '.join(fmt_num(v.price) for v in found)})")
            if getattr(t, name, None) is not None:
                continue
            new |= {(name, v.price): recovery.Suggestion(
                name, v.price, v.qty, reading.method) for v in found}
            if not found and not nothing:
                why = [reason for v, reason in dropped if v.field == name] or [reading.why.get(name, "")]
                notes += [f"{label}: {reason}" for reason in dict.fromkeys(why) if reason]
        if nothing:
            notes.append(reading.why[recovery.STOP])
        asked = ", ".join(f"{recovery.NAMES[name]} {fmt_num(price)}" for name, price in new if name not in typed)
        parts = [f"Read from {source}: {asked}. Accept or change it beside the box"] if asked else []
        return list(new.values()), "  ·  ".join(parts + [n[0].upper() + n[1:] for n in notes])

    def _suggest(self, new: list[recovery.Suggestion], im: dict):
        """Puts what a picture showed beside the empty boxes. It is asked again, whatever you answered before."""
        self._readings = recovery.asked_again(self._readings, new)
        im["read"] |= {s.key for s in new}
        self._refresh_orders()

    def _answer(self, what: str, s: recovery.Suggestion):
        """Accept, Edit or Dismiss under a price box. The first two fill in the box. Saved when you press Save."""
        if what in ("Dismiss", "Remove") or s.field == recovery.MORE:
            answered = replace(s, answer=recovery.CONFIRMED if what == "Accept" else recovery.DISMISSED)
            if what == "Edit":   # it has no box to change it in
                text, ok = QInputDialog.getText(self, "Another take profit", "Price:", text=fmt_num(s.price))
                price = parse_number(text)
                if not ok or not price:
                    return
                answered = replace(s, price=price, answer=recovery.YOURS)
            self._readings = [answered if one == s else one for one in self._readings
                              if one == s or one.key != answered.key]
            self._mark_dirty()
            self._refresh_orders()
            return
        if s.field == recovery.TARGET:
            rest = recovery.beside(self._readings, s, parse_number(self.contracts.text()))
            for im in self._images:
                im["read"] |= {new.key for old, new in zip(self._readings, rest) if old.key in im["read"]}
            self._readings = rest
        box = self._price_boxes()[s.field]
        self._clear_marks(box)
        self._chosen[s.field] = s.price
        if s.field == recovery.STOP and not self.risk.text().strip():
            self._risk_worked_out = ""
        box.setText(fmt_num(s.price))  # RR, risk and P/L follow from this
        self._mark_dirty()
        if what == "Edit":
            box.setFocus()
            box.selectAll()

    def _answers(self) -> list[recovery.Suggestion]:
        """What was read from the screenshots, with what the boxes say of it now."""
        out, boxes = [], self._price_boxes()
        for s in self._readings:
            value = parse_number(boxes[s.field].text()) if s.field in boxes else None
            chosen = self._chosen.get(s.field)
            if s.answer == recovery.PENDING and value is not None:
                taken = chosen is not None and tracking.same(chosen, s.price) and tracking.same(value, s.price)
                s = replace(s, answer=recovery.CONFIRMED if taken else recovery.YOURS)
            out.append(s)
        return out

    def _refresh_readings(self):
        """Under each price box: where its value came from, or what is suggested for it."""
        readings, boxes = self._answers(), self._price_boxes()
        for name, label in self.price_sources.items():
            value = parse_number(boxes[name].text())
            self.suggestions[name].show_suggestions(
                [s for s in readings if s.field == name and s.answer == recovery.PENDING]
                + [s for s in readings if name == recovery.TARGET and s.field == recovery.MORE
                   and s.answer != recovery.DISMISSED])
            label.setText(recovery.source(name, value, self._track, readings, self._imported))
            label.setVisible(bool(label.text()))

    def _follow_risk(self, *_):
        """A risk that was worked out, not typed, follows the symbol, the entry, the stop and the contracts, until you
        type one."""
        if self._loading or self._risk_worked_out is None:
            return
        if self.risk.text().strip() != self._risk_worked_out:
            self._risk_worked_out = None
            return
        fills = self.db.trade_fills(self.trade.id) if self.trade.id is not None else []
        risk = fill_review.trade_risk(self.collect(), fills)
        self._risk_worked_out = "" if risk is None else fmt_num(risk)
        self.risk.setText(self._risk_worked_out)

    def _clear_marks(self, box: QLineEdit):
        """You've checked or typed it: the marks of a value read from a picture (or left blank by one) go."""
        if box.property("autofilled") or box.property("unread"):  # (unread: left blank by the review's picture)
            box.setProperty("autofilled", False)
            box.setProperty("unread", False)
            repolish(box)
            box.setToolTip("")

    def _show_read_info(self, text: str):
        self.read_info.setText(text)
        self.read_info.setVisible(bool(text))

    # ---- read entry / exit times from a screenshot -------------------------------------
    # The trade arrows (blue ↑ buy, red ↓ sell) mark the entry and exit; the time comes from the
    # Candle Times label under each one. A time that can't be read clearly is left blank and flagged.

    def read_times(self, auto: bool = False):
        """auto=True (just pasted / uploaded): fill only empty times (a new trade's untouched "now" entry time
        counts as empty) and say nothing if the screenshot has no trade arrows. The button fills both."""
        if not self._images or self._images[self._current_image]["pixmap"].isNull():
            return
        fills = (self.db.trade_fills(self.trade.id)
                 if self.trade.id is not None else [])
        if fills and not self._untimed_import(fills):
            if not auto:  # exact times from the fills (to the second) beat any screenshot reading
                origin = ("the file it was imported from" if all(str(r["fill_key"]).startswith("csv:") for r in fills)
                          else "the fills read from your Orders screenshot")
                self._show_time_info(f"Times not read: this trade's times come from {origin}.")
            return
        if not price_reader.find_tesseract():
            if not auto:
                self._show_time_info("Reading times needs Tesseract too — see “Read prices & times”.")
            return
        im = self._images[self._current_image]
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            result = time_reader.read_times(im["pixmap"].toImage(),
                                             direction(parse_number(self.entry.text()), parse_number(self.stop.text())))
        finally:
            QApplication.restoreOverrideCursor()
        source = image_label(im["timeframe"], self._current_image)
        if result.error:
            if not auto or result.error == price_reader.TESSERACT_MISSING:
                self._show_time_info(f"Times ({source}): {result.error}")
            return
        parts, unread = [], []
        for name, box, read in (("Entry", self.time, result.entry), ("Exit", self.exit_time, result.exit)):
            untouched_default = box is self.time and self._default_entry_time is not None \
                and box.text() == self._default_entry_time
            empty = not box.text().strip() or untouched_default
            if auto and not empty:
                if read.value:
                    parts.append(f"{name.lower()}: kept your time (read {fmt_time(read.value)})")
                continue
            if read.value:
                self._fill_time(box, read.value)
                parts.append(f"{name} {fmt_time(read.value)}")
            else:
                if untouched_default:
                    box.clear()  # "now" isn't a reading: leave it blank rather than look filled in
                    self._default_entry_time = None
                if not box.text().strip():  # a time you typed is never cleared or outlined
                    self._flag_time(box, f"{name} time couldn't be read: {read.why}")
                    unread.append(f"{name.lower()} time left blank: {read.why}")
                else:
                    unread.append(f"{name.lower()}: kept your time (couldn't read the label: {read.why})")
        text = (f"Times from {source}: " + ", ".join(parts)) if parts else f"Times ({source})"
        if unread:
            text += "  ·  " + "  ·  ".join(f[0].upper() + f[1:] for f in unread)
        if result.note:
            text += f"  ·  {result.note}"
        if any(p[:1].isupper() for p in parts):
            text += "  —  candle open times; check the highlighted boxes."
        self._show_time_info(text)

    def _fill_time(self, box: QLineEdit, hhmm: str):
        box.setText(fmt_time(hhmm))  # session and duration update from this as usual
        box.setProperty("unread", False)
        box.setProperty("autofilled", True)
        repolish(box)
        box.setToolTip("Filled in from the time label under the trade arrow — please check it")
        if box is self.time:
            self._default_entry_time = None
        self._mark_dirty()

    def _flag_time(self, box: QLineEdit, why: str):
        """Amber outline on a time that couldn't be read, until you type one in."""
        box.setProperty("autofilled", False)
        box.setProperty("unread", True)
        repolish(box)
        box.setToolTip(why + " — type it in.")

    def _show_time_info(self, text: str):
        self.time_info.setText(text)
        self.time_info.setVisible(bool(text))

    def _set_pending_file(self, path: str):
        pix = QPixmap(path)
        if pix.isNull():
            QMessageBox.warning(self, "Screenshot", "That file couldn't be opened as an image.")
            return
        self._add_image(("file", path), pix)

    def add_pasted_image(self, img):
        self._add_image(("image", img), QPixmap.fromImage(img))

    def paste_screenshot(self):
        clipboard = QApplication.clipboard()
        mime = clipboard.mimeData()
        if mime.hasImage():
            img = clipboard.image()
            if not img.isNull():
                self.add_pasted_image(img)
                return
        for url in mime.urls():
            if url.isLocalFile() and Path(url.toLocalFile()).suffix.lower() in IMAGE_EXTS:
                self._set_pending_file(url.toLocalFile())
                return
        QMessageBox.information(self, "Paste", "There's no image on the clipboard.\n"
                                "Tip: Win+Shift+S captures part of the screen to the clipboard.")

    def remove_screenshot(self):
        if not self._images:
            return
        im = self._images.pop(self._current_image)
        if im["name"]:
            self._removed_images.append(im["name"])
        self._current_image = max(0, min(self._current_image, len(self._images) - 1))
        # What only that picture showed, and you haven't taken over, isn't asked any more.
        gone = im["read"].difference(*(other["read"] for other in self._images))
        self._readings = [s for s, now in zip(self._readings, self._answers()) if now.answer or s.key not in gone]
        self._show_read_info("")
        self._refresh_orders()
        self._refresh_images()
        self._mark_dirty()

    def _select_image(self, i: int):
        self._current_image = i
        self._refresh_images()

    def _refresh_images(self):
        """Show the selected screenshot, its timeframe, and a labelled tab for each one."""
        ims = self._images
        cur = ims[self._current_image] if ims else None
        self.image_tabs.set_items([(image_label(im["timeframe"], i), im["pixmap"]) for i, im in enumerate(ims)],
                                  self._current_image)
        self.shot.set_pixmap(cur["pixmap"] if cur else None)
        self.timeframe_field.setVisible(cur is not None)
        if cur is not None:
            labels = self.db.timeframes()
            tf = cur["timeframe"]
            self.timeframe.set_value(tf if tf in labels else (OTHER_TIMEFRAME if tf else ""), "" if tf in labels else tf)
        self.view_btn.setEnabled(cur is not None and not cur["pixmap"].isNull())
        self.remove_btn.setEnabled(cur is not None)
        self._refresh_chart_button()  # the chart timeframe follows the selected screenshot

    def _timeframe_changed(self):
        if not self._images:
            return
        choice, other = self.timeframe.value()
        self._images[self._current_image]["timeframe"] = other if choice == OTHER_TIMEFRAME else choice
        i = self._current_image
        self.image_tabs.set_items([(image_label(im["timeframe"], k), im["pixmap"])
                                   for k, im in enumerate(self._images)], i)
        self._mark_dirty()

    def _edit_timeframes(self):
        from tag_manager import TimeframeManager
        TimeframeManager(self.db, self).exec()
        self.reload_timeframes()

    def reload_timeframes(self):
        was, self._loading = self._loading, True
        self.timeframe.set_options(self.db.timeframes())
        self._refresh_images()
        self._loading = was

    def view_screenshot(self):
        if not self._images or self._images[self._current_image]["pixmap"].isNull():
            return
        im = self._images[self._current_image]
        path = str(SHOTS_DIR / im["name"]) if im["name"] else ""
        title = f"{self.title.text()}  ·  {image_label(im['timeframe'], self._current_image)}"
        ImageViewer(im["pixmap"], title, path, self).exec()


TODO_SHOWN = 100  # the "imported, to finish" list shows this many at a time (a row is a widget: hundreds are slow)


class EntryRow(QWidget):
    def __init__(self, t: Trade, tags: dict, parent=None, with_month: bool = False):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(M, 10, M, 10)
        lay.setSpacing(M)
        col = QVBoxLayout()
        col.setSpacing(3)
        d = QDate.fromString(t.trade_date, "yyyy-MM-dd")
        # with_month: a list that runs across months (imported trades still to finish) shows the whole date
        title = [d.toString("d MMM yyyy" if with_month else "ddd d"), fmt_time(t.trade_time), t.symbol or "—"]
        title_row = QHBoxLayout()
        title_row.setSpacing(6)
        if t.needs_review:
            flag = QLabel("⚑", objectName="flagMark")
            flag.setToolTip("Needs review")
            title_row.addWidget(flag)
        # long names end in "…" and give way, so the P/L on the right is never pushed out of view
        # if the full name won't fit: the ticker, with tighter spacing; and if that is still too long, without the weekday
        short = short_symbol(t.symbol) or "—"
        compact = [" · ".join(b for b in (title[0], title[1], short) if b),
                   " · ".join(b for b in (d.toString("d MMM" if with_month else "d"), title[1], short) if b)]
        title_row.addWidget(ElidedLabel("  ·  ".join(b for b in title if b), compact=compact, objectName="rowTitle"), 1)
        col.addLayout(title_row)
        names = [tag.name for tid, tag in tags.items() if tid in t.tag_ids]
        sub = "   ".join(b for b in (t.account_name, t.strategy_label, stars_text(t.quality), ", ".join(names)) if b)
        col.addWidget(ElidedLabel(sub, objectName="caption"))
        lay.addLayout(col, 1)
        if t.is_open:
            pnl = QLabel("Open", objectName="pnlOpen")
        else:
            pnl = QLabel("BE" if t.is_breakeven else money(t.pnl) + (" ✎" if t.pnl_typed else ""),
                         objectName="muted" if t.is_breakeven else "pnlPos" if t.is_win else "pnlNeg")
        if t.pnl_typed:
            pnl.setToolTip("P/L typed by hand (overridden)")
        lay.addWidget(pnl)


class JournalView(QWidget):
    tradesChanged = Signal()
    importRequested = Signal(str)  # "tradovate" / "deepcharts" / "generic" / ORDERS_SHOT: the main window runs it
    backRequested = Signal()       # "Back to …": the main window goes back to the tab the trade was opened from

    def __init__(self, db: Database, parent=None):
        super().__init__(parent)
        self.db = db
        self._years: list[int] = []
        self._updating = False

        root = QVBoxLayout(self)
        root.setContentsMargins(XL, L, XL, XL - 6)
        root.setSpacing(S)

        year_row = QHBoxLayout()
        # Only there after a trade was opened from another tab (an Assistant answer, the calendar, the gallery).
        self.back_btn = QPushButton(objectName="backButton", cursor=Qt.PointingHandCursor, visible=False)
        self.back_btn.clicked.connect(self.backRequested)
        year_row.addWidget(self.back_btn)
        self.year_bar = QTabBar(objectName="years", expanding=False, drawBase=False)
        self.year_bar.currentChanged.connect(self._on_year)
        self.year_bar.tabBarClicked.connect(self._tab_clicked)
        year_row.addWidget(self.year_bar)
        year_row.addStretch()
        # Import: the plain (secondary) button, so "+ New trade" stays the main action.
        self.import_btn = QPushButton("Import")
        self.import_btn.setIcon(QIcon(_style.asset("chevron")))
        self.import_btn.setLayoutDirection(Qt.RightToLeft)  # the little arrow sits after the word
        self.import_menu = QMenu(self.import_btn)
        self.import_menu.setLayoutDirection(Qt.LeftToRight)
        for key, label in trade_import.SOURCES.items():
            self.import_menu.addAction(label, lambda key=key: self.importRequested.emit(key))
        self.import_menu.addSeparator()
        self.import_menu.addAction("Orders screenshot…", lambda: self.importRequested.emit(ORDERS_SHOT))
        self.import_btn.setToolTip("Import trades from a CSV file or an Orders screenshot (Ctrl+I)")
        self.import_btn.clicked.connect(self.show_import_menu)
        year_row.addWidget(self.import_btn)
        new_btn = QPushButton("+  New trade", objectName="primary")
        new_btn.setToolTip("Ctrl+N")
        new_btn.clicked.connect(self.new_trade)
        year_row.addWidget(new_btn)
        root.addLayout(year_row)

        self.month_bar = QTabBar(objectName="months", expanding=False, drawBase=False)
        for m in MONTHS:
            self.month_bar.addTab(m)
        self.month_bar.currentChanged.connect(self._on_month)
        self.month_bar.tabBarClicked.connect(self._tab_clicked)
        root.addWidget(self.month_bar)
        root.addSpacing(L)

        splitter = self.splitter = QSplitter(Qt.Horizontal)
        splitter.setHandleWidth(XL)
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        ll.setSpacing(M)
        heading = QVBoxLayout()
        heading.setSpacing(2)
        self.month_title = QLabel(objectName="h2")
        self.month_summary = QLabel(objectName="muted")
        heading.addWidget(self.month_title)
        heading.addWidget(self.month_summary)
        # Only there once something has been imported and still lacks a stop loss or risk; ticking it lists those
        # trades from every month, so they can be finished one after another.
        self.todo = QCheckBox(objectName="inline")
        self.todo.setToolTip("Show only imported trades that still have no stop loss or no risk, from every month")
        self.todo.hide()
        self.todo.toggled.connect(lambda _on: self._load_list())
        heading.addWidget(self.todo)
        ll.addLayout(heading)
        list_card = Card(padding=6)
        list_lay = QVBoxLayout(list_card)
        self.list = QListWidget()
        self.list.setWordWrap(True)  # makes Qt fit the rows again when the list gets narrower, so no result is cut off
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        if _style.LAB:  # design-lab looks: rows follow the list's width, so the P/L never slips out
            _style.follow_width(self.list)
        self.list.currentItemChanged.connect(self._on_select)
        list_lay.addWidget(self.list)
        self.list_empty = QLabel(objectName="listEmpty", alignment=Qt.AlignHCenter | Qt.AlignTop)
        self.list_empty.setWordWrap(True)
        self.list_empty.hide()
        list_lay.addWidget(self.list_empty, 1)
        ll.addWidget(list_card, 1)
        left.setMinimumWidth(240)
        splitter.addWidget(left)

        self.editor = TradeEditor(db)
        self.editor.saved.connect(lambda _id: QTimer.singleShot(0, self._sync_to_editor))
        self.editor.deleted.connect(lambda _id: QTimer.singleShot(0, self._sync_to_editor))
        self.editor.flagChanged.connect(lambda _id: QTimer.singleShot(0, self._load_list))
        splitter.addWidget(self.editor)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([340, 1000])
        root.addWidget(splitter, 1)

        for keys, fn in ((QKeySequence.Save, self.editor.save), (QKeySequence.Paste, self.editor.paste_screenshot),
                         (QKeySequence.New, self.new_trade), ("Ctrl+I", self.show_import_menu)):
            sc = QShortcut(QKeySequence(keys), self)
            sc.setContext(Qt.WidgetWithChildrenShortcut)
            sc.activated.connect(fn)
        # Ctrl+V with the cursor in Notes, a price or a time box: a screenshot on the clipboard is still added.
        self._image_paste = ImagePasteFilter(self.editor, self.editor.paste_screenshot)

        today = home_zone.today()
        self.show_month(today.year, today.month)
        self.editor._refresh_chart_button()

    # ---- navigation ------------------------------------------------------------

    def current_year(self) -> int:
        i = self.year_bar.currentIndex()
        return self._years[i] if 0 <= i < len(self._years) else home_zone.today().year

    def current_month(self) -> int:
        return self.month_bar.currentIndex() + 1

    def show_month(self, year: int, month: int, select_id: int | None = None):
        today = home_zone.today()
        self._updating = True
        self._years = sorted(self.db.years(open_too=True) | {today.year, year})
        while self.year_bar.count():
            self.year_bar.removeTab(0)
        for y in self._years:
            self.year_bar.addTab(str(y))
        self.year_bar.setCurrentIndex(self._years.index(year))
        self.month_bar.setCurrentIndex(month - 1)
        self._updating = False
        self._refresh_months()
        self._load_list(select_id)

    def _on_year(self, _i):
        if not self._updating:
            self._leave_todo()
            self._refresh_months()
            self._load_list()

    def _on_month(self, _i):
        if not self._updating:
            self._leave_todo()
            self._load_list()

    def _leave_todo(self) -> bool:
        """Clicking a year or month goes back to that month's list. True if the "to finish" list was showing."""
        if not self.todo.isChecked():
            return False
        self.todo.blockSignals(True)
        self.todo.setChecked(False)
        self.todo.blockSignals(False)
        return True

    def _tab_clicked(self, _index):
        """A click on the year or month that is already selected (no "changed" signal comes for that one)."""
        if not self._updating and self._leave_todo():
            self._load_list()

    def _todo_fits(self, trade) -> bool:
        """Whether this trade belongs on the "to finish" list (an imported one, finished or not)."""
        tag_id = trade_import.import_tag_id(self.db)
        return tag_id is not None and tag_id in trade.tag_ids

    def show_import_menu(self):
        self.import_menu.exec(self.import_btn.mapToGlobal(self.import_btn.rect().bottomLeft()))

    def _refresh_months(self):
        counts = self.db.month_counts(self.current_year())
        for i, m in enumerate(MONTHS):
            n = counts.get(i + 1)
            self.month_bar.setTabText(i, f"{m}  {n}" if n else m)

    def _load_list(self, select_id: int | None = None):
        select_id = select_id if select_id is not None else self.editor.trade.id
        y, m = self.current_year(), self.current_month()
        unfinished = trade_import.unfinished_count(self.db)
        if not unfinished and self.todo.isChecked():  # the last one was finished: back to the month
            self.todo.blockSignals(True)
            self.todo.setChecked(False)
            self.todo.blockSignals(False)
        self.todo.setText(f"{trade_import.TODO_LABEL}  ({unfinished})")
        self.todo.setVisible(bool(unfinished))
        todo = self.todo.isChecked()
        trades = trade_import.unfinished(self.db)[:TODO_SHOWN] if todo else self.db.trades_in_month(y, m)
        tags = self.db.tags_by_id()
        self.list.blockSignals(True)
        self.list.clear()
        for t in trades:
            item = QListWidgetItem()
            item.setData(Qt.UserRole, t.id)
            row = EntryRow(t, tags, with_month=todo)
            item.setSizeHint(row.sizeHint())
            self.list.addItem(item)
            self.list.setItemWidget(item, row)
            if t.id == select_id:
                self.list.setCurrentItem(item)
        self.list.blockSignals(False)
        self.list.setVisible(bool(trades))  # an empty month says so, rather than showing a blank panel
        self.list_empty.setVisible(not trades)
        self.list_empty.setText(
            "No trades this month.\nPress “+ New trade” to log one." if self.db.years(open_too=True) else
            "Your journal is empty.\n\nFill in the form beside this and press Save trade, or press Import to bring in "
            "trades from your broker.\n\nYour trades are kept on this PC. Stats, Calendar and Gallery fill up as you log "
            "them.")

        self.month_title.setText("Imported trades to finish" if todo else f"{MONTH_NAMES[m - 1]} {y}")
        if todo:
            self.month_summary.setText(f"{len(trades)} trade{'s' * (len(trades) != 1)}  ·  every month"
                                       if unfinished <= TODO_SHOWN else
                                       f"the newest {TODO_SHOWN} of {unfinished}  ·  every month")
        elif trades:
            still_open = sum(t.is_open for t in trades)  # listed, but no part of the month's results
            trades = [t for t in trades if not t.is_open]
            wins = sum(t.is_win for t in trades)
            decided = wins + sum(t.is_loss for t in trades)  # breakeven left out, as on Stats
            net = sum(t.pnl for t in trades)
            rate = f"{wins / decided:.0%} win rate" if decided else "no wins or losses"
            self.month_summary.setText(
                f"{len(trades)} trade{'s' * (len(trades) != 1)}  ·  {rate}  ·  {money(net)}"
                + (f"  ·  {still_open} open" if still_open else "")
            )
        else:
            self.month_summary.setText("No trades logged this month")

    def _on_select(self, current, _previous):
        if current is None:
            return
        tid = current.data(Qt.UserRole)
        if tid == self.editor.trade.id:
            return
        previous_id = self.editor.trade.id
        if not self.confirm_leave():
            QTimer.singleShot(0, lambda: select_by_id(self.list, previous_id))
            return
        trade = self.db.trade(tid)
        if trade:
            self.editor.load(trade)

    def _sync_to_editor(self):
        """After a save/delete: jump to the editor's trade (or just refresh)."""
        t = self.editor.trade
        if not self._todo_fits(t):
            self._leave_todo()  # a trade typed by hand was saved: show it in its month
        if t.id is not None:
            self.show_month(t.year, t.month, t.id)
        else:
            self.show_month(self.current_year(), self.current_month())
        self.tradesChanged.emit()

    def show_back(self, where: str):
        """Shows "Back to <where>", for a trade opened from that tab."""
        self.back_btn.setText(f"←  Back to {where}")
        self.back_btn.setToolTip(f"Go back to {where}, as you left it")
        self.back_btn.show()

    def hide_back(self):
        self.back_btn.hide()

    def open_trade(self, trade_id: int):
        if trade_id == self.editor.trade.id and self.editor.dirty:
            # Already open with unsaved edits (e.g. "Open entry" on the Review tab for the trade you're in the
            # middle of editing): just show it. Reloading it from the saved copy would throw your typing away.
            t = self.editor.trade
            self.show_month(t.year, t.month, t.id)
            return
        if trade_id != self.editor.trade.id and not self.confirm_leave():
            return
        trade = self.db.trade(trade_id)
        if trade:
            if not self._todo_fits(trade):
                self._leave_todo()  # opened from Review, the calendar or the fill review: show it in its month
            self.editor.load(trade)
            self.show_month(trade.year, trade.month, trade.id)

    def new_trade(self):
        if not self.confirm_leave():
            return
        self.editor.load(Trade())
        self.list.setCurrentItem(None)
        self.editor.symbol.setFocus()

    def confirm_leave(self) -> bool:
        """Ask about unsaved edits. Returns False if the user cancels."""
        if not self.editor.dirty:
            return True
        choice = QMessageBox.question(
            self, "Unsaved changes", "Save changes to the current trade first?",
            QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel, QMessageBox.Save,
        )
        if choice == QMessageBox.Save:
            return self.editor.save()
        if choice == QMessageBox.Discard:
            self.editor.load(self.db.trade(self.editor.trade.id) or Trade())
            return True
        return False

    def review_flag_cleared(self, trade_id: int):
        """A trade was marked reviewed elsewhere (Review tab): reflect it here without touching other edits."""
        ed = self.editor
        if ed.trade.id == trade_id:
            was_loading, ed._loading = ed._loading, True
            ed.flag_btn.setChecked(False)
            ed._on_flag(False)
            ed._loading = was_loading
            ed.trade.needs_review = False
        self._load_list()

    def fills_applied(self, trade_ids: set[int]):
        """The fill review changed these trades: show the new values (the dialog never touches a trade with unsaved
        edits, so reloading the open one loses nothing)."""
        ed = self.editor
        if ed.trade.id in trade_ids and not ed.dirty:
            trade = self.db.trade(ed.trade.id)
            if trade:
                ed.load(trade)
        self._refresh_months()
        self._load_list()
        self.tradesChanged.emit()

    def flag_blank_prices(self, blank: dict[int, dict[str, str]]):
        """The review had no clear take profit / stop loss for these trades: if one of them is open
        (with nothing unsaved), outline the empty boxes in amber with the reason, like an unreadable screenshot time."""
        ed = self.editor
        boxes = {"target_price": ed.target, "stop_price": ed.stop}
        for field, why in blank.get(ed.trade.id, {}).items():
            box = boxes.get(field)
            if box is not None and not box.text().strip() and not ed.dirty:
                ed._flag_time(box, f"Review: {why}")

    def reload_tags(self):
        self.editor.rebuild_tags()
        self.editor.reload_symbols()
        self.editor.reload_strategies()
        self.editor.reload_accounts()
        self.editor._set_account(self.editor._account().id if self.editor._account() else self.editor.trade.account_id)
        self._load_list()
