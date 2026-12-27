"""The journal fits any trader: its time zone, strategies, questions and first run are their own.

Every journal here is a new file in a temporary folder.

Run:  python -I -B -X utf8 -m unittest discover -s tests -p "test_any_trader.py" -v
"""
from __future__ import annotations

import atexit
import csv
import itertools
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from dataclasses import replace
from datetime import date
from pathlib import Path
from unittest import mock

CODE = Path(__file__).resolve().parents[1]
if "config" not in sys.modules:
    WORK = tempfile.mkdtemp(prefix="tj-any-trader-")
    os.environ["AFTERBELL_JOURNAL_DIR"] = WORK
    atexit.register(shutil.rmtree, WORK, True)
for _p in (str(CODE / "tests"), str(CODE)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import config  # noqa: E402
import trader  # noqa: E402, F401

DATA = Path(config.DATA_DIR).resolve()
assert Path(tempfile.gettempdir()).resolve() in DATA.parents, f"{DATA} is not a temp folder, refusing to run"
DATA.mkdir(parents=True, exist_ok=True)

from PySide6.QtCore import QLocale, Qt  # noqa: E402
from PySide6.QtGui import QFont, QImage, QPainter  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QInputDialog, QMessageBox, QPushButton  # noqa: E402

APP = QApplication.instance() or QApplication(["test_any_trader"])

import style  # noqa: E402

style.apply_theme(APP)

import calendar_view  # noqa: E402
import fill_review  # noqa: E402
import home_zone  # noqa: E402
import journal_view  # noqa: E402
import main  # noqa: E402
import missed_view  # noqa: E402
import price_reader  # noqa: E402
import setup_view  # noqa: E402
import stats  # noqa: E402
import strategies_view  # noqa: E402
import time_reader  # noqa: E402
import widgets  # noqa: E402
from db import Database, MissedRead, Trade  # noqa: E402
from questions import Question, answered_lines, asked  # noqa: E402

_numbers = itertools.count(1)


class Case(unittest.TestCase):
    def setUp(self):
        self.addCleanup(home_zone.use, "Australia/Sydney")
        self.told = self.patch(QMessageBox, "information")
        self.path = DATA / f"any-trader-{next(_numbers)}.db"
        self.db = self.open()

    def patch(self, owner, name, **how):
        patcher = mock.patch.object(owner, name, **how)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def open(self) -> Database:
        db = Database(self.path)
        self.addCleanup(db.close)
        return db

    def window(self, kind, *args):
        window = kind(*args)
        self.addCleanup(window.deleteLater)
        return window

    def said(self) -> str:
        return self.told.call_args.args[2]


class TimeZone(Case):
    def test_a_new_journal_starts_on_this_pcs_zone(self):
        self.assertIn(home_zone.pc_zone(), home_zone.choices())
        home_zone.use("America/New_York")
        self.path = DATA / f"any-trader-{next(_numbers)}.db"
        self.assertEqual(self.open().setting("time_zone"), "America/New_York")

    def test_it_is_kept_with_the_journal_whatever_pc_opens_it(self):
        self.db.set_zone("Europe/London")
        self.db.close()
        home_zone.use("Asia/Tokyo")
        self.open()
        self.assertEqual(home_zone.name(), "Europe/London")

    def test_it_is_fixed_once_anything_is_logged(self):
        for log in (lambda: self.db.save_trade(Trade()), lambda: self.db.save_missed_read(MissedRead())):
            self.db.set_zone("Europe/London")
            log()
            with self.assertRaises(ValueError):
                self.db.set_zone("Asia/Tokyo")
            self.assertEqual((home_zone.name(), self.db.setting("time_zone")), ("Europe/London",) * 2)
            with self.db.conn:
                self.db.conn.execute("DELETE FROM trades")

    def test_an_unknown_zone_is_refused(self):
        with self.assertRaises(ValueError):
            self.db.set_zone("Mars/Olympus")
        self.assertEqual((home_zone.name(), self.db.setting("time_zone")), ("Australia/Sydney",) * 2)

    def test_a_windows_zone_without_a_city_gives_one_with_this_pcs_clock(self):
        clock = home_zone.datetime.now().astimezone().utcoffset()
        for unnamed in (b"", b"Etc/GMT+12"):   # as for “Pacific Time (British Columbia)” and “UTC-12:00”
            with mock.patch.object(home_zone.QTimeZone, "systemTimeZoneId", return_value=unnamed):
                found = home_zone.pc_zone()
            self.assertIn(found, home_zone.choices())
            self.assertEqual(home_zone.datetime.now(home_zone.ZoneInfo(found)).utcoffset(), clock)

    def test_a_change_that_could_not_be_saved_changes_nothing(self):
        reader = self.open()
        reader.conn.execute("BEGIN")
        reader.conn.execute("SELECT * FROM settings").fetchone()   # so that only the last step, the commit, fails
        self.db.conn.execute("PRAGMA busy_timeout = 0")
        with self.assertRaises(sqlite3.Error):
            self.db.set_zone("Europe/London")
        self.assertEqual(home_zone.name(), "Australia/Sydney")

    def test_a_second_window_that_is_still_on_the_old_zone_saves_nothing(self):
        first = self.open()
        self.db.set_zone("Europe/London")
        home_zone.use("Australia/Sydney")   # what the first window still has
        for log in (lambda: first.save_trade(Trade()), lambda: first.save_missed_read(MissedRead())):
            with self.assertRaisesRegex(ValueError, "another window"):
                log()
        self.assertFalse(first.has_records())

    def test_fills_from_before_the_clocks_changed_are_pointed_out(self):
        home_zone.use("Europe/London")
        def note(day: str) -> str:
            row = {"symbol": "MNQZ2026", "side": "Buy", "qty": "1", "price": "100", "time": f"{day} 15:00:00"}
            return fill_review.parse_payload({"fills": [row], "readAt": "2026-11-02T20:00:00Z",
                                            "timeZone": {"kind": "offset", "minutes": 0}}).zone_note
        self.assertIn("an hour out", note("2026-10-20"))   # a chart on UTC agrees with London only since 25 October
        self.assertNotIn("an hour out", note("2026-11-02"))

    def test_the_sessions_follow_the_markets(self):
        day = "2026-12-01"
        self.assertEqual(config.session_for("01:30", day), "New York")
        home_zone.use("America/New_York")
        self.assertEqual(config.session_for("09:30", day), "New York")

    def test_choosing_one(self):
        dialog = self.window(setup_view.TimeZoneDialog, self.db)
        dialog.picker.box.setEditText("nowhere")
        dialog._save()
        self.assertIn("Pick your time zone", self.said())
        self.assertEqual(home_zone.name(), "Australia/Sydney")
        dialog.picker.box.setEditText("america/new york")
        dialog._save()
        self.assertEqual(home_zone.name(), "America/New_York")


class Strategies(Case):
    def setUp(self):
        super().setUp()
        self.mine = self.db.add_strategy("Breakout")
        self.held = self.db.save_question(Question("Held on a close?", strategy_id=self.mine))
        self.trend = self.db.save_question(Question("Trend", "choice", ["With it", "Against it"]))
        self.trade = self.db.save_trade(Trade(strategy="Breakout", outcome="win", amount=10,
                                              checklist={str(self.held): 1, str(self.trend): 2}))

    def lines(self) -> list[str]:
        return answered_lines(self.db.questions(), self.db.trade(self.trade).checklist)

    def test_a_new_journal_has_none_and_asks_nothing(self):
        self.path = DATA / f"any-trader-{next(_numbers)}.db"
        db = self.open()
        self.assertEqual((db.strategies(), db.questions()), ([], []))

    def test_renaming_never_loses_an_answer(self):
        read = self.db.save_missed_read(MissedRead(setup="Breakout"))
        self.db.rename_strategy(self.mine, "Range break")
        self.db.save_question(Question("Closed outside?", strategy_id=self.mine, id=self.held))
        self.db.save_question(Question("Trend", "choice", ["With", "Against"], id=self.trend))
        self.assertEqual((self.db.trade(self.trade).strategy, self.db.missed_read(read).setup), ("Range break",) * 2)
        self.assertEqual(self.lines(), ["Trend  Against", "Closed outside?  Yes"])

    def test_an_archived_question_is_only_shown_where_it_was_answered(self):
        archived = replace(self.db.questions()[0], active=False)
        self.db.save_question(archived)
        self.assertNotIn(archived, asked(self.db.questions(), self.mine, {}))
        self.assertIn(archived, asked(self.db.questions(), self.mine, self.db.trade(self.trade).checklist))

    def test_saving_a_trade_again_keeps_its_archived_strategy_and_its_answers(self):
        self.db.set_strategy_active(self.mine, False)
        editor = self.window(journal_view.TradeEditor, self.db)
        editor.load(self.db.trade(self.trade))
        before = self.db.trade(self.trade)
        self.assertTrue(editor.save())
        self.assertEqual(self.db.trade(self.trade), before)
        editor.load(Trade())
        self.assertNotIn("Breakout", editor.strategy._buttons)

    def test_a_rename_is_followed_by_the_trade_being_edited(self):
        editor = self.window(journal_view.TradeEditor, self.db)
        editor.load(self.db.trade(self.trade))
        self.db.rename_strategy(self.mine, "Range break")
        editor.reload_strategies()
        self.assertEqual((editor.strategy.value()[0], editor.dirty), ("Range break", False))
        self.assertIn("Range break", editor.subtitle.text())

    def test_nothing_of_it_has_to_be_answered(self):
        editor = self.window(journal_view.TradeEditor, self.db)
        editor.load(Trade())
        editor._set_outcome("breakeven")
        self.assertTrue(editor.save(), self.told.call_args)
        self.assertEqual((editor.trade.strategy, editor.trade.checklist), ("", {}))

    def test_answering_on_the_trade_and_in_the_checklist(self):
        editor = self.window(journal_view.TradeEditor, self.db)
        editor.load(self.db.trade(self.trade))
        trend = next(q for q in self.db.questions() if q.id == self.trend)
        editor._keep_answers([trend], {trend.key: None})
        editor.open_checklist()
        self.addCleanup(editor.close_checklist)
        editor._checklist_win.choices[str(self.held)]._clicked(0)
        self.assertTrue(editor.save())
        self.assertEqual(self.db.trade(self.trade).checklist, {str(self.held): 0})

    def test_an_answered_question_keeps_its_kind_and_its_answers(self):
        dialog = self.window(strategies_view.QuestionDialog, self.db.questions()[0], 1)
        self.assertFalse(dialog.kind.isEnabled())
        dialog._options[0].clear()
        dialog._save()
        self.assertIn("not left empty", self.said())
        dialog._options[0].setText("With")
        dialog._add_option("Flat")
        dialog._save()
        self.assertEqual(dialog.question.options, ["With", "Against it", "Flat"])

    def test_an_answer_that_is_not_saved_yet_keeps_its_meaning_too(self):
        fresh = self.db.save_question(Question("Calm?"))
        editor = self.window(journal_view.TradeEditor, self.db)
        editor.load(self.db.trade(self.trade))
        self.assertEqual(editor.unsaved_answers(), set())
        editor._keep_answers([q for q in self.db.questions() if q.id == fresh], {str(fresh): 1})
        self.assertEqual(editor.unsaved_answers(), {str(fresh)})
        manager = self.window(strategies_view.QuestionManager, self.db, None, editor.unsaved_answers())
        self.assertEqual((manager.answered(str(fresh)), manager.answered(str(self.trend))), (1, 1))

    def test_the_names_that_are_refused(self):
        for name in ("", "other", "breakout", "x" * 41):
            self.assertTrue(strategies_view.name_problem(self.db, name), name)
        self.assertEqual(strategies_view.name_problem(self.db, "Breakout", self.mine), "")

    def test_plus_brings_an_archived_one_back(self):
        self.db.set_strategy_active(self.mine, False)
        row = self.window(strategies_view.StrategyRow, self.db)
        with mock.patch.object(QInputDialog, "getText", return_value=("breakout", True)):
            row._add()
        self.assertEqual((row.value()[0], [s.id for s in self.db.strategies()]), ("Breakout", [self.mine]))

    def test_the_managers(self):
        manager = self.window(strategies_view.StrategyManager, self.db)
        manager.name.setText("Pullback")
        manager._add()
        self.assertEqual(manager._current().name, "Pullback")
        manager._toggle_archive()
        self.assertEqual([s.name for s in self.db.strategies()], ["Breakout"])
        second = self.db.save_question(Question("Second", strategy_id=self.mine))
        questions = self.window(strategies_view.QuestionManager, self.db, self.db.strategies()[0])
        questions._reload(second)
        questions._move(-1)
        self.assertEqual([q.id for q in questions._questions()], [second, self.held])

    def test_the_stats_compare_the_answers(self):
        self.db.save_trade(Trade(outcome="loss", amount=4))
        trades, trend = self.db.trades(), next(q for q in self.db.questions() if q.id == self.trend)
        self.assertEqual([(label, s["net"]) for label, _value, s in stats.answer_breakdown(trades, trend)],
                         [("Against it", 10), ("Not answered", -4)])
        self.assertEqual([t.id for t in stats.filter_trades(trades, question=trend, answers=[2])], [self.trade])


class AnyRegion(Case):
    """Numbers as they are written in other countries, and a smaller screen."""
    NUMBERS = {"29875,25": 29875.25, "29.875,25": 29875.25, "29,875.25": 29875.25, "-2,5": -2.5, "0,125": 0.125,
               "1,08525": 1.08525, "1,250": 1250, "1,234,567": 1234567, "12,34,567.5": 1234567.5, "2.5": 2.5}

    def setUp(self):
        super().setUp()
        self.addCleanup(QLocale.setDefault, QLocale())
        QLocale.setDefault(QLocale(QLocale.German, QLocale.Germany))

    def test_a_comma_is_never_lost(self):
        for text, number in self.NUMBERS.items():
            self.assertEqual(config.parse_number(text), number, text)
        self.assertEqual([config.parse_number(t) for t in ("", "-", ",", "x", "2.5,")], [None, None, None, None, 2.5])
        self.assertEqual([config.parse_size(t) for t in ("50.000", "50,000", "1,5m", "1.500.000", "2500.50")],
                         [50_000, 50_000, 1_500_000, 1_500_000, 2500.5])

    def test_typed_in_a_trade(self):
        editor = self.window(journal_view.TradeEditor, self.db)
        editor.load(Trade())
        editor.rr_manual.setChecked(True)
        for box in (editor.amount, editor.entry, editor.rr, editor.risk, editor.contracts, editor.exits.runner.price):
            for text, number in {"80,5": 80.5, "80.5": 80.5}.items():
                box.clear()
                QTest.keyClicks(box, text)
                QTest.keyClick(box, Qt.Key_Return)
                self.assertTrue(box.hasAcceptableInput(), text)
                self.assertEqual(config.parse_number(box.text()), number)
        self.assertEqual(editor.amount_value(), 80.5)

    @unittest.skipUnless(price_reader.find_tesseract(), "Tesseract isn't installed")
    def test_a_screenshot_is_read_for_a_user_with_any_name(self):
        folder = DATA / "Łukasz 山"
        folder.mkdir()
        picture = QImage(500, 120, QImage.Format_Grayscale8)
        picture.fill(Qt.white)
        painter = QPainter(picture)
        painter.setFont(QFont("Arial", 40))
        painter.drawText(picture.rect(), Qt.AlignCenter, "29875")
        painter.end()
        picture.save(str(folder / "a.png"))
        found, path = price_reader.find_tesseract(), str(folder / "a.png")
        self.assertEqual([text for text, _ in price_reader._tesseract_lines(found, path)], ["29875"])
        self.assertEqual([w["text"] for w in time_reader._tesseract_words(found, path, "0123456789", "6")], ["29875"])

    def test_a_trade_with_much_to_say_keeps_the_window_as_wide_as_it_was(self):
        editor = self.window(journal_view.TradeEditor, self.db)
        editor.load(Trade())
        before = editor.minimumSizeHint().width()
        editor.load(self.db.trade(self.db.save_trade(Trade(
            symbol="Micro E-mini NASDAQ", trade_date="2026-09-30", trade_time="09:30", exit_time="10:05", outcome="win",
            amount=140, risk_amount=80, rr=2.5, quality=4, strategy="Other",
            strategy_other="A strategy with quite a long name of its own"))))
        self.assertEqual(editor.minimumSizeHint().width(), before)


class NothingIsMadeUp(Case):
    def test_a_trade_is_not_rated_until_you_rate_it(self):
        editor = self.window(journal_view.TradeEditor, self.db)
        editor.load(Trade())
        editor._set_outcome("breakeven")
        self.assertTrue(editor.save(), self.told.call_args)
        self.assertEqual(self.db.trade(editor.trade.id).quality, 0)
        unrated = self.db.trades()
        self.assertEqual(stats.stat_avg_quality(unrated, {}).value, stats.DASH)
        self.assertIsNone(stats.summarize(unrated)["avg_quality"])
        self.assertFalse(any(group for _label, group in stats.rating_groups(unrated)))
        self.db.save_trade(Trade(outcome="breakeven", quality=4))
        self.assertEqual(stats.summarize(self.db.trades())["avg_quality"], 4)

    def test_pressing_the_same_rating_again_takes_it_off(self):
        stars = self.window(widgets.StarRating)
        self.assertEqual((stars.value(), stars._label.text()), (0, "Not rated"))
        stars._stars.picked.emit(3.5)
        self.assertEqual(stars.value(), 3.5)
        stars._stars.picked.emit(3.5)
        self.assertEqual(stars.value(), 0)


class OpenForALongTime(Case):
    """What a form shows is still right after the journal changed around it."""

    def test_a_trade_keeps_its_symbol_when_that_is_renamed_or_archived(self):
        self.db.add_symbol("AAA")
        trade = self.db.save_trade(Trade(symbol="AAA"))
        view = self.window(journal_view.JournalView, self.db)
        view.open_trade(trade)
        for change, symbol in ((lambda: self.db.rename_symbol("AAA", "BBB"), "BBB"),
                               (lambda: self.db.set_symbol_active("BBB", False), "BBB")):
            change()
            view.reload_tags()
            self.assertEqual((view.editor.collect().symbol, view.editor.dirty), (symbol, False))

    def test_a_new_trade_left_open_overnight_is_todays(self):
        editor = self.window(journal_view.TradeEditor, self.db)
        editor.load(Trade(trade_date="2026-01-05", trade_time="09:30"))
        editor._keep_time()
        self.assertEqual(editor.collect().trade_date, Trade().trade_date)
        editor.load(Trade(trade_date="2026-01-05", trade_time="09:30"))
        editor.notes.setPlainText("started")
        editor._keep_time()
        self.assertEqual(editor.collect().trade_date, "2026-01-05")

    def test_a_new_missed_read_is_todays(self):
        view = self.window(missed_view.MissedView, self.db)
        view.editor.load(MissedRead(read_date="2026-01-05"))
        view.refresh()
        self.assertEqual(view.editor.collect().read_date, MissedRead().read_date)

    def test_discarded_changes_are_gone_from_the_form(self):
        self.patch(QMessageBox, "question", return_value=QMessageBox.Discard)
        view, missed = self.window(journal_view.JournalView, self.db), self.window(missed_view.MissedView, self.db)
        view.open_trade(self.db.save_trade(Trade(notes="saved")))
        missed.editor.load(self.db.missed_read(self.db.save_missed_read(MissedRead(notes="saved"))))
        for form in (view, missed):
            form.editor.notes.setPlainText("typed")
            self.assertTrue(form.confirm_leave())
            self.assertEqual((form.editor.collect().notes, form.editor.dirty), ("saved", False))

    def test_a_window_from_before_an_update_saves_nothing(self):
        with self.db.conn:
            self.db.conn.execute("PRAGMA user_version = 99")
        for save in (lambda: self.db.save_trade(Trade()), lambda: self.db.save_missed_read(MissedRead())):
            with self.assertRaisesRegex(ValueError, "newer version"):
                save()
        self.assertEqual((self.db.trades(), self.db.missed_reads()), ([], []))

    def test_a_busy_day_fits_on_the_screen(self):
        day = calendar_view.DayPopup(date(2026, 1, 5), [Trade(id=n) for n in range(40)], print, lambda: None)
        self.addCleanup(day.deleteLater)
        day.adjustSize()
        self.assertLess(day.height(), 700)


class NotSaved(Case):
    """A full disk, say: it is said, and what you typed is still there."""

    def test_a_trade_and_a_missed_read(self):
        warned = self.patch(QMessageBox, "warning")
        trade, read = self.window(journal_view.TradeEditor, self.db), self.window(missed_view.MissedEditor, self.db)
        trade.load(Trade())
        trade._set_outcome("breakeven")
        trade.notes.setPlainText("Kept")
        read.load(MissedRead(symbol="BTC"))
        read.notes.setPlainText("Kept")
        self.db.conn.execute("PRAGMA query_only = ON")
        for n, editor in enumerate((trade, read), start=1):
            self.assertFalse(editor.save())
            self.assertEqual((warned.call_count, editor.notes.toPlainText(), editor.dirty), (n, "Kept", True))

    def test_anything_else(self):
        warned = self.patch(QMessageBox, "warning")
        self.patch(sys, "excepthook", new=main.report_error)
        button = self.window(QPushButton)
        button.clicked.connect(lambda: self.db.conn.execute("INSERT INTO nowhere VALUES (1)"))
        button.click()
        button.click()   # at once: only logged
        self.assertEqual(warned.call_count, 1)
        self.assertIn("no such table: nowhere", warned.call_args.args[2])
        self.patch(main, "_report_after", new=0.0)
        button.click()
        self.assertEqual(warned.call_count, 2)

    def test_a_folder_that_can_not_be_written_to(self):
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)) as db:
            with self.assertRaises(sqlite3.OperationalError) as read_only:
                db.execute("DELETE FROM trades")
        for error in (read_only.exception, PermissionError(13, "Access is denied")):
            self.assertIn(str(config.DATA_DIR), main.why_not(error))
        self.assertEqual(main.why_not(ValueError("Plain words.")), "Plain words.")


class FirstRun(Case):
    def test_everything_can_be_skipped(self):
        self.assertTrue(setup_view.WelcomeDialog.wanted(self.db))
        before = self.db.accounts(), home_zone.name()
        self.window(setup_view.WelcomeDialog, self.db).reject()
        self.assertFalse(setup_view.WelcomeDialog.wanted(self.db))
        self.assertEqual(((self.db.accounts(), home_zone.name()), self.db.strategies()), (before, []))

    def test_what_was_filled_in_is_there(self):
        dialog = self.window(setup_view.WelcomeDialog, self.db)
        dialog.picker.box.setEditText("Europe/Berlin")
        dialog.account.setText("Main")
        dialog.size.setText("lots")
        dialog.strategy.setText("Breakout")
        dialog._start()
        self.assertIn("account size", self.said())
        self.assertEqual((home_zone.name(), self.db.strategies()), ("Australia/Sydney", []))
        dialog.size.setText("50k")
        dialog._start()
        self.assertEqual(home_zone.name(), "Europe/Berlin")
        self.assertEqual((self.db.accounts()[0].name, self.db.accounts()[0].size), ("Main", 50_000))
        self.assertEqual([s.name for s in self.db.strategies()], ["Breakout"])
        self.assertFalse(setup_view.WelcomeDialog.wanted(self.db))

    def test_not_on_a_journal_that_has_something(self):
        self.db.save_missed_read(MissedRead())
        self.assertFalse(setup_view.WelcomeDialog.wanted(self.db))

    def test_an_empty_journal_explains_itself(self):
        view = self.window(journal_view.JournalView, self.db)
        self.assertIn("Your journal is empty", view.list_empty.text())
        self.db.save_trade(Trade(trade_date="2020-01-01"))
        view._load_list()
        self.assertIn("No trades this month", view.list_empty.text())


class Export(Case):
    def test_text_a_spreadsheet_would_run_is_not_a_formula(self):
        self.db.save_trade(Trade(outcome="loss", amount=-4, notes="-waited for the pullback", other_reason="=1+1"))
        out = DATA / f"export-{next(_numbers)}.csv"
        self.db.export_csv(str(out))
        with out.open(newline="", encoding="utf-8-sig") as f:
            (row,) = csv.DictReader(f)
        self.assertEqual((row["notes"], row["other"], row["amount"]), ("'-waited for the pullback", "'=1+1", "-4.0"))


if __name__ == "__main__":
    unittest.main()
