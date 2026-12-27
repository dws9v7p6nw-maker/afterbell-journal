"""The screenshot import, the review window (fill_review_view.FillReviewDialog), driven without showing anything on screen:
which position is set to "Create a new trade", where older positions are listed, what a card that can't become a
trade says, the list of problems, and what Apply writes.

Nothing here touches the live journal: the data folder is a fresh temp folder (set before any app module is
imported), every database is a new file inside it, message boxes are stubs that record what they were asked, and exec() / show() are never called on a dialog.

Run:  python -I -B -X utf8 -m unittest discover -s tests -p "test_fill_review_dialog.py" -v
"""
from __future__ import annotations

import atexit
import itertools
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock
from datetime import datetime
from pathlib import Path

CODE = Path(__file__).resolve().parents[1]
TESTS = CODE / "tests"

# ---- the environment, BEFORE any app module is imported -----------------------------------------------------
_TEMP_ROOT = Path(tempfile.gettempdir()).resolve()
if "config" in sys.modules:
    # Another test file in the same run imported the app first, so the data folder is already decided. That is
    # only acceptable when it is a throwaway folder; this file then keeps to its own sub-folder of the temp dir.
    _DATA = Path(sys.modules["config"].DATA_DIR).resolve()
    if _TEMP_ROOT not in _DATA.parents:
        raise RuntimeError(f"refusing to run: the journal's data folder is {_DATA}, not a temp folder")
    WORK = Path(tempfile.mkdtemp(prefix="tj-fill-screenshot-dialog-")).resolve()
    _OWN_DATA_DIR = False
else:
    WORK = Path(tempfile.mkdtemp(prefix="tj-fill-screenshot-dialog-")).resolve()
    os.environ["AFTERBELL_JOURNAL_DIR"] = str(WORK)
    _OWN_DATA_DIR = True
atexit.register(shutil.rmtree, str(WORK), True)

for _p in (str(TESTS), str(CODE)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import config  # noqa: E402
import trader  # noqa: E402, F401

if Path(config.__file__).resolve().parent != CODE:
    raise RuntimeError(f"config.py was imported from {config.__file__}, not from the copy under test ({CODE})")
_DATA = Path(config.DATA_DIR).resolve()
if _OWN_DATA_DIR:
    assert _DATA == WORK or WORK in _DATA.parents, f"config.DATA_DIR is {_DATA}, expected inside {WORK}"
assert _TEMP_ROOT in _DATA.parents, f"config.DATA_DIR is {_DATA}: not a temp folder, refusing to run"
assert "TradingJournal" not in _DATA.parts, f"config.DATA_DIR is the live journal ({_DATA}): refusing to run"
_DATA.mkdir(parents=True, exist_ok=True)   # (a temp folder: another test file may have removed it already)

from PySide6.QtCore import QRect, Qt  # noqa: E402
from PySide6.QtGui import QFont, QScreen  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel, QMessageBox, QPushButton, QScrollArea  # noqa: E402

APP = QApplication.instance() or QApplication(["test_fill_review_dialog"])
APP.setFont(QFont("Segoe UI", 10))

import style  # noqa: E402

style.apply_theme(APP)

import fill_review as fs  # noqa: E402
from db import Database, Trade  # noqa: E402
from fill_review_view import NEW_TRADE, FillReviewDialog  # noqa: E402

READ_AT = "2026-12-03T05:00:00Z"          # 4:00 pm on Thu 3 Dec 2026 in Sydney (UTC+11)
SYDNEY = {"kind": "offset", "minutes": 660, "shown": "UTC+11"}
DAY = "2026-12-03"
GOLD = "Micro Gold (COMEX)"

BOXES: list[tuple] = []                     # what QMessageBox.information was asked to show
_originals: list[tuple[object, str, object]] = []


def setUpModule():
    def information(*args, **_kwargs):
        BOXES.append(args)
        return QMessageBox.Ok

    for owner, name, value in ((QMessageBox, "information", staticmethod(information)),):
        _originals.append((owner, name, owner.__dict__[name]))
        setattr(owner, name, value)


def tearDownModule():
    for _ in range(4):
        APP.processEvents()
    while _originals:
        owner, name, value = _originals.pop()
        setattr(owner, name, value)


def row(symbol, side, qty, price, time, order_id=None) -> dict:
    r = {"symbol": symbol, "side": side, "qty": str(qty), "price": str(price),
         "time": time if " " in time else f"{DAY} {time}", "status": "Filled", "table": "table 1"}
    if order_id is not None:
        r["orderId"] = str(order_id)
    return r


def message(rows, zone=SYDNEY, orders=None) -> dict:
    out = {"source": "tradingview", "readAt": READ_AT, "timeZone": zone,
           "locale": "en-AU", "fills": rows}
    if orders is not None:
        out["orders"] = orders
    return out


THREE_CLOSED = [
    row("MGCZ2026", "Buy", 1, "4,100.0", "09:00:00", 101), row("MGCZ2026", "Sell", 1, "4,102.0", "09:10:00", 102),
    row("MGCZ2026", "Sell", 1, "4,110.0", "10:00:00", 103), row("MGCZ2026", "Buy", 1, "4,108.0", "10:20:00", 104),
    row("MGCZ2026", "Buy", 2, "4,105.0", "11:00:00", 105), row("MGCZ2026", "Sell", 2, "4,111.0", "11:30:00", 106),
]
ONE_TRADE = [row("MGCZ2026", "Buy", 2, 4100, "10:00:00", 1), row("MGCZ2026", "Sell", 2, 4110, "10:30:00", 2)]

_numbers = itertools.count(1)


class DialogCase(unittest.TestCase):
    def setUp(self):
        BOXES.clear()
        self.db = Database(WORK / f"journal-{next(_numbers)}.db")
        self.addCleanup(self.db.conn.close)

    def open(self, rows, **kw) -> FillReviewDialog:
        dialog = FillReviewDialog(self.db, message(rows, **kw))
        self.addCleanup(dialog.deleteLater)
        return dialog

    def add_trade(self, time: str, **kw) -> int:
        return self.db.save_trade(Trade(trade_date=DAY, trade_time=time, symbol=GOLD, **kw))

    @staticmethod
    def choice(card):
        return card.combo.currentData()

    @staticmethod
    def can_create(card) -> bool:
        return card.combo.findData(NEW_TRADE) >= 0

    @staticmethod
    def texts(dialog) -> str:
        return "\n".join(label.text() for label in dialog.findChildren(QLabel))

    def saved(self) -> list[tuple]:
        return sorted((t.trade_time, t.exit_time, t.entry_price, t.exit_price, t.contracts) for t in self.db.trades())


class LatestOnly(DialogCase):
    def test_only_the_latest_closed_trade_is_set_to_create(self):
        dialog = self.open(THREE_CLOSED)
        self.assertEqual(len(dialog.cards), 3)
        main = [c for c in dialog.cards if c not in dialog.older_cards]
        self.assertEqual([(c.p.trip.entry_at.strftime("%H:%M"), self.choice(c)) for c in main], [("11:00", NEW_TRADE)])
        self.assertEqual([(c.p.trip.entry_at.strftime("%H:%M"), self.choice(c)) for c in dialog.older_cards],
                         [("09:00", None), ("10:00", None)])
        self.assertTrue(all(self.can_create(c) for c in dialog.older_cards), "creating one by hand must stay possible")
        self.assertIsNone(dialog.no_latest)
        self.assertIn("OLDER TRADES IN THE ORDERS TABLE THAT AREN'T IN YOUR JOURNAL", self.texts(dialog).upper())
        self.assertIn("2 older, not in your journal", self.texts(dialog))

    def test_apply_creates_that_one_trade_and_no_other(self):
        dialog = self.open(THREE_CLOSED)
        dialog._apply()
        self.assertEqual(self.saved(), [("11:00", "11:30", 4105.0, 4111.0, 2.0)])
        self.assertEqual(len(BOXES), 1)
        self.assertIn("Created 1 new trade", BOXES[0][2])
        self.assertEqual(set(self.db.stored_fill_keys()), {"MGC|buy|2|4105|order:105#1", "MGC|sell|2|4111|order:106#1"})
        # the next screenshot: the latest is in the journal; the two before it are still only offered, never set to create
        # (10:00 is within 90 minutes of the new trade, but that trade is the 11:00 position's: it isn't offered it)
        again = self.open(THREE_CLOSED)
        self.assertEqual([(c.p.status, self.choice(c)) for c in again.cards],
                         [(fs.UNMATCHED, None), (fs.UNMATCHED, None)])
        self.assertEqual(again.older_cards, again.cards)
        self.assertIn("1 already in your journal", self.texts(again))
        self.assertNotIn("already read", self.texts(again))
        again._apply()
        self.assertEqual(len(self.db.trades()), 1)

    def test_latest_already_in_the_journal_older_ones_are_listed_apart(self):
        rows = THREE_CLOSED[:2] + THREE_CLOSED[4:]      # 09:00 and 11:00: too far apart to be taken for each other
        self.open(rows)._apply()
        self.assertEqual(self.saved(), [("11:00", "11:30", 4105.0, 4111.0, 2.0)])
        again = self.open(rows)
        self.assertEqual([(c.p.trip.entry_at.strftime("%H:%M"), self.choice(c)) for c in again.cards], [("09:00", None)])
        self.assertEqual(again.cards, again.older_cards)
        self.assertIsNone(again.no_latest)
        self.assertIn("Nothing new to apply — your latest fills are already in your journal.", self.texts(again))
        self.assertTrue(again.apply_btn.isEnabled())
        again._apply()
        self.assertEqual(len(self.db.trades()), 1)

    def test_an_older_trade_is_created_only_when_chosen_by_hand(self):
        dialog = self.open(THREE_CLOSED)
        older = dialog.older_cards[0]
        older.combo.setCurrentIndex(older.combo.findData(NEW_TRADE))
        dialog._apply()
        self.assertEqual(self.saved(), [("09:00", "09:10", 4100.0, 4102.0, 1.0), ("11:00", "11:30", 4105.0, 4111.0, 2.0)])

    STILL_OPEN = THREE_CLOSED + [row("MGCZ2026", "Buy", 1, 4120, "12:00:00", 107)]

    def warnings(self, dialog) -> list[str]:
        """Everything the window shows in amber."""
        return [label.text() for label in dialog.findChildren(QLabel) if label.objectName() == "overrideMark"]

    def test_latest_still_open_nothing_is_set_to_create_and_it_is_said_plainly_not_as_a_warning(self):
        dialog = self.open(self.STILL_OPEN)
        self.assertEqual([self.choice(c) for c in dialog.cards], [None] * 4)
        self.assertIsNone(dialog.no_latest)
        self.assertEqual(dialog.still_open.objectName(), "caption")
        self.assertIn("Your latest trade (MGCZ2026 long 1, entered 3 Dec 12:00:00 pm) is still open",
                      dialog.still_open.text())
        open_card = next(c for c in dialog.cards if not c.p.trip.complete)
        self.assertTrue(self.can_create(open_card))     # as an open trade, if you say so
        self.assertEqual(open_card.no_create.objectName(), "fieldFlag")   # a question, not a warning
        self.assertEqual(open_card.no_create.text(), fs.ASK_OPEN)
        for words in ("Are you still in this trade?", "“Create as open”", "choose All"):
            self.assertIn(words, open_card.no_create.text())
        for text in self.warnings(dialog):          # nothing in amber says the open trade "can't" be anything
            self.assertNotIn("doesn't end flat", text)
            self.assertNotIn("most recent position", text)
        dialog._apply()
        self.assertEqual(self.db.trades(), [])

    def test_with_nothing_showing_the_last_trade_is_open_the_ones_before_it_say_both_ways_out(self):
        dialog = self.open(self.STILL_OPEN)
        self.assertEqual(len(dialog.older_cards), 3)
        for card in dialog.older_cards:
            self.assertFalse(self.can_create(card))
            self.assertIn("May be incomplete", card.no_create.text())
            self.assertIn("this clears once the trade that is open now has closed", card.no_create.text())
        # the heading over them doesn't promise a choice those cards don't have
        self.assertIn("Where a card has no “Create a new trade”, it says why.", self.texts(dialog))

    def test_the_open_trades_stop_is_working_so_the_ones_before_it_can_be_created_by_hand(self):
        stop = order("Sell", "Stop", "12:00:01", "Working", 108, stop="4,112.0")
        dialog = self.open(self.STILL_OPEN, orders=[stop])
        self.assertEqual([self.choice(c) for c in dialog.cards], [None, None, None, NEW_TRADE])
        dialog.cards[3].combo.setCurrentIndex(0)                     # (the open one: not what this is about)
        self.assertEqual(len(dialog.older_cards), 3)
        for card in dialog.older_cards:
            self.assertTrue(self.can_create(card))
            self.assertIsNone(card.no_create)
        self.assertNotIn("Where a card has no", self.texts(dialog))
        self.assertEqual([w for w in self.warnings(dialog) if "can't be created" in w], [])
        older = dialog.older_cards[0]
        older.combo.setCurrentIndex(older.combo.findData(NEW_TRADE))
        dialog._apply()
        self.assertEqual(self.saved(), [("09:00", "09:10", 4100.0, 4102.0, 1.0)])

    def test_a_working_order_after_a_closed_trade_it_is_offered_but_not_set_to_create(self):
        # Flat as far as the fills go, but a stop is working: if a trade is open, the table is cut off and this
        # "trade" never happened. It is left for you to choose.
        stop = order("Sell", "Stop", "10:30:01", "Working", 3, stop="4,098.0")
        dialog = self.open(ONE_TRADE, orders=[stop])
        (card,) = dialog.cards
        self.assertIsNone(self.choice(card))
        self.assertTrue(self.can_create(card))
        self.assertIsNone(dialog.no_latest)
        self.assertTrue(any("MGCZ2026 still has a working order (Sell Stop at 4098)" in w for w in self.warnings(dialog)))
        dialog._apply()
        self.assertEqual(self.db.trades(), [])

    def test_a_trade_that_day_that_could_be_it_is_offered_not_duplicated(self):
        tid = self.add_trade("13:30")
        dialog = self.open(ONE_TRADE)
        (card,) = dialog.cards
        self.assertIsNone(self.choice(card))
        self.assertTrue(self.can_create(card))
        self.assertGreaterEqual(card.combo.findData(tid), 0)
        self.assertIsNone(dialog.no_latest)


class SmallScreen(DialogCase):
    def test_the_review_fits_on_a_laptop_screen(self):
        with mock.patch.object(QScreen, "availableGeometry", return_value=QRect(0, 0, 1280, 680)):
            dialog = FillReviewDialog(self.db, message(ONE_TRADE))
        self.addCleanup(dialog.deleteLater)
        self.assertLessEqual(dialog.height(), 680)
        self.assertLessEqual(dialog.width(), 1280)


class NoPicture(DialogCase):
    def test_no_picture_is_said_plainly_and_nothing_asks_for_a_browser_extension(self):
        dialog = FillReviewDialog(self.db, message(ONE_TRADE))
        self.addCleanup(dialog.deleteLater)
        text = self.texts(dialog)
        self.assertIn("so there is no chart picture to attach", text)
        for word in ("extension", "Chrome"):
            self.assertNotIn(word, text)
        self.assertEqual(dialog.windowTitle(), "Review trade")


class Blocked(DialogCase):
    def test_unknown_time_zone_no_trade_can_be_created_and_every_card_says_why(self):
        dialog = self.open(THREE_CLOSED, zone={"kind": "unknown", "shown": ""})
        self.assertEqual(len(dialog.cards), 3)
        for card in dialog.cards:
            self.assertIsNone(self.choice(card))
            self.assertFalse(self.can_create(card))
            self.assertEqual(card.no_create.text(),
                             "⚠  A new trade can't be created from these fills (see the note at the top).")
        # the reason holds for the whole screenshot: it is said once, at the top, not again on each of the three cards
        self.assertIn(fs.ZONE_UNKNOWN, dialog.blocking.text())
        self.assertIsNone(dialog.no_latest)
        self.assertEqual(self.texts(dialog).count(fs.ZONE_UNKNOWN), 1)
        dialog._apply()
        self.assertEqual(self.db.trades(), [])

    def test_a_trade_you_already_have_can_still_be_filled_in_with_an_unknown_zone(self):
        tid = self.add_trade("10:01")
        dialog = self.open(ONE_TRADE, zone={"kind": "unknown", "shown": ""})
        (card,) = dialog.cards
        self.assertEqual(self.choice(card), tid)
        dialog._apply()
        t = self.db.trade(tid)
        self.assertEqual((t.exit_time, t.entry_price, t.exit_price, t.contracts), ("10:30", 4100.0, 4110.0, 2.0))
        self.assertEqual(len(self.db.trades()), 1)

    def test_a_cards_own_reason_is_still_spelled_out_on_it_beside_the_note_at_the_top(self):
        rows = [row("MGCZ2026", "Sell", 1, 4100, "10:00:05"), row("MGCZ2026", "Buy", 1, 4095, "10:00:05")]
        dialog = self.open(rows, zone={"kind": "unknown", "shown": ""})
        (card,) = dialog.cards
        self.assertEqual(card.no_create.text(), "⚠  A new trade can't be created from these fills:\n"
                                                f"• {fs.SAME_TIME}\n• See the note at the top")
        self.assertEqual(self.texts(dialog).count(fs.ZONE_UNKNOWN), 1)
        self.assertIn(fs.SAME_TIME, dialog.no_latest.text())

    def test_a_clean_card_has_no_blocked_note(self):
        dialog = self.open(ONE_TRADE)
        (card,) = dialog.cards
        self.assertIsNone(card.no_create)
        self.assertEqual(self.choice(card), NEW_TRADE)

    def test_an_open_trade_is_not_closed_from_fills_that_may_be_missing(self):
        # Screenshot while open; now its exit is listed, but the zone is unknown: the card says so, the trade isn't
        # picked, and picking it by hand is refused at the point of writing.
        tid = self.add_trade("10:00", entry_price=4100.0, contracts=2.0, is_open=True)
        parsed = fs.parse_payload(message(ONE_TRADE[:1]))
        fs.link_fills(self.db, tid, fs.round_trips(parsed.fills)[0].fills)
        dialog = self.open(ONE_TRADE, zone={"kind": "unknown", "shown": ""})
        (card,) = dialog.cards
        self.assertEqual((card.p.status, card.p.linked, self.choice(card)), (fs.CONFIRM, tid, None))
        self.assertIn(fs.ZONE_UNKNOWN, card.p.reasons)
        card.combo.setCurrentIndex(card.combo.findData(tid))
        dialog._apply()
        t = self.db.trade(tid)
        self.assertEqual((t.is_open, t.exit_price), (True, None))
        self.assertIn("Couldn't apply", BOXES[0][2])
        self.assertIn(fs.ZONE_UNKNOWN, BOXES[0][2])

    def test_an_open_trade_typed_in_by_hand_is_not_picked_from_fills_that_may_be_missing(self):
        # No fills on it yet, but the exit would close it all the same: it isn't preselected to end in "Couldn't apply".
        tid = self.add_trade("10:00", entry_price=4100.0, contracts=2.0, is_open=True)
        dialog = self.open(ONE_TRADE, zone={"kind": "unknown", "shown": ""})
        (card,) = dialog.cards
        self.assertEqual((card.p.status, card.p.linked, self.choice(card)), (fs.CONFIRM, None, None))
        self.assertIn(fs.ZONE_UNKNOWN, card.p.reasons)
        self.assertGreaterEqual(card.combo.findData(tid), 0)

    def test_an_open_trade_with_news_is_not_preset_to_apply_from_fills_that_may_be_missing(self):
        # An open, read trade whose stop has news was once turned back into a picked card, and
        # Apply then always ended in "Couldn't apply". With fills that may be missing it is left as it is.
        tid = self.add_trade("10:00", entry_price=4100.0, contracts=2.0, is_open=True)
        fs.link_fills(self.db, tid, fs.round_trips(fs.parse_payload(message(ONE_TRADE[:1])).fills)[0].fills)
        stop = order("Sell", "Stop", "10:05:00", "Working", 3, stop="4,095.0")
        (card,) = self.open(ONE_TRADE[:1], orders=[stop]).cards
        self.assertEqual((card.p.status, self.choice(card)), (fs.CLEAR, tid), "the news itself is offered")
        dialog = self.open(ONE_TRADE[:1], orders=[stop], zone={"kind": "unknown", "shown": ""})
        (card,) = dialog.cards
        self.assertEqual((card.p.status, card.chosen_fields()), (fs.IN_JOURNAL, set()), "shown as read, nothing ticked")
        BOXES.clear()
        dialog._apply()
        self.assertEqual([b for b in BOXES if "Couldn't apply" in b[2]], [])
        self.assertEqual(self.db.trade(tid).stop_price, None)

    def test_a_blocked_position_is_refused_at_the_point_of_writing_too(self):
        dialog = self.open(ONE_TRADE)
        (card,) = dialog.cards
        card.p.blocked = ["the fills changed under it"]
        dialog._apply()
        self.assertEqual(self.db.trades(), [])
        self.assertIn("Couldn't apply", BOXES[0][2])
        self.assertIn("the fills changed under it", BOXES[0][2])


class Problems(DialogCase):
    def test_every_problem_is_listed_in_a_list_that_scrolls(self):
        bad = [row("MNQZ2026", "Buy", "x", "29,800.00", f"08:{i:02d}:00", 900 + i) for i in range(9)]
        dialog = self.open(ONE_TRADE + bad)
        self.assertIsNotNone(dialog.problems)
        text = dialog.problems.text()
        for i in range(9):
            self.assertIn(f"Row {i + 3} ", text)
        self.assertNotIn("more", text)
        holder = dialog.problems.parentWidget()
        self.assertTrue(any(area.widget() is holder for area in dialog.findChildren(QScrollArea)))
        # the unreadable rows are another contract's: the gold trade is still the one set to create
        self.assertEqual([self.choice(c) for c in dialog.cards], [NEW_TRADE])

    def test_a_few_problems_sit_with_the_notes(self):
        dialog = self.open(ONE_TRADE + [row("MNQZ2026", "Buy", "x", "29,800.00", "08:00:00", 900)])
        self.assertIsNone(dialog.problems)
        self.assertIn("Row 3 (MNQZ2026 · Buy · x · 29,800.00 · 2026-12-03 08:00:00): couldn't read the quantity",
                      self.texts(dialog))

    def test_no_problems_no_heading(self):
        dialog = self.open(ONE_TRADE)
        self.assertNotIn("Problems reading the Orders table", self.texts(dialog))


class StillWorks(DialogCase):
    def test_a_clear_match_is_preselected_and_fills_in_the_empty_fields(self):
        tid = self.add_trade("10:02", entry_price=4100.5)
        dialog = self.open(ONE_TRADE)
        (card,) = dialog.cards
        self.assertEqual(self.choice(card), tid)
        self.assertEqual(card.chosen_fields() & {"trade_time", "entry_price", "exit_time", "exit_price", "contracts"},
                         {"exit_time", "exit_price", "contracts"})   # what you typed is only replaced if you tick it
        dialog._apply()
        t = self.db.trade(tid)
        self.assertEqual((t.trade_time, t.exit_time, t.entry_price, t.exit_price, t.contracts),
                         ("10:02", "10:30", 4100.5, 4110.0, 2.0))

    def test_read_positions_are_hidden_and_it_says_where_they_went(self):
        first = self.open(ONE_TRADE)
        first._apply()
        (tid,) = [t.id for t in self.db.trades()]
        again = self.open(ONE_TRADE)
        self.assertEqual(again.cards, [])
        text = self.texts(again)
        self.assertIn("Nothing new to apply — these fills are already in your journal.", text)
        self.assertIn("ALREADY IN YOUR JOURNAL", text.upper())
        self.assertTrue(any(b.text() == "Open trade" for b in again.findChildren(QPushButton)))
        self.assertFalse(again.apply_btn.isEnabled())
        self.assertEqual([t.id for t in self.db.trades()], [tid])

    def test_a_partly_linked_position_can_only_go_to_its_own_trade(self):
        tid = self.add_trade("10:00")
        first = self.open(ONE_TRADE[:1])            # read while the trade was open
        (card,) = first.cards
        self.assertIsNone(self.choice(card))
        card.combo.setCurrentIndex(card.combo.findData(tid))
        first._apply()
        other = self.add_trade("10:01")
        dialog = self.open(ONE_TRADE)
        (card,) = dialog.cards
        self.assertEqual([card.combo.itemData(i) for i in range(card.combo.count())], [None, tid])
        self.assertEqual(self.choice(card), tid)
        self.assertNotEqual(tid, other)

    def test_two_cards_cannot_go_to_one_trade(self):
        tid = self.add_trade("10:40")
        rows = ONE_TRADE + [row("MGCZ2026", "Buy", 1, 4112, "11:00:00", 3), row("MGCZ2026", "Sell", 1, 4115, "11:20:00", 4)]
        dialog = self.open(rows)
        self.assertEqual(len(dialog.cards), 2)
        for card in dialog.cards:
            card.combo.setCurrentIndex(card.combo.findData(tid))
        dialog._apply()
        self.assertIn("Two positions are set to the same trade", BOXES[0][2])
        self.assertEqual(self.db.stored_fill_keys(), {})

    def test_a_trade_another_position_of_this_screenshot_is_on_is_not_offered_and_refused_if_forced(self):
        rows = ONE_TRADE + [row("MGCZ2026", "Buy", 1, 4112, "10:50:00", 3), row("MGCZ2026", "Sell", 1, 4115, "10:51:00", 4)]
        self.open(ONE_TRADE)._apply()               # the first trade, read earlier
        (tid,) = [t.id for t in self.db.trades()]
        BOXES.clear()
        dialog = self.open(rows)
        (card,) = dialog.cards                      # 20 minutes after the first trade's exit
        self.assertEqual(self.choice(card), NEW_TRADE)
        self.assertLess(card.combo.findData(tid), 0)
        card.combo.addItem("forced", tid)
        card.combo.setCurrentIndex(card.combo.findData(tid))
        dialog._apply()
        self.assertIn("already holds the fills of another position here", BOXES[0][2])
        self.assertEqual(len(self.db.stored_fill_keys()), 2)

    def test_the_card_names_the_exact_contract(self):
        rows = [row("MGCZ2026", "Buy", 2, 4100, "10:00:00", 1), row("MGCG2027", "Sell", 2, 4140, "10:05:00", 2),
                row("MGCZ2026", "Sell", 2, 4110, "10:10:00", 3), row("MGCG2027", "Buy", 2, 4135, "10:15:00", 4)]
        dialog = self.open(rows)
        text = self.texts(dialog)
        self.assertIn("MGCZ2026  ·  Long  ·  2 contracts", text)
        self.assertIn("MGCG2027  ·  Short  ·  2 contracts", text)
        self.assertEqual([(c.p.trip.contract, self.choice(c)) for c in dialog.cards],
                         [("MGCZ2026", None), ("MGCG2027", NEW_TRADE)])


class AlreadyInTheJournal(DialogCase):
    """A trade that is in the journal already, wherever it came from, is never set to be created again."""
    LONG_IDS = [row("MGCZ2026", "Buy", 2, 4100, "10:00:00", 7000000001), row("MGCZ2026", "Sell", 2, 4110, "10:30:00", 7000000002)]

    def imported(self, time="10:00", day=DAY) -> int:
        """ONE_TRADE the way a Tradovate CSV import stores it: "csv:" keys, the broker's order numbers."""
        tid = self.db.save_trade(Trade(trade_date=day, trade_time=time, symbol=GOLD, entry_price=4100.0,
                                       exit_price=4110.0, contracts=2.0))
        fill = lambda key, side, price, at, oid: fs.Fill("MGCZ6", "MGC", side, 2.0, price,
                                                         datetime.fromisoformat(f"{day} {at}"), str(oid), "", key)
        self.db.add_trade_fills(tid, [fill("csv:tradovate:fill:9001", "buy", 4100.0, f"{time}:00", 7000000001),
                                      fill("csv:tradovate:fill:9003", "sell", 4110.0, f"{time[:2]}:30:00", 7000000002)])
        return tid

    def test_a_trade_imported_from_a_csv_file_is_shown_as_already_in_the_journal(self):
        # saved by the import with its time 16 hours out: this used to come up set to "Create a new trade"
        tid = self.imported("02:00", "2026-12-04")
        dialog = self.open(self.LONG_IDS)
        self.assertEqual(dialog.cards, [])
        text = self.texts(dialog)
        self.assertIn("Nothing new to apply — these fills are already in your journal.", text)
        self.assertIn("1 already in your journal", text)      # it was imported, never "in journal"
        self.assertNotIn("already read", text)
        self.assertIn("2026-12-04", text)                       # which trade
        self.assertFalse(dialog.apply_btn.isEnabled())
        self.assertEqual([t.id for t in self.db.trades()], [tid])

    def test_a_look_alike_trade_is_asked_about_and_nothing_is_set_to_create(self):
        tid = self.add_trade("14:30", entry_price=4100.0, contracts=2.0)     # typed by hand, hours out, no fills
        dialog = self.open(ONE_TRADE)
        (card,) = dialog.cards
        self.assertEqual((card.p.status, card.p.twin), (fs.CONFIRM, tid))
        self.assertIsNone(self.choice(card))                                # "Don't apply"
        self.assertEqual([card.combo.itemData(i) for i in range(card.combo.count())][:3], [None, NEW_TRADE, tid])
        self.assertIn("Looks like the trade of 3 Dec 2026, 2:30 pm already in your journal", self.texts(dialog))
        self.assertIsNone(dialog.no_latest)
        dialog._apply()
        self.assertEqual(len(self.db.trades()), 1)
        self.assertEqual(self.db.stored_fill_keys(), {})

    def test_picking_the_look_alike_links_the_fills_to_it(self):
        tid = self.add_trade("14:30", entry_price=4100.0, contracts=2.0)
        dialog = self.open(ONE_TRADE)
        (card,) = dialog.cards
        card.combo.setCurrentIndex(card.combo.findData(tid))
        dialog._apply()
        self.assertEqual(len(self.db.trades()), 1)
        self.assertEqual(set(self.db.stored_fill_keys().values()), {tid})
        self.assertEqual(self.open(ONE_TRADE).cards, [])

    def test_creating_is_still_possible_when_it_really_is_another_trade(self):
        self.add_trade("14:30", entry_price=4100.0, contracts=2.0)
        dialog = self.open(ONE_TRADE)
        (card,) = dialog.cards
        card.combo.setCurrentIndex(card.combo.findData(NEW_TRADE))
        dialog._apply()
        self.assertEqual(len(self.db.trades()), 2)
        self.assertIn("Created 1 new trade", BOXES[0][2])

    def test_a_trade_made_while_the_review_was_open_is_not_made_twice(self):
        dialog = self.open(ONE_TRADE)
        (card,) = dialog.cards
        self.assertEqual(self.choice(card), NEW_TRADE)
        other = self.open(ONE_TRADE)             # a second review of the same fills, applied first
        other._apply()
        self.assertEqual(len(self.db.trades()), 1)
        BOXES.clear()
        dialog._apply()
        self.assertEqual(len(self.db.trades()), 1)
        self.assertEqual(len(self.db.stored_fill_keys()), 2)
        self.assertIn("Couldn't apply", BOXES[0][2])
        self.assertIn("these fills are already in your journal, on the trade of 3 Dec 2026, 10:00 am", BOXES[0][2])
        self.assertIn("Nothing was changed", BOXES[0][2])


def order(side, kind, time, status, order_id, limit="", stop="") -> dict:
    return {"table": "table 1", "symbol": "MGCZ2026", "side": side, "type": kind, "qty": "2", "limitPrice": str(limit),
            "stopPrice": str(stop), "takeProfit": "", "stopLoss": "", "status": status, "time": f"{DAY} {time}",
            "orderId": str(order_id)}


class StopLossOnTheCard(DialogCase):
    ENTRY = order("Buy", "Market", "10:00:00", "Filled", 1)
    TARGET = order("Sell", "Limit", "10:30:00", "Filled", 2, limit="4,110.0")

    def new_trade_card(self, orders):
        dialog = self.open(ONE_TRADE, orders=orders)
        (card,) = dialog.cards
        self.assertEqual(self.choice(card), NEW_TRADE)
        return dialog, card

    def test_one_stop_is_offered_and_said_to_be_the_orders_last_price(self):
        stop = order("Sell", "Stop", "10:30:01", "Cancelled", 3, stop="4,095.0")
        dialog, card = self.new_trade_card([self.ENTRY, stop, self.TARGET])
        box = card.boxes["stop_price"]
        self.assertTrue(box.isChecked())
        self.assertIn("Fill in stop loss: 4095", box.text())
        self.assertIn("that is the order's last price", box.text())
        self.assertNotIn("(exact ", box.text())
        self.assertIn("Fill in risk ($): $100.00", card.boxes["risk_amount"].text())
        dialog._apply()
        (t,) = self.db.trades()
        self.assertEqual((t.stop_price, t.target_price, t.risk_amount), (4095.0, 4110.0, 100.0))
        self.assertAlmostEqual(t.r_multiple, 2.0)

    def test_a_moved_stop_is_left_blank_flagged_and_gives_no_risk(self):
        stops = [order("Sell", "Stop", "10:20:00", "Cancelled", 3, stop="4,095.0"),
                 order("Sell", "Stop", "10:30:01", "Cancelled", 4, stop="4,099.0")]
        dialog, card = self.new_trade_card([self.ENTRY, self.TARGET] + stops)
        self.assertNotIn("stop_price", card.boxes)
        self.assertNotIn("risk_amount", card.boxes)
        text = self.texts(dialog)
        self.assertIn("Stop loss left blank: this position had 2 stop prices — 4095 (10:20:00 am), then 4099 (10:30:01 am)", text)
        self.assertIn("Risk left blank: no stop loss.", text)
        dialog._apply()
        (t,) = self.db.trades()
        self.assertEqual((t.stop_price, t.risk_amount, t.target_price, t.needs_review), (None, None, 4110.0, True))
        self.assertIsNone(t.r_multiple)
        self.assertIn("Stop loss left blank", BOXES[0][2])

    def test_a_scaled_trade_gets_no_risk_and_one_you_typed_stays(self):
        rows = [row("MGCZ2026", "Buy", 1, 4100, "10:00:00", 1), row("MGCZ2026", "Sell", 1, 4105, "10:10:00", 3),
                row("MGCZ2026", "Buy", 1, 4100, "10:10:01", 4), row("MGCZ2026", "Sell", 1, 4110, "10:30:00", 2)]
        rows = [rows[0] | {"qty": "2"}] + rows[1:3] + [rows[3] | {"qty": "2"}]   # 2 held at most, 3 bought
        stop = order("Sell", "Stop", "10:30:01", "Cancelled", 9, stop="4,095.0")
        tid = self.add_trade("10:00", entry_price=4100.0, stop_price=4095.0, risk_amount=90.0)
        dialog = self.open(rows, orders=[self.ENTRY, stop])
        (card,) = dialog.cards
        self.assertEqual((self.choice(card), card.p.trip.contracts), (tid, 2.0))
        self.assertNotIn("risk_amount", card.boxes)
        self.assertIn("Risk stays $90.00 (yours): scaled in and out", self.texts(dialog))
        self.assertNotIn("Risk left blank", self.texts(dialog))

    def test_one_contract_and_no_coloured_plus(self):
        dialog = self.open([r | {"qty": "1"} for r in ONE_TRADE])
        (card,) = dialog.cards
        self.assertEqual(card.combo.currentText(), "+  Create a new trade from these fills")
        self.assertIn("·  long  ·  1 contract  ·", self.texts(dialog))
        self.assertNotIn("1 contracts", self.texts(dialog))

    def test_two_take_profits_the_furthest_is_ticked_and_the_other_is_said(self):
        orders = [self.ENTRY, self.TARGET, order("Sell", "Limit", "10:30:01", "Cancelled", 5, limit="4,105.0")]
        dialog, card = self.new_trade_card(orders)
        self.assertIn("Fill in take profit: 4110", card.boxes["target_price"].text())
        self.assertIn("The furthest from the entry, 4110, is used as the Take profit; the other was at 4105 (in "
                      "Partials).", self.texts(dialog))

    def test_a_price_is_only_said_to_be_used_on_a_trade_that_has_it(self):
        orders = [self.ENTRY, self.TARGET, order("Sell", "Limit", "10:30:01", "Cancelled", 5, limit="4,105.0")]
        self.add_trade("10:00", entry_price=4100.0, target_price=4120.0)
        dialog = self.open(ONE_TRADE, orders=orders)
        kept = "Your orders had take profits at 4105 and 4110; the trade has 4120."
        self.assertIn(kept, self.texts(dialog))
        self.assertNotIn("is used as", self.texts(dialog))
        dialog._apply()
        self.assertIn(kept, BOXES[-1][2])
        self.assertNotIn("is used as", BOXES[-1][2])

    def test_a_value_that_is_there_already_never_makes_the_window_wider(self):
        stop = order("Sell", "Stop", "10:30:01", "Cancelled", 3, stop="4,095.0")
        self.add_trade("10:00", entry_price=4100.0, stop_price=4095.0)
        dialog = self.open(ONE_TRADE, orders=[self.ENTRY, stop, self.TARGET])
        (there,) = [label for label in dialog.findChildren(QLabel) if "Stop loss already 4095" in label.text()]
        self.assertTrue(there.wordWrap())

    def arrive(self, rows, orders):
        """What main.review_fills does with every screenshot before its review opens."""
        self.db.add_sightings(fs.sightings_of(fs.parse_payload(message(rows, orders=orders))))

    def test_a_stop_seen_while_the_trade_was_open_is_the_one_offered_once_it_has_moved(self):
        working = order("Sell", "Stop", "10:00:01", "Working", 3, stop="4,095.0")
        self.arrive(ONE_TRADE[:1], [self.ENTRY, working])
        # later the stop is trailed to 4,099 and the trade closes: the stop seen while it was open is the one offered
        moved = order("Sell", "Stop", "10:30:01", "Cancelled", 3, stop="4,099.0")
        _dialog, card = self.new_trade_card([self.ENTRY, moved, self.TARGET])
        self.assertIn("Fill in stop loss: 4095", card.boxes["stop_price"].text())
        self.assertIn("the stop loss you first set", card.boxes["stop_price"].text())
        self.assertNotIn("(exact ", card.boxes["stop_price"].text())
        self.assertIn("Fill in risk ($): $100.00", card.boxes["risk_amount"].text())

    def test_a_stop_first_seen_after_the_close_proves_nothing(self):
        stop = order("Sell", "Stop", "10:30:01", "Cancelled", 3, stop="4,095.0")
        self.arrive(ONE_TRADE, [self.ENTRY, stop, self.TARGET])
        _dialog, card = self.new_trade_card([self.ENTRY, stop, self.TARGET])
        self.assertIn("that is the order's last price", card.boxes["stop_price"].text())


TWO_CLOSED = THREE_CLOSED[:2] + THREE_CLOSED[4:]     # 09:00 and 11:00: too far apart to be taken for each other


class EnterAndOpenTrade(DialogCase):
    """Enter is Apply, and an "Open trade" link never quietly drops what the window is set to save."""

    def setUp(self):
        super().setUp()
        self.open(TWO_CLOSED[:2])._apply()                 # the 09:00 trade is in the journal already
        (self.first,) = [t.id for t in self.db.trades()]
        BOXES.clear()
        self.asked: list[str] = []
        self.answer = QMessageBox.Cancel
        for name, value in (("question", staticmethod(lambda _p, _t, text, *_a, **_k: self.asked.append(text)
                                                       or self.answer)),
                            ("warning", staticmethod(lambda *a, **_k: BOXES.append(a) or QMessageBox.Ok))):
            self.addCleanup(setattr, QMessageBox, name, QMessageBox.__dict__[name])
            setattr(QMessageBox, name, value)

    def shown(self) -> FillReviewDialog:
        dialog = self.open(TWO_CLOSED)
        dialog.setAttribute(Qt.WA_DontShowOnScreen)
        dialog.show()
        self.addCleanup(lambda: dialog.isVisible() and dialog.reject())
        for _ in range(3):
            APP.processEvents()
        (card,) = dialog.cards
        self.assertEqual(self.choice(card), NEW_TRADE)
        return dialog

    def link(self, dialog) -> QPushButton:
        (link,) = [b for b in dialog.findChildren(QPushButton) if b.text() == "Open trade"]
        return link

    def test_apply_is_the_enter_button_and_no_link_or_cancel_can_become_it(self):
        dialog = self.shown()
        self.assertTrue(dialog.apply_btn.isDefault())
        for b in dialog.findChildren(QPushButton):
            if b is not dialog.apply_btn:
                self.assertFalse(b.isDefault(), b.text())
                self.assertFalse(b.autoDefault(), f"{b.text()} would become the Enter button once it has the focus")

    def test_enter_creates_the_latest_trade(self):
        dialog = self.shown()
        QTest.keyClick(dialog, Qt.Key_Return)
        for _ in range(3):
            APP.processEvents()
        self.assertEqual(len(self.db.trades()), 2, "Enter created the 11:00 trade")
        self.assertIn("Created 1 new trade", BOXES[0][2])
        self.assertNotEqual(dialog.open_trade_id, self.first)

    def test_open_trade_asks_first_and_stays_when_cancelled(self):
        dialog = self.shown()
        self.link(dialog).click()
        self.assertEqual(len(self.asked), 1)
        self.assertIn("isn't saved yet", self.asked[0])
        self.assertTrue(dialog.isVisible(), "Cancel keeps the review open")
        self.assertIsNone(dialog.open_trade_id)
        self.assertEqual(len(self.db.trades()), 1)

    def test_open_trade_after_applying(self):
        dialog = self.shown()
        self.answer = QMessageBox.Apply
        self.link(dialog).click()
        self.assertEqual(len(self.db.trades()), 2, "the 11:00 trade was created first")
        self.assertEqual(dialog.open_trade_id, self.first, "then the trade whose link was clicked is opened")
        self.assertFalse(dialog.isVisible())

    def test_open_trade_without_applying_is_your_choice(self):
        dialog = self.shown()
        self.answer = QMessageBox.Discard
        self.link(dialog).click()
        self.assertEqual(len(self.db.trades()), 1)
        self.assertEqual(dialog.open_trade_id, self.first)
        self.assertFalse(dialog.isVisible())

    def test_open_trade_does_not_ask_when_nothing_is_set_to_be_saved(self):
        dialog = self.shown()
        (card,) = dialog.cards
        card.combo.setCurrentIndex(card.combo.findData(None))
        self.link(dialog).click()
        self.assertEqual(self.asked, [])
        self.assertEqual(dialog.open_trade_id, self.first)


if __name__ == "__main__":
    unittest.main()
