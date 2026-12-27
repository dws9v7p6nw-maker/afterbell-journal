"""Audit fixes: how long a trade held over days was held (B2, layout 2: trades.exit_days), a CSV row that leaves out its
empty last cells (B3), the journal's own day for an Orders picture, and an Orders picture from TradingView in another
language (F2).

Run (from anywhere):
    python -I -B -X utf8 -m unittest discover -s tests -p "test_audit_bugs_b.py" -v

Nothing here opens the live journal: the data folder is a temporary one, chosen before any app module is imported (see
test_fill_review_dialog, which test_open_trades imports first), and every journal is a new file inside it.
"""
from __future__ import annotations

import contextlib
import itertools
import sqlite3
import sys
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
for _p in (str(TESTS), str(TESTS.parent)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import test_open_trades as opened  # noqa: E402  (first: it sets the data folder and the one QApplication)
import test_orders_shot as shots  # noqa: E402  (only its picture drawing: none of its tests run from here)

import db  # noqa: E402
import fill_review as fs  # noqa: E402
import home_zone  # noqa: E402
import journal_view  # noqa: E402
import orders_shot as osh  # noqa: E402
import orders_shot_view as osv  # noqa: E402
import trade_import as ti  # noqa: E402
from db import Database, Trade, TradeImage  # noqa: E402

setUpModule, tearDownModule = opened.setUpModule, opened.tearDownModule
_numbers = itertools.count(1)

HEADER = "Account,Instrument,Direction,Size,Opened,Closed,Entry Price,Exit Price,Net P/L,Comment"
# Long 1 MNQ from 10:00 on 1 Dec to 12:00 on 2 Dec: held 26 hours. The row has no Comment cell at all (9 cells under
# 10 column names), as some exporters write an empty last cell.
HELD_A_DAY = "A1,MNQZ6,Long,1,2026-12-01 10:00:00,2026-12-02 12:00:00,25600,25700,200"
MAPPING = {"kind": "trades",
           "cols": {"symbol": "Instrument", "date": "Opened", "side": "Direction", "qty": "Size",
                    "entry_price": "Entry Price", "exit_price": "Exit Price", "exit_date": "Closed", "pnl": "Net P/L",
                    "account": "Account"},
           "day_first": False}


class HeldOverDays(opened.Case):
    """B2: a trade keeps how many days after its entry date it was closed, so its duration is right."""

    def imported(self, *rows: str) -> Trade:
        table = ti.read_table("\n".join((HEADER, *rows)) + "\n", name="export.csv")
        self.assertEqual(table.problems, [])
        zone = home_zone.name()   # the file's times are the journal's: nothing is moved
        pv = ti.preview(table, "generic", self.db, zone=ti.Zone(zone), mapping=dict(MAPPING, zone=zone))
        account = self.db.accounts()[0].id
        saved = ti.save(self.db, pv.candidates, {"A1": account}, backup=False)
        self.assertEqual((len(saved.trade_ids), saved.failed), (1, []))
        return self.db.trade(saved.trade_ids[0])

    def editor(self, t: Trade) -> journal_view.TradeEditor:
        editor = journal_view.TradeEditor(self.db)
        self.addCleanup(editor.deleteLater)
        editor.load(t)
        return editor

    def test_a_trade_held_a_day_and_two_hours_is_26_hours(self):
        t = Trade(trade_time="10:00", exit_time="12:00", exit_days=1)
        self.assertEqual((t.duration_minutes, t.duration_label), (26 * 60, "26h"))
        self.assertEqual(Trade(trade_time="23:00", exit_time="01:00", exit_days=1).duration_minutes, 120)
        self.assertEqual(Trade(trade_time="10:00", exit_time="09:30", exit_days=3).duration_minutes, 3 * 1440 - 30)
        # without the days (a trade typed in, or from before layout 2): an earlier exit is still the next day
        self.assertEqual(Trade(trade_time="23:00", exit_time="01:00").duration_minutes, 120)
        self.assertEqual(Trade(trade_time="10:00", exit_time="12:00").duration_minutes, 120)

    def test_an_imported_trade_held_overnight_and_more_shows_26h(self):
        t = self.imported(HELD_A_DAY)
        self.assertEqual((t.trade_date, t.trade_time, t.exit_time, t.exit_days), ("2026-12-01", "10:00", "12:00", 1))
        self.assertEqual(t.duration_label, "26h")
        self.assertEqual(self.db.conn.execute("SELECT exit_days FROM trades WHERE id = ?", (t.id,)).fetchone()[0], 1)

    def test_a_same_day_import_has_no_days(self):
        t = self.imported("A1,MNQZ6,Long,1,2026-12-01 10:00:00,2026-12-01 12:30:00,25600,25700,200,")
        self.assertEqual((t.exit_days, t.duration_label), (0, "2h 30m"))

    def test_it_keeps_its_days_when_it_is_edited_and_saved_again(self):
        t = self.imported(HELD_A_DAY)
        editor = self.editor(t)
        self.assertIn("26H", editor.time_label.text().upper())   # the editor shows how long it really ran
        editor.notes.setPlainText("held through the night")   # an edit that has nothing to do with the times
        self.assertTrue(editor.save(), opened.dialogs.BOXES[-1:])
        again = self.db.trade(t.id)
        self.assertEqual((again.notes, again.exit_days, again.duration_label), ("held through the night", 1, "26h"))
        # A new exit time keeps the days: one hour later is 27 hours
        editor = self.editor(again)
        editor.exit_time.setText("1:00 pm")
        self.assertTrue(editor.save(), opened.dialogs.BOXES[-1:])
        again = self.db.trade(t.id)
        self.assertEqual((again.exit_time, again.exit_days, again.duration_label), ("13:00", 1, "27h"))
        # and no exit time at all leaves no days behind
        editor = self.editor(again)
        editor.exit_time.setText("")
        self.assertTrue(editor.save(), opened.dialogs.BOXES[-1:])
        self.assertEqual((self.db.trade(t.id).exit_days, self.db.trade(t.id).duration_label), (0, ""))

    def test_the_days_only_mean_something_with_an_exit_time(self):
        trade_id = self.db.save_trade(Trade(trade_date="2026-12-01", trade_time="10:00", exit_time="", exit_days=2,
                                            symbol="MNQ", outcome="win", amount=10.0))
        self.assertEqual(self.db.trade(trade_id).exit_days, 0)


def _next_day(order: tuple, time: str) -> tuple:
    """The same order, done at `time` on the day after test_tracking.DAY (2026-12-03)."""
    return order[:5] + (datetime.fromisoformat(f"2026-12-04 {time}"),) + order[6:]


# test_open_trades' trade (long 2 MGC at 4100 at 09:00 on 3 Dec), its two exits the next morning: out at 09:30 on 4 Dec,
# held 24 hours 30 minutes.
OUT_1, OUT_2 = _next_day(opened.OUT_1, "09:20:00"), _next_day(opened.OUT_2, "09:30:00")
CLOSED_NEXT_DAY = [opened.ENTRY, _next_day(opened.TARGET_GONE, "09:20:00"), _next_day(opened.STOP_GONE, "09:30:00"),
                   OUT_1, OUT_2]
HELD = 24 * 60 + 30


class ClosedOverDays(opened.FileCase):
    """B2: every way a trade gets its exit (a file or a screenshot closing one that is still open, a screenshot making
    it) keeps the days it was held, so a trade held over a day doesn't show half an hour."""

    def read_next_day(self, orders):
        with mock.patch("test_tracking.DAY", "2026-12-04"):   # the screenshot is sent the next afternoon
            return self.bring(orders)

    def assertHeld(self, t: Trade):
        opened.Case.assertClosed(self, t)
        self.assertEqual((t.trade_date, t.trade_time, t.exit_time, t.exit_days), ("2026-12-03", "09:00", "09:30", 1))
        self.assertEqual(t.duration_minutes, HELD)

    def test_a_csv_file_closes_a_trade_still_open_the_next_day(self):
        for route in (opened.files.tradovate_fills, opened.files.tradovate_orders, opened.files.generic_trades):
            with self.subTest(route.__name__):
                super().setUp()   # a fresh journal
                tid = self.opened().id
                pv = self.preview(route, CLOSED_NEXT_DAY)
                (c,) = pv.candidates
                self.assertIsNotNone(c.update.closes, c.update.nothing)
                saved = ti.save(self.db, pv.candidates, backup=False, updates=[c.update])
                self.assertEqual(saved.closed_ids, [tid])
                self.assertHeld(self.db.trade(tid))

    def test_a_sync_closes_a_trade_still_open_the_next_day(self):
        tid = self.opened().id
        self.read_next_day(CLOSED_NEXT_DAY)
        self.assertEqual(self.only().id, tid)
        self.assertHeld(self.only())

    def test_a_trade_made_by_a_screenshot_held_over_a_day(self):
        self.read_next_day(CLOSED_NEXT_DAY)
        self.assertHeld(self.only())

    def test_the_review_changing_an_exit_time_changes_its_days_too(self):
        tid = self.db.save_trade(Trade(trade_date="2026-12-03", trade_time="09:00", exit_time="09:10", symbol="MGC",
                                       outcome="win", amount=150.0, entry_price=4100.0, contracts=2.0))
        (trip,) = fs.round_trips(*(lambda p: (p.fills, p.orders))(fs.parse_payload(opened.payload(CLOSED_NEXT_DAY))))
        fs.apply(self.db, tid, trip, {"exit_time", "exit_price"})
        t = self.db.trade(tid)
        self.assertEqual((t.exit_time, t.exit_days, t.duration_minutes), ("09:30", 1, HELD))


class LayoutTwo(unittest.TestCase):
    """B2's new column, through the real update path (Database._migrate): a journal of layout 1 with trades in it is
    brought up to layout 2 with every row kept, after a checked copy of it."""

    def setUp(self):
        self.folder = opened.dialogs.WORK / f"layout-{next(_numbers)}"
        self.folder.mkdir()
        self.path = self.folder / "journal.db"

    def layout_one(self) -> dict[str, int]:
        """A journal as layout 1 made it (made here, then without layout 2's column): trades, screenshots, a missed
        read. Returns what each table holds."""
        journal = Database(self.path)
        for n, (entry, exit_) in enumerate((("09:30", "10:15"), ("23:00", "01:00"), ("14:00", ""))):
            journal.save_trade(Trade(symbol="MNQ", trade_date=f"2026-12-0{n + 1}", trade_time=entry, exit_time=exit_,
                                     outcome="win", amount=100.0 + n, images=[TradeImage(f"shot-{n}.png")]))
        journal.save_missed_read(db.MissedRead(read_date="2026-11-03"))
        journal.close()
        with contextlib.closing(sqlite3.connect(self.path)) as raw, raw:
            if "exit_days" in {r[1] for r in raw.execute("PRAGMA table_info(trades)")}:
                raw.execute("ALTER TABLE trades DROP COLUMN exit_days")
            raw.execute("PRAGMA user_version = 1")
        with contextlib.closing(sqlite3.connect(self.path)) as raw:
            counts = {name: raw.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0] for name, in raw.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")}
        self.assertEqual((counts["trades"], counts["trade_images"], counts["missed_reads"]), (3, 3, 1))
        return counts

    def test_layout_2_is_the_one_this_version_makes(self):
        self.assertEqual(db.SCHEMA_VERSION, 2)
        self.assertEqual(db.MIGRATIONS[2], ("ALTER TABLE trades ADD COLUMN exit_days INTEGER NOT NULL DEFAULT 0",))
        journal = Database(self.path)
        self.addCleanup(journal.close)
        self.assertEqual(journal.conn.execute("PRAGMA user_version").fetchone()[0], 2)
        columns = [r[1] for r in journal.conn.execute("PRAGMA table_info(trades)")]
        self.assertEqual(columns[-1], "exit_days", "last, where the update's step puts it too")

    def test_a_journal_of_layout_1_with_trades_comes_up_to_layout_2_with_every_row(self):
        before = self.layout_one()
        journal = Database(self.path)
        self.addCleanup(journal.close)
        self.assertEqual(journal.conn.execute("PRAGMA user_version").fetchone()[0], 2)
        self.assertIn("exit_days", journal._columns("trades"))
        self.assertEqual(journal._row_counts(), before)
        trades = sorted(journal.trades(), key=lambda t: t.trade_date)
        self.assertEqual([(t.exit_days, t.duration_label, len(t.images)) for t in trades],
                         [(0, "45m", 1), (0, "2h", 1), (0, "", 1)])   # as they were: an earlier exit is the next day
        with contextlib.closing(sqlite3.connect(self.folder / "journal.backup-v1.db")) as copy:   # the copy from before
            self.assertEqual(copy.execute("PRAGMA user_version").fetchone()[0], 1)
            self.assertEqual(copy.execute("SELECT COUNT(*) FROM trades").fetchone()[0], 3)
        # and the trades go on being saved with the new column
        t = trades[0]
        t.exit_days = 1
        journal.save_trade(t)
        self.assertEqual(journal.trade(t.id).duration_label, "24h 45m")


class ShortRows(unittest.TestCase):
    """B3: a row that leaves out its empty last cells is a row of the table, not "has 9 columns, the header has 10"."""

    def test_a_row_without_its_empty_last_cells_is_read(self):
        t = ti.read_table(f"{HEADER}\n{HELD_A_DAY}\n", name="export.csv")
        self.assertEqual(t.problems, [])
        self.assertEqual(len(t.rows), 1)
        self.assertEqual((t.rows[0].cells["net p/l"], t.rows[0].cells["comment"]), ("200", ""))
        self.assertEqual(t.rows[0].text, HELD_A_DAY)   # what the row said, as it said it

    def test_a_row_of_a_few_cells_is_still_a_problem(self):
        t = ti.read_table(f"{HEADER}\n{HELD_A_DAY}\nTotal,200\n", name="export.csv")
        self.assertEqual(len(t.rows), 1)
        self.assertEqual([(p.line, p.reason) for p in t.problems], [(3, "has 2 columns, the header has 10")])

    def test_a_row_with_more_cells_than_the_header_is_still_a_problem(self):
        t = ti.read_table(f"{HEADER}\n{HELD_A_DAY},x,y\n", name="export.csv")
        self.assertEqual([(p.line, p.reason) for p in t.problems], [(2, "has 11 columns, the header has 10")])


def word(text: str) -> osh.Word:
    return osh.Word(text, 95.0, 0, 0, 10, 10)


class CommaDecimals(unittest.TestCase):
    """F2: a number written with a comma for its decimals (TradingView in German, Spanish...) is marked with why,
    never read as another number."""

    def test_a_comma_decimal_is_marked_with_what_to_do(self):
        for text in ("29.875,25", "4100,5", "6.012,25", "4100,25"):
            with self.subTest(text):
                cell = osh.check_cell("price", [word(text)], shots.TODAY)
                self.assertEqual((cell.text, cell.doubt), (text, osh.COMMA_DECIMAL))
                self.assertIn("English", cell.doubt)
                self.assertIsNone(osh.parse_float(text))
        # a comma that is neither: still marked to check, and never turned into a number either
        for text in ("1,12345", "26,60975"):
            with self.subTest(text):
                self.assertIn("doesn't read as a number", osh.check_cell("price", [word(text)], shots.TODAY).doubt)
                self.assertIsNone(osh.parse_float(text))

    def test_english_numbers_read_as_before(self):
        self.assertEqual(osh.parse_float("4,210.5"), 4210.5)
        self.assertEqual(osh.parse_float("25,600"), 25600.0)
        self.assertEqual(osh.parse_float("2"), 2.0)
        self.assertEqual(osh.check_cell("price", [word("26,609.75")], shots.TODAY).doubt, "")

    def test_orders_that_never_filled_give_no_wrong_price(self):
        headers = ["Symbol", "Side", "Type", "Qty", "Limit Price", "Stop Price", "Status", "Placing Time", "Order ID"]
        rows = [[osh.Cell(t) for t in r] for r in (
            ["CME_MINI:MNQZ2026", "Sell", "Limit", "1", "26.609,75", "", "Cancelled", "2026-12-10 21:44:57", "3919819332"],
        )]
        plan = osh.unfilled_plan([osh.Picture("Pasted screenshot", None, headers, rows)])
        self.assertIsNone(plan["entry"])   # not 26.60975

    def dialog(self):
        headers = ["Symbol", "Side", "Type", "Qty", "Fill Price", "Status", "Order ID"]
        pic = osh.Picture("Pasted screenshot", None, headers, [[
            osh.Cell("CME_MINI:MNQZ2026"), osh.Cell("Sell"), osh.Cell("Market"), osh.Cell("1"),
            osh.Cell("26.582,50", osh.COMMA_DECIMAL), osh.Cell("Filled"), osh.Cell("3911")]])
        dialog = osv.OrdersShotDialog(None, shots.TODAY, pictures=[pic])
        self.addCleanup(dialog.deleteLater)
        col = [dialog.table.horizontalHeaderItem(j).text() for j in range(dialog.table.columnCount())].index("Fill Price")
        return dialog, pic, pic.rows[0][4], col

    def test_in_the_window_it_must_be_typed_again_with_a_full_stop(self):
        dialog, pic, cell, col = self.dialog()
        dialog.table.setCurrentCell(0, col)
        dialog.mark_checked()                       # "it is right" doesn't make it a number
        self.assertEqual((cell.checked, cell.open_doubt), (False, osh.COMMA_DECIMAL))
        dialog.table.item(0, col).setText("26.582,50")   # typed the same way: still marked
        self.assertEqual((cell.checked, cell.open_doubt), (False, osh.COMMA_DECIMAL))
        dialog.table.item(0, col).setText("26582.50")
        self.assertEqual((cell.text, cell.checked, cell.open_doubt), ("26582.50", True, ""))
        self.assertEqual(pic.doubts(), 0)


class TheJournalsDay(unittest.TestCase):
    """An Orders picture's times without a date are on the journal's own day (home_zone), not this PC's."""

    def test_the_window_uses_the_journals_day(self):
        with mock.patch.object(home_zone, "today", return_value=date(2030, 1, 2)):
            dialog = osv.OrdersShotDialog(None)
        self.addCleanup(dialog.deleteLater)
        self.assertEqual(dialog.today, date(2030, 1, 2))

    @shots.needs_tesseract
    def test_a_picture_is_read_on_the_journals_day(self):
        seen = []
        real = osh.check_cell
        with mock.patch.object(home_zone, "today", return_value=date(2030, 1, 2)), \
                mock.patch.object(osh, "check_cell", side_effect=lambda k, w, today: seen.append(today) or real(k, w, today)):
            pic = osh.read_picture(shots.orders_picture(rows=shots.ORDERS[:2]), "orders.png")
        self.assertEqual(pic.error, "")
        self.assertTrue(seen)
        self.assertEqual(set(seen), {date(2030, 1, 2)})


GERMAN_HEADERS = [("Symbol", 20, "l"), ("Seite", 300, "l"), ("Typ", 400, "l"), ("Menge", 620, "r"),
                  ("Limitpreis", 760, "r"), ("Stopppreis", 880, "r"), ("Ausführungspreis", 1040, "r"),
                  ("Status", 1300, "l"), ("Platzierungszeit", 1420, "l"), ("Auftrags-ID", 1640, "l"),
                  ("Hebel", 1900, "r")]
GERMAN_ORDERS = [("COMEX:GCG2027", "Verkaufen", "Limit", "2", "4.210,5", "", "4.210,5", "Ausgeführt",
                  "2026-12-09 09:05:22", "4062576299", "10x"),
                 ("COMEX:GCG2027", "Kaufen", "Markt", "1", "", "", "4.201,3", "Ausgeführt", "2026-12-09 09:08:28",
                  "4062576434", "10x")]


class AnotherLanguage(unittest.TestCase):
    """F2: only TradingView in English can be read. A picture of its Orders panel in another language says so,
    instead of that no Orders table was found."""

    def line(self, *texts: str) -> list[osh.Word]:
        return [osh.Word(t, 90.0, 100 * i, 0, 100 * i + 60, 12) for i, t in enumerate(texts)]

    def test_column_names_in_other_languages_are_known(self):
        for line in (("Symbol", "Seite", "Typ", "Menge", "Limitpreis"), ("Símbolo", "Lado", "Tipo", "Cantidad"),
                     ("Symbole", "Côté", "Type", "Quantité", "Prix"), ("Simbolo", "Lato", "Tipo", "Quantità")):
            with self.subTest(line[1]):
                self.assertTrue(osh.looks_foreign([self.line(*line)]))

    def test_english_and_ordinary_text_is_not_taken_for_another_language(self):
        for line in (("Symbol", "Side", "Type", "Qty", "Status"), ("MNQ1!", "26,713.00", "+0.45%"),
                     ("Tipo", "something", "else")):
            with self.subTest(line[0]):
                self.assertFalse(osh.looks_foreign([self.line(*line)]))

    @shots.needs_tesseract
    def test_a_german_orders_picture_says_to_switch_tradingview_to_english(self):
        pic = osh.read_picture(shots.orders_picture(rows=GERMAN_ORDERS, headers=GERMAN_HEADERS), "orders.png",
                               shots.TODAY)
        self.assertEqual(pic.error, osh.NOT_ENGLISH)
        self.assertIn("English", pic.error)
        dialog = osv.OrdersShotDialog(None, shots.TODAY, pictures=[pic])   # where you see it
        self.addCleanup(dialog.deleteLater)
        self.assertEqual(dialog.picture_note.text(), osh.NOT_ENGLISH)
        self.assertFalse(dialog.go.isEnabled())

    @shots.needs_tesseract
    def test_a_picture_without_a_table_still_says_so(self):
        img = shots.QImage(800, 300, shots.QImage.Format_RGB32)
        img.fill(shots.QColor("#131313"))
        self.assertEqual(osh.read_picture(img, "chart.png", shots.TODAY).error, osh.NO_TABLE)


if __name__ == "__main__":
    unittest.main()
