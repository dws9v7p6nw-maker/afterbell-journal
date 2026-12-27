"""A screenshot pasted into a trade (journal_view.TradeEditor._add_image -> main.MainWindow.paste_orders_picture): when
it shows TradingView's Orders table, the whole trade comes from it the way the screenshot import makes one, through Screenshot's own code
and the same review. A chart picture keeps the price and time readers.
The two pictures in samples/orders_shots are drawn like TradingView's Tradovate Orders table at 3440 px (100 %); their
.json has the cells and the message that belongs to them, so the picture's trade can be held against Screenshot's.
Tests that read a picture are skipped when Tesseract isn't installed. The data folder is a fresh temp folder.
Run:  python -I -B -X utf8 -m unittest discover -s tests -p "test_paste_orders.py" -v
"""
from __future__ import annotations

import atexit
import json
import os
import shutil
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

CODE = Path(__file__).resolve().parents[1]
_TEMP_ROOT = Path(tempfile.gettempdir()).resolve()
if "config" not in sys.modules:
    WORK = Path(tempfile.mkdtemp(prefix="tj-paste-orders-")).resolve()
    os.environ["TRADING_JOURNAL_DIR"] = str(WORK)
    os.environ["RECAP_JOURNAL_DIR"] = str(WORK)
    atexit.register(shutil.rmtree, str(WORK), True)
for folder in (CODE, CODE / "tests"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import config  # noqa: E402
import home_zone  # noqa: E402

assert _TEMP_ROOT in Path(config.DATA_DIR).resolve().parents, "refusing to run: the data folder isn't a temp folder"

from PySide6.QtCore import QSize  # noqa: E402
from PySide6.QtGui import QImage, QPixmap  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

APP = QApplication.instance() or QApplication(["test_paste_orders"])

import fill_review as fs  # noqa: E402
import orders_shot as osh  # noqa: E402

SAMPLES = CODE / "tests" / "samples" / "orders_shots"
needs_tesseract = unittest.skipUnless(osh.find_tesseract() is not None, "Tesseract isn't installed")


def sample(name: str) -> tuple[QImage, dict]:
    return QImage(str(SAMPLES / f"{name}.png")), json.loads((SAMPLES / f"{name}.json").read_text(encoding="utf-8"))


def trades(payload: dict) -> list[tuple]:
    """What Screenshot's code makes of a message: each position's entries, exits, stop and take profit."""
    parsed = fs.parse_payload(payload)
    trips = fs.round_trips(parsed.fills, parsed.orders)
    out = []
    for t in trips:
        planned = fs.planned_prices(t, trips, parsed.orders)
        out.append((t.contract, t.direction, [(e.qty, e.price, e.at.time()) for e in t.entries],
                    [(x.qty, x.price, x.at.time()) for x in t.exits],
                    planned.prices.get("stop_price", (None,))[0], planned.prices.get("target_price", (None,))[0]))
    return out


class Window(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import main as tj_main
        cls.main = tj_main
        cls.win = tj_main.MainWindow()
        cls.addClassCleanup(cls.win.deleteLater)

    def test_the_editor_hands_every_new_picture_to_the_window(self):
        self.assertEqual(self.win.journal.editor.orders_picture, self.win.paste_orders_picture)

    def test_a_picture_that_made_the_trade_isnt_added_to_the_open_one(self):
        editor = self.win.journal.editor
        before = len(editor._images)
        with mock.patch.object(editor, "orders_picture", return_value=True), \
                mock.patch.object(editor, "read_prices") as prices, mock.patch.object(editor, "read_times") as times:
            editor._add_image(("image", None), QPixmap(20, 20))
        self.assertEqual(len(editor._images), before)
        prices.assert_not_called()
        times.assert_not_called()

    def test_a_chart_picture_still_gets_the_price_and_time_readers(self):
        editor = self.win.journal.editor
        before = len(editor._images)
        with mock.patch.object(editor, "orders_picture", return_value=False), \
                mock.patch.object(editor, "read_prices") as prices, mock.patch.object(editor, "read_times") as times:
            editor._add_image(("image", None), QPixmap(20, 20))
        self.assertEqual(len(editor._images), before + 1)
        prices.assert_called_once_with(auto=True)
        times.assert_called_once_with(auto=True)
        editor._images.pop()

    def test_no_orders_table_leaves_the_picture_to_the_chart_readers(self):
        with mock.patch.object(osh, "read_picture", return_value=osh.Picture("p", error=osh.NO_TABLE)), \
                mock.patch.object(osh, "find_tesseract", return_value="tesseract"), \
                mock.patch.object(self.win, "review_fills") as review:
            self.assertFalse(self.win.paste_orders_picture(QImage(10, 10, QImage.Format_RGB32)))
        review.assert_not_called()

    def test_orders_in_another_language_say_why_nothing_came_of_them(self):
        with mock.patch.object(osh, "read_picture", return_value=osh.Picture("p", error=osh.NOT_ENGLISH)), \
                mock.patch.object(osh, "find_tesseract", return_value="tesseract"), \
                mock.patch.object(QMessageBox, "information") as told, \
                mock.patch.object(self.win, "review_fills") as review:
            self.assertFalse(self.win.paste_orders_picture(QImage(10, 10, QImage.Format_RGB32)))
        told.assert_called_once_with(self.win, "Orders screenshot", osh.NOT_ENGLISH)
        review.assert_not_called()
        with mock.patch.object(osh, "read_picture", return_value=osh.Picture("p", error=osh.NO_TABLE)), \
                mock.patch.object(osh, "find_tesseract", return_value="tesseract"), \
                mock.patch.object(QMessageBox, "information") as told:   # a chart: nothing to say, the readers go on
            self.assertFalse(self.win.paste_orders_picture(QImage(10, 10, QImage.Format_RGB32)))
        told.assert_not_called()

    def test_readings_to_check_are_shown_next_to_the_picture_first(self):
        marked = osh.Picture("p", headers=["Symbol", "Status"], rows=[[osh.Cell("MNQZ2026", doubt="check it"),
                                                                       osh.Cell("Filled")]])
        shown = mock.MagicMock()
        shown.payload = {"source": "screenshot", "fills": [{"x": 1}]}
        with mock.patch.object(osh, "read_picture", return_value=marked), \
                mock.patch.object(osh, "find_tesseract", return_value="tesseract"), \
                mock.patch.object(self.main, "OrdersShotDialog", return_value=shown) as dialog, \
                mock.patch.object(self.main, "bring_to_front"), \
                mock.patch.object(self.win, "review_fills") as review:
            self.assertTrue(self.win.paste_orders_picture(QImage(10, 10, QImage.Format_RGB32)))
        self.assertEqual(dialog.call_args.kwargs["pictures"], [marked])
        [(payload,), _] = review.call_args
        self.assertEqual(payload["fills"], [{"x": 1}])
        self.assertTrue(payload["screenshot"].startswith("data:image/png;base64,"))
        self.assertFalse(self.win._importing)

    def test_orders_that_never_filled_fill_in_the_trade_being_edited(self):
        headers = ["Symbol", "Side", "Type", "Qty", "Limit Price", "Stop Price", "Status", "Placing Time", "Order ID"]
        pic = osh.Picture("p", headers=headers, rows=[[osh.Cell(t) for t in r] for r in (
            ["CME_MINI:MNQZ2026", "Sell", "Limit", "1", "26,709.75", "", "Cancelled", "2026-12-10 21:44:57", "3919819332"],
            ["CME_MINI:MNQZ2026", "Buy", "Stop Loss", "1", "", "26,748.50", "Cancelled", "2026-12-10 21:44:57",
             "3919819333"])])
        import orders_shot_view as osv

        def continue_at_once(dialog):
            self.assertEqual(dialog.go.text(), "Fill in the trade")
            dialog.zone.setCurrentIndex(dialog.zone.findData("Australia/Sydney"))
            dialog._continue()
            return 1
        editor = self.win.journal.editor
        editor.load(self.main.Trade())
        with mock.patch.object(osh, "read_picture", return_value=pic),                 mock.patch.object(osh, "find_tesseract", return_value="tesseract"),                 mock.patch.object(osv.OrdersShotDialog, "exec", continue_at_once),                 mock.patch.object(self.main, "bring_to_front"),                 mock.patch.object(self.win, "review_fills") as review:
            self.assertTrue(self.win.paste_orders_picture(QImage(20, 20, QImage.Format_RGB32)))
        review.assert_not_called()
        self.assertEqual((editor.entry.text(), editor.stop.text(), editor.contracts.text()), ("26709.75", "26748.5", "1"))
        self.assertEqual(editor.contract.text(), "MNQZ2026")
        self.assertIn("Order never filled", editor.notes.toPlainText())
        self.assertEqual(len(editor._images), 1)
        self.assertIsNone(editor.trade.id)   # nothing saved
        # ...until Save trade, which keeps the picture with it (it used to fail: the picture wasn't kept to save)
        editor._set_outcome("win")
        editor.amount.setText("0")
        with mock.patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            self.assertTrue(editor.save())
        saved = self.win.db.trade(editor.trade.id)
        self.assertEqual([saved.symbol, saved.contract, len(saved.images)], ["MNQ", "MNQZ2026", 1])
        shot = config.SHOTS_DIR / saved.images[0].filename
        self.assertTrue(shot.is_file())
        self.assertEqual(QImage(str(shot)).size(), QImage(20, 20, QImage.Format_RGB32).size())
        self.win.db.delete_trade(saved.id)
        editor.load(self.main.Trade())

    def test_what_a_never_filled_order_puts_in_the_trade_form(self):
        """Your own symbol for its market, the contract it names, its prices and size, and when it was placed, moved
        from the picture's zone to your home zone (Sydney here). Nothing saved."""
        def plan(symbol, placed="2026-12-10 21:44:57"):
            return {"symbol": symbol, "side": "Sell", "type": "Limit", "qty": 1.0, "entry": 26709.75, "stop": 26748.5,
                    "target": None, "placed": placed, "statuses": "2 Cancelled"}   # as unfilled_plan makes it

        editor = self.win.journal.editor
        home = home_zone._zone
        home_zone.use("Australia/Sydney")    # the times below are moved to it, whatever this PC's zone is
        self.addCleanup(setattr, home_zone, "_zone", home)
        for case, given, zone, symbols, expected in (
                ("your own symbol for the market, and its contract", plan("CME_MINI:MNQZ2026"), "America/New_York",
                 ["Micro Gold (COMEX)", "Micro E-mini NASDAQ (MNQ)"],
                 {"symbol": "Micro E-mini NASDAQ (MNQ)", "contract": "MNQZ2026", "date": date(2026, 12, 11),
                  "time": "13:44"}),
                ("no contract named", plan("MNQ"), "Australia/Sydney", ["MNQ"],
                 {"symbol": "MNQ", "contract": "", "date": date(2026, 12, 10), "time": "21:44"}),
                ("no symbol of yours for that market", plan("COMEX_MINI:MGCG2027"), "Australia/Sydney", ["MNQ"],
                 {"symbol": "MGC", "contract": "MGCG2027", "date": date(2026, 12, 10), "time": "21:44"}),
                ("no placing time read", plan("MNQ", placed=""), "Australia/Sydney", ["MNQ"],
                 {"symbol": "MNQ", "contract": ""})):
            with self.subTest(case), mock.patch.object(self.win.db, "symbols", return_value=symbols), \
                    mock.patch.object(editor, "fill_unfilled") as filled:
                self.win._fill_unfilled(given, zone, QImage(20, 20, QImage.Format_RGB32))
                values, picture = filled.call_args.args
                self.assertEqual({k: v for k, v in values.items() if k in ("symbol", "contract", "date", "time")},
                                 expected)
                self.assertEqual((values["entry"], values["stop"], values["target"], values["contracts"]),
                                 (26709.75, 26748.5, None, 1.0))
                self.assertEqual(values["note"], osh.unfilled_note(given))
                self.assertEqual(picture.size(), QSize(20, 20))

    @needs_tesseract
    def test_a_pasted_orders_picture_makes_the_trade_screenshot_makes(self):
        for name in ("tr_MNQ_long_stop_hit", "tr_MGC_short_tp_split_2lot"):
            with self.subTest(name):
                img, truth = sample(name)
                today = date.fromisoformat(truth["rows"][0][12][:10])
                with mock.patch.object(self.win, "review_fills") as review, \
                        mock.patch.object(self.main, "OrdersShotDialog") as dialog, \
                        mock.patch.object(self.main, "shot_zones", return_value=["Australia/Sydney"]), \
                        mock.patch("orders_shot.date") as day:
                    day.today.return_value = today
                    self.assertTrue(self.win.paste_orders_picture(img))
                dialog.assert_not_called()   # nothing to check: straight to Screenshot's review
                [(payload,), _] = review.call_args
                self.assertEqual(trades(payload), trades(truth["journal"]))
                self.assertTrue(payload["screenshot"].startswith("data:image/png;base64,"))

    @needs_tesseract
    def test_dark_grey_symbol_chips_are_read_too(self):
        """TradingView shows the symbol on a blue chip or on a dark grey one: the same picture, its chips made grey."""
        import numpy as np
        img, truth = sample("tr_MGC_short_tp_split_2lot")
        img = img.convertToFormat(QImage.Format_RGB888)
        pixels = np.frombuffer(img.bits(), np.uint8).reshape(img.height(), img.bytesPerLine())[:, :img.width() * 3]
        pixels = pixels.reshape(img.height(), img.width(), 3)
        blue, grey, white = (np.array(c, float) for c in ((41, 98, 255), (42, 46, 57), (255, 255, 255)))
        ink = (pixels[..., :1] - blue[0]) / (white[0] - blue[0])   # how much of the white letter is in each pixel
        chip = (np.abs(pixels - (blue + ink * (white - blue))).max(axis=2) < 12) & (pixels[..., 2] > 240)
        chip[:, img.width() // 10:] = False
        self.assertGreater(chip.sum(), 1000)
        pixels[chip] = (grey + ink * (white - grey))[chip].round()
        today = date.fromisoformat(truth["rows"][0][12][:10])
        pic = osh.read_picture(img, "p", today=today)
        self.assertEqual([row[pic.headers.index("Symbol")].text for row in pic.rows], [row[0] for row in truth["rows"]])


@needs_tesseract
class ReadAgain(unittest.TestCase):
    def test_long_prices_read_right_twice_need_no_checking(self):
        img, truth = sample("tr_MNQ_long_stop_hit")
        pic = osh.read_picture(img, "p", today=date.fromisoformat(truth["rows"][0][12][:10]))
        self.assertEqual(pic.doubts(), 0)
        for row, want in zip(pic.rows, truth["rows"]):
            for header in ("Limit Price", "Stop Price", "Take Profit", "Stop Loss", "Avg Fill Price", "Order ID"):
                self.assertEqual(row[pic.headers.index(header)].text, want[truth["headers"].index(header)], header)

    def test_two_readings_that_differ_stay_marked(self):
        img, truth = sample("tr_MNQ_long_stop_hit")
        first = osh.check_cell
        calls = {"n": 0}

        def low_then_other(kind, words, today):
            cell = first(kind, words, today)
            if kind == "price" and cell.text:
                calls["n"] += 1
                if calls["n"] == 1:   # the first reading: unsure
                    return osh.Cell(cell.text, f"read with low confidence: {osh.CHECK}")
                return osh.Cell(cell.text + "1", "")   # the second reading: something else
            return cell
        with mock.patch.object(osh, "check_cell", side_effect=low_then_other):
            pic = osh.read_picture(img, "p", today=date.fromisoformat(truth["rows"][0][12][:10]))
        self.assertGreaterEqual(pic.doubts(), 1)

    def test_a_sure_reading_that_differs_at_another_size_is_marked(self):
        """Tesseract can be sure of a wrong digit (a paper trading screenshot: 26,453.00 read as 26,853.00 with no
        doubt), so every number is read twice."""
        img, truth = sample("tr_MNQ_long_stop_hit")
        first, again = osh.check_cell, osh._read_again
        second = {"on": False}

        def other_the_second_time(kind, words, today):
            cell = first(kind, words, today)
            if kind in osh.PRICES and cell.text:   # sure the first time, something else the second
                return osh.Cell(cell.text + "9", "") if second["on"] else osh.Cell(cell.text, "")
            return cell

        def read_again(*args):
            second["on"] = True
            try:
                again(*args)
            finally:
                second["on"] = False
        with mock.patch.object(osh, "check_cell", side_effect=other_the_second_time),                 mock.patch.object(osh, "_read_again", side_effect=read_again):
            pic = osh.read_picture(img, "p", today=date.fromisoformat(truth["rows"][0][12][:10]))
        marked = [c for row in pic.rows for c in row if "read differently at another size" in c.doubt]
        self.assertGreaterEqual(len(marked), 1)


if __name__ == "__main__":
    unittest.main()
