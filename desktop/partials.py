"""Partials on the trade form: several exits per trade (partials) plus the runner's final exit.

Each exit has a price, a size (contracts) and a P/L. Leave the P/L blank and it's worked out
from the price and its share of the position: risk × share × (exit − entry) ÷ (entry − stop),
so it needs Risk ($), Entry and Stop loss filled in and every exit's size. Or type the P/L.
The trade's total P/L (and so its R) is the sum of every exit.

A trade whose fills are known (the fill review, an import) has a line on how it went, and a button that fills empty partials
in from those fills. When it had several take profits, they are listed above as its plan: price, contracts, hit or not.
"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget,
)

from config import EXIT_OUTCOMES, exit_pnl, fmt_num, money, parse_number
from db import TradeExit
from style import M, S, XS, caps
from widgets import ChoiceRow, NumberValidator, chip

COLUMNS = tuple(caps(c) for c in ("", "Exit price", "Contracts", "P/L ($) — blank = worked out", ""))


class _ExitRow:
    """The three boxes of one exit."""

    def __init__(self, panel: "ExitsPanel", label: str, removable: bool):
        self.label = QLabel(label, objectName="rowTitle")
        self.price = QLineEdit(placeholderText="Price")
        self.size = QLineEdit(placeholderText="Contracts")
        self.pnl = QLineEdit()
        self.price.setValidator(NumberValidator(0, 1e12, 8, self.price))
        self.size.setValidator(NumberValidator(0, 1e12, 8, self.size))
        self.pnl.setValidator(NumberValidator(-1e12, 1e12, 8, self.pnl))
        self.pnl.setToolTip("Leave blank to work it out from the price and contracts, or type the P/L (− for a loss)")
        for box in (self.price, self.size, self.pnl):
            box.textChanged.connect(lambda *_: panel.changed.emit())
        self.remove = QPushButton("Remove", objectName="link") if removable else None
        self.computed: float | None = None
        # What its fill says: hidden for an exit that was typed.
        self.known = QWidget()
        line = QHBoxLayout(self.known)
        line.setContentsMargins(0, 0, 0, XS)
        line.setSpacing(S)
        self.said, self.source = QLabel(objectName="caption"), chip("")
        line.addWidget(self.said)
        line.addWidget(self.source)
        line.addStretch()
        self.known.hide()

    def show_known(self, one, risk: float | None):
        """`one`: a closing.Known, or None."""
        self.known.setVisible(one is not None)
        if one is None:
            return
        pnl = self.value()
        self.said.setText(one.words + (f"  ·  {pnl / risk:+.2f}R" if risk and pnl is not None else ""))
        self.source.setText(one.source)
        self.source.setToolTip(f"{one.source} from your fills. It goes when you change this exit.")
        self.source.setVisible(bool(one.source) and pnl == one.pnl)

    def widgets(self):
        return [self.label, self.price, self.size, self.pnl] + ([self.remove] if self.remove else [])

    def value(self) -> float | None:
        typed = parse_number(self.pnl.text())
        return typed if typed is not None else self.computed


class ExitsPanel(QWidget):
    """'Took partials' switch, partial exit rows and the runner. `context()` returns
    (risk, entry, stop, target) from the trade form."""

    changed = Signal()

    def __init__(self, context, parent=None):
        super().__init__(parent)
        self._context = context
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(M)
        # The take profits the trade had, when there were several (show_fills). A plan, not exits: "Took partials" is
        # only ticked for contracts that really were closed in parts.
        self.plan = QWidget()
        self.plan.setVisible(False)
        self._plan_grid = QGridLayout(self.plan)
        self._plan_grid.setContentsMargins(0, 0, 0, 0)
        self._plan_grid.setHorizontalSpacing(M)
        self._plan_grid.setVerticalSpacing(XS)
        lay.addWidget(self.plan)
        self.toggle = QCheckBox("Took partials (closed the trade in parts)")
        self.toggle.setObjectName("inline")
        self.toggle.toggled.connect(self._on_toggle)
        lay.addWidget(self.toggle)
        # Both are hidden unless the trade's fills say something (show_fills).
        self.story = QLabel(objectName="caption")
        self.story.setWordWrap(True)
        self.story.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lay.addWidget(self.story)
        self.fill_btn = QPushButton("Fill in from fills", objectName="link")
        self.fill_btn.setToolTip("Fills in each exit as it really happened. Nothing is saved until you press Save.")
        self.fill_btn.clicked.connect(self._fill_in)
        lay.addWidget(self.fill_btn, 0, Qt.AlignLeft)
        self._from_fills = lambda: ([], "")
        self._said, self._fill_prices, self._refused = "", (), ""

        self.body = QWidget()
        body = QVBoxLayout(self.body)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(M)
        self.grid = QGridLayout()
        self.grid.setHorizontalSpacing(M)
        self.grid.setVerticalSpacing(S)
        for c, head in enumerate(COLUMNS):
            self.grid.addWidget(QLabel(head, objectName="fieldLabel"), 0, c)
        for c in (1, 2, 3):
            self.grid.setColumnStretch(c, 1)
        body.addLayout(self.grid)
        # partial rows go in grid rows 1…; then (rows far below, so they stay last) the add
        # button, the runner's result and the runner's own row, all in the same columns
        add_row = QHBoxLayout()
        self.add_btn = QPushButton("+  Add partial")
        self.add_btn.clicked.connect(lambda: (self._add_partial(), self.changed.emit()))
        add_row.addWidget(self.add_btn)
        add_row.addStretch()
        self.grid.addLayout(add_row, 900, 0, 1, len(COLUMNS))
        runner_head = QLabel(caps("Runner — final exit"), objectName="fieldLabel")
        runner_head.setContentsMargins(0, XS, 0, 0)
        self.grid.addWidget(runner_head, 901, 0, 1, len(COLUMNS))
        self.result = ChoiceRow(None)
        self.result.set_options(list(EXIT_OUTCOMES.values()))
        self.result.changed.connect(self._on_result)
        self.grid.addWidget(self.result, 902, 0, 1, len(COLUMNS))
        self.runner = _ExitRow(self, "Runner", removable=False)
        for c, w in enumerate(self.runner.widgets()):
            self.grid.addWidget(w, 903, c)
        self.summary = QLabel(objectName="caption")
        self.summary.setWordWrap(True)
        body.addWidget(self.summary)
        lay.addWidget(self.body)
        self.body.hide()
        self.grid.addWidget(self.runner.known, 904, 1, 1, len(COLUMNS) - 1)
        self._partials: list[_ExitRow] = []
        self._known: list = []          # closing.Known, one for each exit in the fills
        self._is_open = False           # the trade is: it has no final exit yet
        self._ending_optional = False   # its fills don't say how the runner ended, so you needn't either
        self._real_price = False   # the runner was saved with the price it really closed at, not the level itself
        self.changed.connect(self.refresh)

    # ---- rows ------------------------------------------------------------------------

    def _add_partial(self, x: TradeExit | None = None):
        row = _ExitRow(self, "", removable=True)
        row.remove.clicked.connect(lambda _=False, r=row: self._remove(r))
        self._partials.append(row)
        if x is not None:
            row.price.setText(fmt_num(x.price) if x.price is not None else "")
            row.size.setText(fmt_num(x.size) if x.size is not None else "")
            row.pnl.setText(fmt_num(x.pnl) if x.pnl_typed else "")
        self._relayout()

    def _remove(self, row: _ExitRow):
        self._partials.remove(row)
        for w in row.widgets() + [row.known]:
            self.grid.removeWidget(w)
            w.hide()
            w.deleteLater()
        self._relayout()
        self.changed.emit()

    def _relayout(self):
        for i, row in enumerate(self._partials, start=1):
            row.label.setText(f"Partial {i}")
            for c, w in enumerate(row.widgets()):
                self.grid.addWidget(w, 2 * i - 1, c)
            self.grid.addWidget(row.known, 2 * i, 1, 1, len(COLUMNS) - 1)

    def _clear(self):
        for row in list(self._partials):
            for w in row.widgets() + [row.known]:
                self.grid.removeWidget(w)
                w.hide()
                w.deleteLater()
        self._partials = []

    def _on_toggle(self, on: bool):
        self.body.setVisible(on)
        if on and not self._partials:
            self._add_partial()
        self.changed.emit()

    def _result_key(self) -> str:
        label = self.result.value()[0]
        return next((k for k, v in EXIT_OUTCOMES.items() if v == label), "")

    def _on_result(self):
        self._real_price = parse_number(self.runner.price.text()) in self._fill_prices
        self.changed.emit()

    def _level(self) -> float | None:
        """The level of the trade the runner ended at: its take profit, stop or entry."""
        _risk, entry, stop, target = self._context()
        return {"tp": target, "sl": stop, "be": entry}.get(self._result_key())

    def _follow_level(self):
        """Hit TP / SL / Break-even keep the runner's price at take profit / stop / entry."""
        level = self._level()
        follows = level is not None and not self._real_price
        self.runner.price.setReadOnly(follows)
        if follows and parse_number(self.runner.price.text()) != level:
            self.runner.price.blockSignals(True)
            self.runner.price.setText(fmt_num(level))
            self.runner.price.blockSignals(False)

    # ---- the trade's fills -------------------------------------------------------------

    def show_fills(self, story: str, prices: tuple[float, ...], make, why: str = "", plan=()):
        """What the trade's fills say: how it went in one line and the price of each exit. `make()` gives the partials
        they show now, or why they can't be filled in; `why`: why they weren't. `plan`: its take profits when it had
        several (trade_exits.plan). All empty for a trade without fills."""
        self._show_plan(plan)
        self._said, self._fill_prices, self._from_fills, self._refused = story, prices, make, why
        self._say(why)
        self.story.setVisible(bool(story))
        self._show_fill_button()

    def _show_plan(self, plan):
        grid = self._plan_grid
        while grid.count():
            grid.takeAt(0).widget().deleteLater()
        self.plan.setVisible(bool(plan))
        if not plan:
            return
        grid.addWidget(QLabel(caps("Planned take profits"), objectName="fieldLabel"), 0, 0, 1, 4)
        for r, t in enumerate(plan, 1):
            size = "" if t.qty is None else f"{fmt_num(t.qty)} contract{'s' * (t.qty != 1)}"
            grid.addWidget(QLabel(t.name, objectName="muted"), r, 0)
            grid.addWidget(QLabel(fmt_num(t.price), objectName="orderNum"), r, 1, Qt.AlignRight)
            grid.addWidget(QLabel(size, objectName="orderNum"), r, 2, Qt.AlignRight)
            grid.addWidget(QLabel(t.state, objectName="caption"), r, 3)
        grid.setColumnStretch(3, 1)

    def _say(self, why: str):
        self.story.setText(self._said + (f"\nPartials left empty: {why}." if why else ""))

    def _show_fill_button(self):
        blank = not any(box.text() for r in self._partials + [self.runner] for box in (r.price, r.size, r.pnl))
        self.fill_btn.setVisible(len(self._fill_prices) > 1 and not self._refused and (blank or not self.active()))

    def _fill_in(self):
        self.toggle.setChecked(False)   # blank rows aren't an answer
        exits, why = self._from_fills()
        if not exits:
            self._say(why)
            return
        self._say("")
        self.set_exits(exits)
        self.changed.emit()

    # ---- values ------------------------------------------------------------------------

    def active(self) -> bool:
        return self.toggle.isChecked()

    def show_known(self, known: list, is_open: bool):
        """What the fills say of each exit (closing.known), and whether the trade is still open."""
        self._known, self._is_open = known, is_open

    def _no_runner_yet(self) -> bool:
        r = self.runner
        return self._is_open and not (self._result_key() or r.price.text() or r.size.text() or r.pnl.text())

    def ends(self) -> bool:
        """Whether these exits say how the whole trade ended: not those taken so far on an open one."""
        return self.active() and not self._no_runner_yet()

    def _refresh_known(self, risk: float | None):
        left = list(self._known)
        for row in self._partials + [self.runner]:
            price, size = parse_number(row.price.text()), parse_number(row.size.text())
            alike = [k for k in left if (k.price, k.size) == (price, size)]
            one = next((k for k in alike if k.pnl == row.value()), alike[0] if alike else None)
            if one is not None:
                left.remove(one)
            row.show_known(one, risk)

    def refresh(self):
        """Work out blank P/Ls and update the placeholders and the summary line."""
        self._follow_level()
        self._show_fill_button()
        risk, entry, stop, _target = self._context()
        rows = self._partials + [self.runner]
        sizes = [parse_number(r.size.text()) for r in rows]
        total_size = sum(sizes) if all(s is not None for s in sizes) and sum(sizes) > 0 else None
        for row, size in zip(rows, sizes):
            row.computed = exit_pnl(risk, entry, stop, parse_number(row.price.text()),
                                    size / total_size if total_size and size is not None else None)
            row.pnl.setPlaceholderText(f"Worked out: {money(row.computed)}" if row.computed is not None
                                       else "Type P/L, or fill price, contracts, risk, entry & stop")
        self._refresh_known(risk)
        total = self.total()
        banked = sum(r.value() for r in self._partials if r.value() is not None)
        if self._no_runner_yet():
            r = f" ({banked / risk:+.2f}R)" if risk else ""
            self.summary.setText(f"Banked {money(banked)}{r} so far  ·  still open: leave the runner blank until it closes")
        elif total is None:
            self.summary.setText("Each exit needs a P/L — type it, or fill in its price and contracts "
                                 "(plus Risk, Entry and Stop loss above) to work it out.")
        else:
            r = f" ({total / risk:+.2f}R)" if risk else ""
            self.summary.setText(f"Total P/L {money(total)}{r} from {len(self._partials)} partial"
                                 f"{'s' * (len(self._partials) != 1)} + runner  ·  banked {money(banked)} in partials"
                                 f"  ·  runner {money(self.runner.value())}")

    def total(self) -> float | None:
        values = [r.value() for r in self._partials + [self.runner]]
        return None if any(v is None for v in values) else sum(values)

    def problem(self) -> str | None:
        if not self.active():
            return None
        if not self._partials:
            return "Add at least one partial, or untick “Took partials”."
        rows = self._partials + [self.runner] * self.ends()
        if self.ends() and not self._result_key() and not self._ending_optional:
            return "Pick how the runner ended (Hit Take Profit, Hit Stop Loss, Closed Manually or Break-even)."
        for i, row in enumerate(rows, start=1):
            if row.value() is None:
                name = "the runner" if row is self.runner else f"partial {i}"
                return (f"Add the P/L for {name}, or its price and contracts (with every exit's contracts, "
                        "Risk, Entry and Stop loss filled in) so it can be worked out.")
        return None

    def exits(self) -> list[TradeExit]:
        if not self.active():
            return []
        out = []
        for row in self._partials + [self.runner] * self.ends():
            typed = parse_number(row.pnl.text())
            out.append(TradeExit("runner" if row is self.runner else "partial", parse_number(row.price.text()),
                                 parse_number(row.size.text()), row.value() or 0.0, typed is not None,
                                 self._result_key() if row is self.runner else ""))
        return out

    def set_exits(self, exits: list[TradeExit]):
        self.blockSignals(True)
        self._clear()
        partials = [x for x in exits if x.kind == "partial"]
        runner = next((x for x in exits if x.kind == "runner"), None)
        for x in partials:
            self._add_partial(x)
        self.result.set_value(EXIT_OUTCOMES.get(runner.result, "") if runner else "")
        for box, v in ((self.runner.price, runner.price if runner else None),
                       (self.runner.size, runner.size if runner else None),
                       (self.runner.pnl, runner.pnl if runner and runner.pnl_typed else None)):
            box.setText(fmt_num(v) if v is not None else "")
        self._ending_optional = runner is not None and not runner.result
        price = parse_number(self.runner.price.text())
        self._real_price = price not in (None, self._level()) or price in self._fill_prices
        self.toggle.setChecked(bool(exits))
        self.body.setVisible(bool(exits))
        self.blockSignals(False)
        self.refresh()
