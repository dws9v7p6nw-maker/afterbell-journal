"""The Assistant panel (ask_panel.py): asking, the trade links and the rows that list their trades; how it fits a
narrow window (review_view.py), and its colours in every look.

Run with the others (tools/run_tests.py). The journal here is made up (test_ask's trades), behind a stand-in for the
Database with the four reads the panel makes. Nothing is written anywhere, except the empty journal the narrow-window
test opens in the temporary data folder (it is skipped when the data folder isn't a temporary one).
"""
from __future__ import annotations

import dataclasses
import importlib
import re
import sys
import tempfile
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
for _p in (str(TESTS), str(TESTS.parent)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from PySide6.QtGui import Qt, QTextDocument  # noqa: E402 (QtGui's Qt has mightBeRichText too)
from PySide6.QtWidgets import QApplication, QLabel, QPushButton  # noqa: E402

import test_ask as made_up  # noqa: E402
from db import Strategy  # noqa: E402

app = QApplication.instance() or QApplication([])

import ask_panel  # noqa: E402
import style  # noqa: E402


def events():
    for _ in range(3):
        app.processEvents()


def shown(label: QLabel) -> str:
    """The words a label shows on screen, with any markup in it read the way Qt reads it."""
    if label.textFormat() == Qt.PlainText or (label.textFormat() == Qt.AutoText
                                              and not Qt.mightBeRichText(label.text())):
        return label.text()
    doc = QTextDocument()
    doc.setHtml(label.text())
    return doc.toPlainText()


class StandIn:
    """The reads ask_panel.journal_of makes, over test_ask's trades. It has no way to write."""

    def trades(self, open_too: bool = False):
        return [t for t in made_up.TRADES if open_too or not t.is_open]

    def tags_by_id(self):
        return made_up.J.tags

    def accounts(self, active_only: bool = True):
        return made_up.J.accounts

    def strategies(self, active_only: bool = True):
        return [Strategy(1, "Breakout"), Strategy(2, "Pullback")]


class Panel(unittest.TestCase):
    def setUp(self):
        self.panel = ask_panel.AskPanel(StandIn())
        self.opened = []
        self.panel.openTrade.connect(self.opened.append)
        self.panel.resize(430, 800)

    def tearDown(self):
        self.panel.deleteLater()

    def links(self) -> list[QLabel]:
        return [w for w in self.panel.history.findChildren(QLabel) if 'href="trade:' in w.text()]

    def test_it_starts_with_questions_to_click(self):
        chips = [b.text() for b in self.panel.history.findChildren(QPushButton) if b.objectName() == "askChip"]
        self.assertEqual(chips, ask_panel.ask.SUGGESTIONS)

    def test_a_typed_question_lists_trades_that_open(self):
        self.panel.input.setText("biggest losing trades")
        self.panel.ask_typed()
        links = self.links()
        self.assertEqual(len(links), 5)
        links[0].linkActivated.emit(links[0].text().split('"')[1])
        worst = min((t for t in made_up.TRADES if not t.is_open), key=lambda t: t.pnl)
        self.assertEqual(self.opened, [worst.id])
        self.assertEqual(self.panel.input.text(), "")

    def test_a_clicked_suggestion_is_asked(self):
        chip = next(b for b in self.panel.history.findChildren(QPushButton) if b.text() == "Win rate by symbol")
        chip.click()
        rows = [w.text().split(">")[1].split("<")[0] for w in self.panel.history.findChildren(QLabel)
                if w.objectName() == "askGroup"]
        self.assertEqual(rows, ["MGC", "MNQ"])

    def test_a_row_lists_its_trades(self):
        self.panel.ask("p/l by symbol")
        row = next(w for w in self.panel.history.findChildren(QLabel)
                   if w.objectName() == "askGroup" and ">MNQ<" in w.text())
        row.linkActivated.emit("group:2")
        self.assertEqual(len(self.links()), 4)        # the open MNQ trade isn't one of them

    def test_an_open_trade_says_open_rather_than_a_pl(self):
        self.panel.ask("open trades")
        figures = [w.text() for w in self.panel.history.findChildren(QLabel) if w.objectName() == "askNum"]
        self.assertIn("Open", figures)
        self.assertNotIn(ask_panel.money(0), figures)   # its P/L is a placeholder, not a break-even
        self.assertEqual(len(self.links()), 1)

    def test_a_question_it_cant_read_offers_the_list(self):
        a = self.panel.ask("banana pancakes")
        self.assertFalse(a.understood)
        chips = [b for b in self.panel.history.findChildren(QPushButton) if b.objectName() == "askChip"]
        self.assertEqual(len(chips), len(ask_panel.ask.SUGGESTIONS))

    def test_a_question_that_trips_it_up_doesnt_take_the_journal_down(self):
        class Broken(StandIn):
            def trades(self, open_too=False):
                raise RuntimeError("disk gone")
        panel = ask_panel.AskPanel(Broken())
        a = panel.ask("biggest losses")
        self.assertIn("Something went wrong", a.text)
        panel.deleteLater()


def renamed(names: dict[str, str]):
    """A stand-in whose strategies are called something else: test_ask's trades, with their strategy names swapped."""
    trades = [dataclasses.replace(t, strategy=names.get(t.strategy, t.strategy)) for t in made_up.TRADES]

    class Renamed(StandIn):
        def trades(self, open_too: bool = False):
            return [t for t in trades if open_too or not t.is_open]

        def strategies(self, active_only: bool = True):
            return [Strategy(1, names["Breakout"]), Strategy(2, names["Pullback"])]
    return Renamed()


class Names(unittest.TestCase):
    """Strategy, tag and account names are typed by the trader, so they can hold anything, '<' and '&' included."""

    def test_a_name_with_angle_brackets_shows_as_typed(self):
        odd = {"Breakout": "Opening range <5 min", "Pullback": "A&B <b>bold</b>"}
        panel = ask_panel.AskPanel(renamed(odd))
        self.addCleanup(panel.deleteLater)
        panel.ask("p/l by strategy")
        rows = {shown(w): w for w in panel.history.findChildren(QLabel) if w.objectName() == "askGroup"}
        self.assertEqual(set(rows), set(odd.values()))
        rows["A&B <b>bold</b>"].linkActivated.emit("group:1")   # its trades, under the name as the question
        words = [shown(w) for w in panel.history.findChildren(QLabel)]
        self.assertIn("A&B <b>bold</b>", words)
        self.assertTrue(any(w.startswith("A&B <b>bold</b>: ") for w in words), words)
        self.assertNotIn("A&B bold", words)

    def test_a_typed_question_with_markup_shows_as_typed(self):
        panel = ask_panel.AskPanel(StandIn())
        self.addCleanup(panel.deleteLater)
        panel.ask("<b>biggest</b> losses")
        self.assertIn("<b>biggest</b> losses", [shown(w) for w in panel.history.findChildren(QLabel)])


class Width(unittest.TestCase):
    """A wide answer stays inside the panel: its words wrap, and figures that still don't fit can be scrolled to."""

    WIDE = ("longest trades", "average risk by week", "average r by weekday", "my last 10 trades", "p/l by strategy")

    def panel(self, width: int, db=None) -> ask_panel.AskPanel:
        panel = ask_panel.AskPanel(db or StandIn())
        self.addCleanup(panel.deleteLater)
        panel.setAttribute(Qt.WA_DontShowOnScreen)
        panel.resize(width, 900)
        panel.show()
        events()
        return panel

    def test_a_long_name_wraps_rather_than_widen_the_answer(self):
        long = "Opening range breakout on the retest after the London session sweep"
        panel = self.panel(500, renamed({"Breakout": long, "Pullback": "Pullback"}))
        panel.ask("p/l by strategy")
        events()
        self.assertLessEqual(panel.history.width(), panel.scroll.viewport().width())
        self.assertEqual(panel.scroll.horizontalScrollBar().maximum(), 0)
        self.assertIn(long, [shown(w) for w in panel.history.findChildren(QLabel) if w.objectName() == "askGroup"])

    def test_a_long_name_with_no_spaces_wraps_too(self):
        long = "OpeningRangeBreakoutRetestLondonSweep"
        for question in ("p/l by strategy", "average risk by strategy"):
            with self.subTest(question=question):
                short = self.panel(400)   # the same answer with short names: the long one must add no width
                short.ask(question)
                panel = self.panel(400, renamed({"Breakout": long, "Pullback": "Pullback"}))
                panel.ask(question)
                events()
                self.assertLessEqual(panel.history.width(), max(short.history.width(),
                                                                panel.scroll.viewport().width()))
                names = [shown(w) for w in panel.history.findChildren(QLabel) if w.objectName() == "askGroup"]
                self.assertIn(long, [n.replace(ask_panel.BREAK, "") for n in names])   # the breaks show nothing

    def test_the_last_column_of_a_wide_answer_can_always_be_reached(self):
        for width in (240, 300, 400):
            for question in self.WIDE:
                with self.subTest(width=width, question=question):
                    panel = self.panel(width)
                    panel.ask(question)
                    events()
                    bar = panel.scroll.horizontalScrollBar()
                    hidden = panel.history.width() - panel.scroll.viewport().width()
                    if hidden > 0:   # wider than the panel: a scroll bar that shows, and goes all the way
                        self.assertTrue(bar.isVisible(), f"{hidden} px out of reach")
                        self.assertGreaterEqual(bar.maximum(), hidden)


def contrast(a: str, b: str) -> float:
    """WCAG contrast ratio of two #rrggbb colours."""
    def lum(c: str) -> float:
        rgb = [int(c[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        r, g, b_ = [v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4 for v in rgb]
        return 0.2126 * r + 0.7152 * g + 0.0722 * b_
    hi, lo = sorted((lum(a), lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


class Looks(unittest.TestCase):
    """The panel's colours in every look View → Look offers (the Ledger look is light: white chips, black ink)."""

    def sheet(self, look: str) -> str:
        return ask_panel.panel_qss(vars(importlib.import_module(f"style_{look}")), look)

    @staticmethod
    def rule(qss: str, selector: str) -> dict[str, str]:
        body = re.search(re.escape(selector) + r"\s*\{(.*?)\}", qss, re.S).group(1)
        return dict((k.strip(), v.strip()) for k, v in (p.split(":", 1) for p in body.split(";") if ":" in p))

    def test_a_chip_under_the_mouse_reads_in_every_look(self):
        for look in style.ALL_LOOKS:
            with self.subTest(look=look):
                tokens = vars(importlib.import_module(f"style_{look}"))
                hover = self.rule(self.sheet(look), "QPushButton#askChip:hover")
                self.assertEqual(hover["color"], tokens["TEXT"])
                self.assertGreaterEqual(contrast(hover["color"], hover["background"]), 4.5)

    def test_only_the_classic_look_keeps_its_navy_edge(self):
        for look in style.ALL_LOOKS:
            with self.subTest(look=look):
                edge = self.rule(self.sheet(look), "QFrame#askQuestion")["border"]
                self.assertEqual("#2c3d5e" in edge, look == "classic")

    def test_the_classic_look_is_unchanged(self):
        qss = self.sheet("classic")
        self.assertEqual(self.rule(qss, "QPushButton#askChip:hover"), {"background": "#1a1f27", "color": "#e3e6eb"})
        self.assertEqual(self.rule(qss, "QFrame#askQuestion")["border"], "1px solid #2c3d5e")

    def test_the_panel_wears_the_look_the_journal_started_in(self):
        self.assertEqual(ask_panel.PANEL_QSS, ask_panel.panel_qss(vars(style), style.LOOK))


class NarrowWindow(unittest.TestCase):
    """A laptop at 125 % has about 1024 to 1093 points of width. Showing the Assistant must never make the window wider
    than that: it steps aside, and comes back when the window is wide enough again. Until then its button shows it in
    place of Review."""

    def setUp(self):
        import config
        if Path(tempfile.gettempdir()).resolve() not in Path(config.DATA_DIR).resolve().parents:
            self.skipTest(f"{config.DATA_DIR} is not a temporary folder")
        from db import Database
        from review_view import ReviewView
        self.db = Database(Path(config.DATA_DIR) / "narrow-window.db")
        self.addCleanup(self.db.close)
        self.view = ReviewView(self.db)
        self.addCleanup(self.view.deleteLater)
        self.view.setAttribute(Qt.WA_DontShowOnScreen)
        self.view.resize(4000, 800)
        self.view.show()
        self.view.refresh()
        events()
        self.review_min = self.view.splitter.widget(0).minimumSizeHint().width()   # Review alone

    def at(self, width: int):
        self.view.resize(width, 800)
        events()

    def test_the_assistant_never_makes_the_window_wider(self):
        self.assertTrue(self.view.assistant.isVisible())
        self.assertLessEqual(self.view.minimumSizeHint().width(), self.review_min)
        narrow = self.review_min + 100   # room for Review, not for the Assistant beside it
        self.at(narrow)
        self.assertEqual(self.view.width(), narrow)
        self.assertFalse(self.view.assistant.isVisible())
        self.assertTrue(self.view.main.isVisible())         # Review keeps the window
        self.assertFalse(self.view.assistant_btn.isChecked())
        self.assertIn("too narrow", self.view.assistant_btn.toolTip())
        self.at(self.review_min + 600)   # wide again: it comes back by itself
        self.assertTrue(self.view.assistant.isVisible())
        self.assertTrue(self.view.assistant_btn.isEnabled())
        self.assertTrue(self.view.assistant_btn.isChecked())

    def test_a_narrow_window_can_still_show_it_in_place_of_review(self):
        narrow = self.review_min + 100
        self.at(narrow)
        self.assertTrue(self.view.assistant_btn.isEnabled())   # it used to be greyed out: no way to open it at all
        self.view.assistant_btn.click()
        events()
        self.assertTrue(self.view.assistant.isVisible())
        self.assertFalse(self.view.main.isVisible())
        self.assertEqual(self.view.width(), narrow)             # the window stays the same width
        self.assertLessEqual(self.view.minimumSizeHint().width(), self.review_min)
        self.assertGreaterEqual(self.view.assistant.width(), narrow - self.view.splitter.handleWidth())
        self.assertEqual(self.view.assistant.hide_button.text(), "Back to Review")
        self.view.assistant.hide_button.click()                 # back to Review
        events()
        self.assertTrue(self.view.main.isVisible())
        self.assertFalse(self.view.assistant.isVisible())
        self.assertFalse(self.view.assistant_btn.isChecked())
        self.view.assistant_btn.click()                         # in place of Review again, then a wider window
        events()
        self.at(self.review_min + 600)
        self.assertTrue(self.view.main.isVisible())
        self.assertTrue(self.view.assistant.isVisible())         # side by side
        self.assertEqual(self.view.assistant.hide_button.text(), "Hide")
        review, assistant = self.view.splitter.sizes()
        self.assertGreaterEqual(review, self.review_min)
        self.assertGreaterEqual(assistant, self.view.assistant.minimumWidth())

    def test_hidden_on_purpose_it_stays_hidden(self):
        self.view.assistant.hideRequested.emit()
        events()
        self.assertFalse(self.view.assistant.isVisible())
        self.at(self.review_min + 100)
        self.at(self.review_min + 600)
        self.assertFalse(self.view.assistant.isVisible())
        self.assertFalse(self.view.assistant_btn.isChecked())
        self.view.assistant_btn.click()
        events()
        self.assertTrue(self.view.assistant.isVisible())


if __name__ == "__main__":
    unittest.main()
