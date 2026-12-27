"""The Review tab as it is: the Gallery's filters, count line, review flag and Isolate, the Calendar's month, and the Review
tab's account filter and sub-tabs. Written before the clean-up so it can't change what any of them show.

Run with the others (tools/run_tests.py). Each class opens its own journal in the temporary data folder the runner
gives it, and is skipped when the data folder isn't a temporary one.
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
for _p in (str(TESTS), str(TESTS.parent)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import trader  # noqa: E402,F401 (the trader the tests are about: before any journal is made)

from PySide6.QtCore import QEvent, Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel, QPushButton  # noqa: E402

app = QApplication.instance() or QApplication([])

import config  # noqa: E402
from config import money  # noqa: E402
from db import Database, Trade  # noqa: E402


def events():
    for _ in range(3):
        app.processEvents()
        app.sendPostedEvents(None, QEvent.DeferredDelete)   # what was cleared away is gone, as on screen


class Journal(unittest.TestCase):
    """Four trades: two with a screenshot, two flagged for review, over two accounts and two years."""

    def setUp(self):
        if Path(tempfile.gettempdir()).resolve() not in Path(config.DATA_DIR).resolve().parents:
            self.skipTest(f"{config.DATA_DIR} is not a temporary folder")
        self.db = Database(Path(config.DATA_DIR) / f"{type(self).__name__}-{self._testMethodName}.db")
        self.addCleanup(self.db.close)
        db = self.db
        self.small, self.big = (a.id for a in db.accounts()[:2])
        db.add_strategy("Breakout")
        db.add_strategy("Pullback")
        self.tag = db.add_tag("Mistakes", "Moved my stop")
        self.a = db.save_trade(Trade(account_id=self.small, trade_date="2026-03-02", trade_time="09:30",
                                     symbol="Micro Gold (COMEX)", strategy="Breakout", outcome="win", amount=100,
                                     screenshot="a.png", tag_ids={self.tag}))
        self.b = db.save_trade(Trade(account_id=self.big, trade_date="2025-11-10", trade_time="10:00",
                                     symbol="Micro E-mini NASDAQ (MNQ)", strategy="Pullback", outcome="loss", amount=50,
                                     screenshot="b.png", needs_review=True))
        self.c = db.save_trade(Trade(account_id=self.small, trade_date="2026-01-05", trade_time="11:00", symbol="BTC",
                                     outcome="breakeven", needs_review=True))
        self.d = db.save_trade(Trade(account_id=self.small, trade_date="2026-04-01", trade_time="12:00", symbol="BTC",
                                     strategy="Breakout", outcome="win", amount=30))


class Gallery(Journal):
    def setUp(self):
        super().setUp()
        from gallery_view import GalleryView
        self.view = GalleryView(self.db)
        self.addCleanup(self.view.deleteLater)
        self.view.setAttribute(Qt.WA_DontShowOnScreen)
        self.view.resize(1400, 900)
        self.view.show()
        self.view.refresh()
        events()

    def shown(self) -> list[int]:
        return [card.trade_id for card in self.view._cards]

    def choose(self, combo, data):
        combo.setCurrentIndex(combo.findData(data))
        events()

    def test_it_starts_with_the_trades_that_have_a_screenshot_newest_first(self):
        self.assertEqual(self.shown(), [self.a, self.b])
        self.assertEqual(self.view.count_label.text(),
                         f"2 of 4 trades  ·  1 wins  ·  1 losses  ·  {money(50)}  ·  ⚑ 2 need review")

    def test_without_the_screenshot_tick_every_trade_shows(self):
        self.view.with_shots.setChecked(False)
        events()
        self.assertEqual(self.shown(), [self.d, self.a, self.c, self.b])
        self.assertEqual(self.view.count_label.text(), f"4 of 4 trades  ·  2 wins  ·  1 losses  ·  1 breakeven  ·  "
                                                       f"{money(80)}  ·  ⚑ 2 need review")

    def test_wins_losses_and_breakeven_only(self):
        self.view.with_shots.setChecked(False)
        for outcome, expected in (("win", [self.d, self.a]), ("loss", [self.b]), ("breakeven", [self.c]),
                                  (None, [self.d, self.a, self.c, self.b])):
            self.choose(self.view.outcome, outcome)
            self.assertEqual(self.shown(), expected, outcome)

    def test_strategy_symbol_tag_and_year(self):
        self.view.with_shots.setChecked(False)
        self.choose(self.view.strategy, "Breakout")
        self.assertEqual(self.shown(), [self.d, self.a])
        self.choose(self.view.symbol, "BTC")
        self.assertEqual(self.shown(), [self.d])
        self.choose(self.view.strategy, None)
        self.assertEqual(self.shown(), [self.d, self.c])
        self.choose(self.view.symbol, None)
        self.choose(self.view.tag, self.tag)
        self.assertEqual(self.shown(), [self.a])
        self.choose(self.view.tag, None)
        self.choose(self.view.year, 2025)
        self.assertEqual(self.shown(), [self.b])

    def test_the_filter_lists(self):
        self.assertEqual([self.view.strategy.itemText(i) for i in range(self.view.strategy.count())],
                         ["All strategies", "Breakout", "Pullback", config.OTHER_STRATEGY])
        self.assertEqual([self.view.year.itemData(i) for i in range(self.view.year.count())], [None, 2026, 2025])
        self.assertIn("Mistakes · Moved my stop", [self.view.tag.itemText(i) for i in range(self.view.tag.count())])
        self.assertEqual(self.view.symbol.itemText(0), "All symbols")

    def test_needs_review_only_shows_flagged_trades_with_or_without_a_screenshot(self):
        self.view.review_only.setChecked(True)
        events()
        self.assertEqual(self.shown(), [self.c, self.b])
        self.assertFalse(self.view.with_shots.isEnabled())

    def test_mark_as_reviewed_clears_the_flag_and_says_so(self):
        cleared = []
        self.view.reviewChanged.connect(cleared.append)
        card = self.view._cards[self.shown().index(self.b)]
        button = next(b for b in card.findChildren(QPushButton) if b.text().startswith("Mark as reviewed"))
        button.click()
        events()
        self.assertFalse(self.db.trade(self.b).needs_review)
        self.assertEqual(cleared, [self.b])
        self.assertTrue(self.view.count_label.text().endswith("⚑ 1 need review"))

    def test_open_entry_opens_the_trade(self):
        opened = []
        self.view.openTrade.connect(opened.append)
        card = self.view._cards[0]
        next(b for b in card.findChildren(QPushButton) if b.text().startswith("Open entry")).click()
        self.assertEqual(opened, [self.a])

    def test_one_account(self):
        self.view.account_id = self.big
        self.view.refresh()
        self.assertEqual(self.shown(), [self.b])
        self.assertEqual(self.view.count_label.text(),
                         f"1 of 1 trades  ·  0 wins  ·  1 losses  ·  {money(-50)}  ·  ⚑ 1 need review")

    def test_isolate_shows_only_the_picked_trades_then_everything_again(self):
        self.view.isolate_btn.click()
        self.view._cards[self.shown().index(self.b)].pickClicked.emit(self.b)
        self.view.go_btn.click()
        events()
        self.assertEqual(self.shown(), [self.b])
        self.assertFalse(self.view.outcome.isEnabled())
        self.view.exit_btn.click()
        events()
        self.assertEqual(self.shown(), [self.a, self.b])
        self.assertTrue(self.view.outcome.isEnabled())
        self.assertFalse(self.view._picked)

    def test_a_click_on_a_card_picks_it_while_picking(self):
        from PySide6.QtTest import QTest
        self.view.isolate_btn.click()
        card = self.view._cards[self.shown().index(self.a)]
        QTest.mouseClick(card._pick, Qt.LeftButton)
        self.assertEqual(self.view._picked, {self.a})
        QTest.mouseClick(card._pick, Qt.LeftButton)
        self.assertEqual(self.view._picked, set())

    def test_what_it_says_when_nothing_shows(self):
        def message():
            return [w.text() for w in self.view.findChildren(QLabel) if w.objectName() == "empty"]
        self.choose(self.view.year, 2025)
        self.choose(self.view.outcome, "win")
        self.assertEqual(message(), ["No trades match these filters."])
        for trade in (self.b, self.c):
            self.db.set_needs_review(trade, False)
        self.view.review_only.setChecked(True)
        events()
        self.assertEqual(message(), ["Nothing flagged for review — you're all caught up."])

    def test_an_empty_journal(self):
        for trade in (self.a, self.b, self.c, self.d):
            self.db.delete_trade(trade)
        self.view.refresh()
        events()
        self.assertEqual([w.text() for w in self.view.findChildren(QLabel) if w.objectName() == "empty"],
                         ["No trades logged yet — add one on the Journal tab."])


class CalendarMonth(Journal):
    def setUp(self):
        super().setUp()
        from calendar_view import CalendarView
        self.view = CalendarView(self.db)
        self.addCleanup(self.view.deleteLater)

    def test_a_month_with_trades(self):
        self.db.save_trade(Trade(account_id=self.big, trade_date="2026-03-02", trade_time="13:00", symbol="BTC",
                                 outcome="loss", amount=40))
        self.view.show_month(2026, 3)
        self.assertEqual(self.view.title.text(), "March 2026")
        self.assertEqual(self.view.summary.text(), f"2 trades  ·  1 trading day  ·  1 green / 0 red  ·  {money(60)}")

    def test_one_account_and_an_empty_month(self):
        self.view.account_id = self.big
        self.view.show_month(2026, 3)
        self.assertEqual(self.view.summary.text(), "No trades this month")
        self.view.show_month(2025, 11)
        self.assertEqual(self.view.summary.text(), f"1 trade  ·  1 trading day  ·  0 green / 1 red  ·  {money(-50)}")

    def test_stepping_months_goes_over_the_year(self):
        self.view.show_month(2025, 12)
        self.view.step(1)
        self.assertEqual((self.view.year, self.view.month), (2026, 1))
        self.view.step(-2)
        self.assertEqual((self.view.year, self.view.month), (2025, 11))


class ReviewTab(Journal):
    def setUp(self):
        super().setUp()
        from review_view import ReviewView
        self.view = ReviewView(self.db)
        self.addCleanup(self.view.deleteLater)
        self.view.setAttribute(Qt.WA_DontShowOnScreen)
        self.view.resize(1800, 900)
        self.view.show()
        self.view.refresh()
        events()

    def test_the_account_filter_applies_to_gallery_and_calendar(self):
        names = [self.view.account.itemText(i) for i in range(self.view.account.count())]
        self.assertEqual(names[0], "All accounts")
        self.assertEqual(len(names), 1 + len(self.db.accounts(active_only=False)))
        self.view.account.setCurrentIndex(self.view.account.findData(self.big))
        events()
        self.assertEqual(self.view.gallery.account_id, self.big)
        self.assertEqual(self.view.calendar.account_id, self.big)
        self.assertEqual([c.trade_id for c in self.view.gallery._cards], [self.b])
        self.view.tabs.setCurrentIndex(1)
        self.view.calendar.show_month(2026, 3)   # only the other account traded in March
        self.assertEqual(self.view.calendar.summary.text(), "No trades this month")

    def test_the_sub_tabs(self):
        self.assertEqual([self.view.tabs.tabText(i) for i in range(self.view.tabs.count())],
                         ["Gallery", "Calendar", "Missed Reads"])
        self.view.tabs.setCurrentIndex(1)
        self.assertIs(self.view.stack.currentWidget(), self.view.calendar)
        self.assertTrue(self.view.account.isVisible())
        self.view.tabs.setCurrentIndex(2)
        self.assertIs(self.view.stack.currentWidget(), self.view.missed)
        self.assertFalse(self.view.account.isVisible())   # missed reads have no account
        self.view.tabs.setCurrentIndex(0)
        self.assertIs(self.view.stack.currentWidget(), self.view.gallery)
        self.assertTrue(self.view.account.isVisible())

    def test_a_trade_opened_from_the_gallery_reaches_the_window(self):
        opened = []
        self.view.openTrade.connect(opened.append)
        self.view.gallery.openTrade.emit(self.a)
        self.assertEqual(opened, [self.a])


if __name__ == "__main__":
    unittest.main()
