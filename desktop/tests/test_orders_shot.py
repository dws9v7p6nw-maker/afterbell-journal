"""Import from Orders screenshot (orders_shot.py, orders_shot_view.py): pictures of TradingView's trading panel read on
this PC with Tesseract, every cell checked, then the same message the screenshot import sends, and the same review.

The pictures are drawn here, like TradingView draws its panel (dark, grey column names, symbols on coloured chips, red
and blue sides, coloured statuses, the watchlist beside it), so no real account's screenshot is needed. Tests that read
a picture are skipped when Tesseract isn't installed.

Nothing here touches the live journal: the data folder is a fresh temp folder, set before any app module is imported.

Run:  python -I -B -X utf8 -m unittest discover -s tests -p "test_orders_shot.py" -v
"""
from __future__ import annotations

import atexit
import os
import shutil
import sys
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest import mock

import numpy as np

CODE = Path(__file__).resolve().parents[1]
_TEMP_ROOT = Path(tempfile.gettempdir()).resolve()
if "config" not in sys.modules:
    WORK = Path(tempfile.mkdtemp(prefix="tj-orders-shot-")).resolve()
    os.environ["TRADING_JOURNAL_DIR"] = str(WORK)
    os.environ["RECAP_JOURNAL_DIR"] = str(WORK)
    atexit.register(shutil.rmtree, str(WORK), True)
if str(CODE) not in sys.path:
    sys.path.insert(0, str(CODE))

import config  # noqa: E402

assert _TEMP_ROOT in Path(config.DATA_DIR).resolve().parents, "refusing to run: the data folder isn't a temp folder"

from PySide6.QtCore import QRect, Qt  # noqa: E402
from PySide6.QtGui import QColor, QFont, QFontDatabase, QImage, QPainter  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

APP = QApplication.instance() or QApplication(["test_orders_shot"])

import fill_review as fs  # noqa: E402
import home_zone  # noqa: E402
import orders_shot as osh  # noqa: E402
import orders_shot_view as osv  # noqa: E402

HAS_TESSERACT = osh.find_tesseract() is not None
needs_tesseract = unittest.skipUnless(HAS_TESSERACT, "Tesseract isn't installed")
TODAY = date(2026, 12, 9)

GREY, TEXT, RED, BLUE, GREEN, AMBER = "#8C8C8C", "#DBDBDB", "#F23645", "#2962FF", "#22AB94", "#E39C3C"
SIDE_COLOURS = {"Buy": BLUE, "Sell": RED}
STATUS_COLOURS = {"Filled": GREEN, "Cancelled": AMBER, "Rejected": RED}

ORDERS_HEADERS = [("Symbol", 20, "l"), ("Side", 300, "l"), ("Type", 400, "l"), ("Quantity", 620, "r"),
                  ("Limit price", 760, "r"), ("Stop price", 880, "r"), ("Fill price", 1000, "r"),
                  ("Take profit", 1120, "r"), ("Stop loss", 1240, "r"), ("Status", 1300, "l"),
                  ("Placing time", 1420, "l"), ("Order ID", 1640, "l"), ("Leverage", 1900, "r")]
# Paper trading: two positions. GC short 2 at 4,210.5 closed by two buys; ES long 1 that hit its take profit.
ORDERS = [
    ("COMEX:GCG2027", "Sell", "Limit", "2", "4,210.5", "", "4,210.5", "4,190.0", "4,225.0", "Filled",
     "2026-12-09 09:05:22", "4062576299", "10x"),
    ("COMEX:GCG2027", "Buy", "Stop Loss", "2", "", "4,225.0", "", "", "", "Cancelled", "2026-12-09 09:05:22",
     "4062576300", ""),
    ("COMEX:GCG2027", "Buy", "Take Profit", "2", "4,190.0", "", "", "", "", "Cancelled", "2026-12-09 09:05:22",
     "4062576301", ""),
    ("COMEX:GCG2027", "Buy", "Market", "1", "", "", "4,201.3", "", "", "Filled", "2026-12-09 09:08:28",
     "4062576434", "10x"),
    ("COMEX:GCG2027", "Buy", "Market", "1", "", "", "4,198.7", "", "", "Filled", "2026-12-09 09:09:41",
     "4062576500", "10x"),
    ("CME_MINI:ESH2027", "Buy", "Limit", "1", "6,012.25", "", "6,012.25", "6,030.00", "6,000.00", "Filled",
     "2026-12-09 10:15:02", "4062577144", "10x"),
    ("CME_MINI:ESH2027", "Sell", "Stop Loss", "1", "", "6,000.00", "", "", "", "Cancelled", "2026-12-09 10:15:02",
     "4062577145", ""),
    ("CME_MINI:ESH2027", "Sell", "Take Profit", "1", "6,030.00", "", "6,030.00", "", "", "Filled",
     "2026-12-09 10:15:02", "4062577146", ""),
]
ACTIVITY = [
    ("2026-12-09 10:31:44", "Order 4062577146 for symbol CME_MINI:ESH2027 has been executed at price 6030.00 for 1 units"),
    ("2026-12-09 10:31:44", "Order 4062577145 successfully cancelled"),
    ("2026-12-09 10:15:09", "Order 4062577144 for symbol CME_MINI:ESH2027 has been executed at price 6012.25 for 1 units"),
    ("2026-12-09 10:15:02", "Order 4062577144 successfully placed"),
    ("2026-12-09 09:09:41", "Order 4062576500 for symbol COMEX:GCG2027 has been executed at price 4198.7 for 1 units"),
    ("2026-12-09 09:08:28", "Order 4062576434 for symbol COMEX:GCG2027 has been executed at price 4201.3 for 1 units"),
    ("2026-12-09 09:05:51", "Order 4062576299 for symbol COMEX:GCG2027 has been executed at price 4210.5 for 2 units"),
    ("2026-12-09 09:05:22", "Call to place limit order to sell 2 units of symbol COMEX:GCG2027 at price 4210.5"),
]


def _family() -> str:
    """A sans-serif font for the drawn pictures, loaded from its file: a test run off screen has no fonts of its own."""
    windows = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    for f in (windows / "segoeui.ttf", windows / "arial.ttf", CODE / "fonts" / "SourceSerif4-Regular.ttf"):
        if f.exists():
            loaded = QFontDatabase.applicationFontFamilies(QFontDatabase.addApplicationFont(str(f)))
            if loaded:
                return loaded[0]
    return "Segoe UI"


FAMILY = _family()


def _font(px: int, bold=False) -> QFont:
    f = QFont(FAMILY)
    f.setPixelSize(px)
    f.setBold(bold)
    return f


def _watchlist(p: QPainter, x: int, height: int):
    """The watchlist beside the panel: symbols and prices on the same lines as the table's rows."""
    p.setFont(_font(13))
    for i, (sym, price) in enumerate((("MGC1!", "3,797.1"), ("BTCUSD", "47,380.60"), ("NQ1!", "26,713.00"),
                                      ("ES1!", "7,261.50"), ("GC1!", "3,797.1"), ("ETHUSD", "1,432.96"))):
        y = 30 + i * 41
        if y > height - 20:
            break
        p.setPen(QColor(TEXT))
        p.drawText(x, y, sym)
        p.drawText(x + 120, y, price)


ZOOM = 1.25   # Windows' usual display scaling: TradingView's 13 px text is 16 px on screen


def orders_picture(rows=ORDERS, headers=ORDERS_HEADERS, tabs=True, zoom=ZOOM) -> QImage:
    width, top = 2400, 70 if tabs else 20
    img = QImage(int(width * zoom), int((top + 40 + 41 * len(rows) + 20) * zoom), QImage.Format_RGB32)
    img.fill(QColor("#000000"))
    p = QPainter(img)
    p.scale(zoom, zoom)
    p.setRenderHint(QPainter.TextAntialiasing)
    if tabs:
        p.setFont(_font(13))
        x = 20
        for name in ("Positions", "Orders All 8", "Order history", "Activity log", "Trade history"):
            w = p.fontMetrics().horizontalAdvance(name) + 24
            p.fillRect(QRect(x, 14, w, 26), QColor("#222222" if name != "Orders All 8" else "#DBDBDB"))
            p.setPen(QColor("#000000" if name == "Orders All 8" else TEXT))
            p.drawText(QRect(x, 14, w, 26), Qt.AlignCenter, name)
            x += w + 8
    p.setFont(_font(13))
    p.setPen(QColor(GREY))
    hy = top + 20

    def put(text, x, align, y, colour):
        p.setPen(QColor(colour))
        w = p.fontMetrics().horizontalAdvance(text)
        p.drawText(x - w if align == "r" else x, y, text)

    for name, x, align in headers:
        put(name, x, align, hy, GREY)
    for r, row in enumerate(rows):
        y = hy + 41 * (r + 1)
        p.fillRect(0, y + 14, 2200, 1, QColor("#2E2E2E"))
        for (name, x, align), text in zip(headers, row):
            if not text:
                continue
            if name == "Symbol":
                w = p.fontMetrics().horizontalAdvance(text) + 14
                chip = BLUE if text.startswith("CME") else "#2A2A2A"
                p.fillRect(QRect(x + 26, y - 15, w, 21), QColor(chip))
                p.setBrush(QColor("#E3A008"))
                p.setPen(Qt.NoPen)
                p.drawEllipse(x, y - 13, 16, 16)          # the coin icon before the chip
                put(text, x + 33, "l", y, "#FFFFFF")
            elif name == "Side":
                put(text, x, align, y, SIDE_COLOURS.get(text, TEXT))
            elif name == "Status":
                put(text, x, align, y, STATUS_COLOURS.get(text, TEXT))
            else:
                put(text, x, align, y, TEXT)
    _watchlist(p, 2240, int(img.height() / zoom))
    p.end()
    return img


def activity_picture(rows=ACTIVITY, zoom=ZOOM) -> QImage:
    img = QImage(int(2400 * zoom), int((60 + 41 * len(rows) + 20) * zoom), QImage.Format_RGB32)
    img.fill(QColor("#000000"))
    p = QPainter(img)
    p.scale(zoom, zoom)
    p.setFont(_font(13))
    p.setPen(QColor(GREY))
    p.drawText(20, 30, "Time")
    p.drawText(800, 30, "Text")
    p.setPen(QColor(TEXT))
    for r, (when, said) in enumerate(rows):
        y = 30 + 41 * (r + 1)
        p.drawText(20, y, when)
        p.drawText(800, y, said)
    _watchlist(p, 2240, int(img.height() / zoom))
    p.end()
    return img


def texts(pic: osh.Picture) -> list[list[str]]:
    return [[c.text for c in row] for row in pic.rows]


def check_symbols(pic: osh.Picture) -> osh.Picture:
    """What you'd do in the window: a reading marked as unsure that is right is marked as checked."""
    for row, want in zip(pic.rows, ORDERS):
        for i, c in enumerate(row):
            if c.doubt and c.text == want[i]:
                c.checked = True
    return pic


@needs_tesseract
class ReadsAnOrdersPicture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pic = osh.read_picture(orders_picture(), "orders.png", TODAY)

    def test_every_column_name(self):
        self.assertEqual(self.pic.error, "")
        self.assertEqual(self.pic.headers, [h for h, _x, _a in ORDERS_HEADERS])
        self.assertEqual(self.pic.view, "All")

    def test_every_cell_that_is_used_reads_exactly(self):
        used = sorted(self.pic.columns.values())
        self.assertEqual(len(self.pic.rows), len(ORDERS))
        for got, want in zip(texts(self.pic), ORDERS):
            self.assertEqual([got[i] for i in used], [want[i] for i in used])

    def test_on_a_clean_picture_little_is_marked(self):
        """Tesseract is sometimes unsure of a right reading: it is marked to be checked. That stays rare."""
        self.assertLessEqual(self.pic.doubts(), 4, [(c.text, c.doubt) for row in self.pic.rows for c in row if c.doubt])
        grey = [row[0] for row in self.pic.rows if row[0].text.startswith("COMEX")]   # on a grey chip: all sure
        self.assertEqual([c.doubt for c in grey], [""] * 5)

    def test_an_empty_cell_is_empty_not_marked(self):
        stop = self.pic.columns["stopPrice"]
        self.assertEqual([(r[stop].text, r[stop].doubt) for r in self.pic.rows if not r[stop].text],
                         [("", "")] * sum(1 for o in ORDERS if not o[stop]))

    def test_the_watchlist_beside_the_panel_is_not_read(self):
        self.assertLess(self.pic.span[1], 2240 * ZOOM)
        self.assertNotIn("MGC1!", str(texts(self.pic)))

    def test_without_an_activity_log_the_paper_orders_have_no_fill_time(self):
        self.assertNotIn("time", self.pic.columns)    # Placing time is when it was placed: never used
        self.assertTrue(osh.needs_activity_log([self.pic]))


class HeaderFragments(unittest.TestCase):
    """A header word Tesseract reads only in part ("Remaining" as "Rer", with a short box) must not become a column of
    its own: every column after it would be off by one. Seen on a real Tradovate Orders panel (its "Remaining Qty")."""

    # Tradovate's header line, word by word: (text, left, right) in pixels, the word "Remaining" read as "Rer".
    LINE = [("Symbol", 11, 40), ("Side", 152, 166), ("Type", 244, 262), ("Qty", 411, 423), ("Rer", 504, 515),
            ("Qty", 550, 563), ("Filled", 629, 652), ("Qty", 656, 670), ("Limit", 738, 758), ("Price", 763, 783),
            ("Stop", 849, 867), ("Price", 871, 891), ("Take", 960, 978), ("Profit", 982, 1003), ("Stop", 1068, 1086),
            ("Loss", 1089, 1106), ("Avg", 1180, 1194), ("Fill", 1198, 1210), ("Price", 1214, 1234),
            ("Status", 1256, 1281), ("Update", 1363, 1392), ("Time", 1397, 1416), ("Order", 1544, 1566),
            ("1D", 1572, 1579), ("Expiry", 1681, 1706)]

    def groups(self, line):
        words = [osh.Word(t, 90.0, x0, 700, x1, 710) for t, x0, x1 in line]
        return [osh.header_text(" ".join(w.text for w in g)) for g in osh._header_groups(words)]

    def test_a_word_read_in_part_joins_the_rest_of_its_name(self):
        names = self.groups(self.LINE)
        self.assertEqual(names, ["Symbol", "Side", "Type", "Qty", "Rer Qty", "Filled Qty", "Limit Price", "Stop Price",
                                 "Take Profit", "Stop Loss", "Avg Fill Price", "Status", "Update Time", "Order 1D",
                                 "Expiry"])
        cols = osh.map_columns(names)
        self.assertEqual((cols["qty"], cols["filledQty"], cols["price"], cols["time"], cols["orderId"]),
                         (3, 5, 10, 12, 13))

    def test_two_real_columns_close_together_stay_two(self):
        line = [(t, x0, x1) for t, x0, x1 in self.LINE if t != "Rer"]   # "Qty" next to "Qty": both names are known
        names = self.groups(line)
        self.assertEqual(names[3:6], ["Qty", "Qty", "Filled Qty"])

    def test_order_id_read_as_1d_is_still_the_order_id(self):
        for name in ("Order ID", "Order 1D", "Order lD"):
            self.assertEqual(osh.map_columns([name]), {"orderId": 0}, name)


@needs_tesseract
class SmallText(unittest.TestCase):
    """At 100% display scaling the text is small and Tesseract does make mistakes: every one of them is marked, and
    the same chip misread the same way in every row is marked in every row."""

    def test_every_reading_is_right_or_marked(self):
        pic = osh.read_picture(orders_picture(zoom=1.0), "small.png", TODAY)
        self.assertEqual(len(pic.rows), len(ORDERS))
        wrong = [(pic.headers[i], want[i], got[i].text) for got, want in zip(pic.rows, ORDERS)
                 for i in sorted(pic.columns.values()) if got[i].text != want[i] and not got[i].doubt]
        self.assertEqual(wrong, [])


@needs_tesseract
class ReadsAnActivityLog(unittest.TestCase):
    def test_every_line(self):
        pic = osh.read_picture(activity_picture(), "log.png", TODAY)
        self.assertTrue(pic.activity)
        self.assertEqual(len(pic.rows), len(ACTIVITY))
        # What the import takes from each line: its time, its order number and whether it filled (a price inside the
        # sentence isn't used, so a dropped decimal point there doesn't matter).
        headers = ["Time", "Text"]
        self.assertEqual(osh.activity_events(headers, texts(pic)), osh.activity_events(headers, ACTIVITY))
        self.assertEqual([r[0] for r in texts(pic)], [r[0] for r in ACTIVITY])
        self.assertEqual(pic.what(), "Activity log")

    def test_a_picture_with_no_table(self):
        img = QImage(800, 300, QImage.Format_RGB32)
        img.fill(QColor("#131313"))
        self.assertEqual(osh.read_picture(img, "chart.png", TODAY).error, osh.NO_TABLE)


@needs_tesseract
class PicturesToPositions(unittest.TestCase):
    """Orders + Activity log -> the screenshot import message -> the same positions Screenshot would have found."""

    @classmethod
    def setUpClass(cls):
        cls.home = home_zone._zone
        home_zone.use("Australia/Sydney")    # the journal's own time: the fills are converted to it
        cls.addClassCleanup(setattr, home_zone, "_zone", cls.home)
        cls.pics = [check_symbols(osh.read_picture(orders_picture(), "orders.png", TODAY)),
                    osh.read_picture(activity_picture(), "log.png", TODAY)]
        cls.payload = osh.payload(cls.pics, "Australia/Sydney", datetime(2026, 12, 9, 1, 0, tzinfo=timezone.utc))
        cls.parsed = fs.parse_payload(cls.payload)
        cls.trips = fs.round_trips(cls.parsed.fills, cls.parsed.orders, fs.Known())

    def test_the_fills_have_the_activity_logs_fill_times(self):
        times = {f["orderId"]: f["time"] for f in self.payload["fills"]}
        self.assertEqual(times, {"4062576299": "2026-12-09 09:05:51", "4062576434": "2026-12-09 09:08:28",
                                 "4062576500": "2026-12-09 09:09:41", "4062577144": "2026-12-09 10:15:09",
                                 "4062577146": "2026-12-09 10:31:44"})

    def test_the_message_is_like_screenshot_fills(self):
        self.assertEqual(self.payload["source"], "screenshot")
        self.assertTrue(self.payload["settled"])
        self.assertEqual(self.payload["ordersFilter"], "All")
        self.assertEqual(self.payload["timeZone"], {"kind": "iana", "name": "Australia/Sydney"})
        self.assertEqual(len(self.payload["orders"]), len(ORDERS))
        self.assertEqual(self.parsed.blocks, {})

    def test_two_positions_with_their_prices(self):
        got = sorted((t.root, t.entry_at, t.exit_at, t.entry_price, round(t.exit_price, 4)) for t in self.trips)
        self.assertEqual(got, [
            ("ES", datetime(2026, 12, 9, 10, 15, 9), datetime(2026, 12, 9, 10, 31, 44), 6012.25, 6030.0),
            ("GC", datetime(2026, 12, 9, 9, 5, 51), datetime(2026, 12, 9, 9, 9, 41), 4210.5, 4200.0),
        ])

    def test_times_in_another_zone_are_converted(self):
        other = fs.parse_payload(osh.payload(self.pics, "UTC", datetime(2026, 12, 9, 1, 0, tzinfo=timezone.utc)))
        first = min(f.at for f in other.fills)
        self.assertEqual(first, datetime(2026, 12, 9, 20, 5, 51))   # 09:05:51 UTC = 20:05:51 in Sydney (summer)


class Cells(unittest.TestCase):
    def cell(self, kind, text, conf=96):
        return osh.check_cell(kind, [osh.Word(t, conf, 0, 0, 10, 10) for t in text.split()], TODAY)

    def test_numbers(self):
        self.assertEqual(self.cell("price", "4,21O.5").text, "4,210.5")   # a letter O read for a zero
        self.assertEqual(self.cell("qty", "l").text, "1")
        self.assertTrue(self.cell("price", "4,2x0.5").doubt)
        self.assertTrue(self.cell("price", "4,210.5", conf=60).doubt)
        self.assertEqual(self.cell("price", "").text, "")
        self.assertEqual(self.cell("price", "").doubt, "")

    def test_sides_statuses_and_types(self):
        self.assertEqual(self.cell("side", "Se11").text, "Sell")
        self.assertTrue(self.cell("side", "Hold").doubt)
        self.assertEqual(self.cell("status", "Cancel1ed").text, "Cancelled")
        self.assertTrue(self.cell("status", "Whatever").doubt)
        self.assertEqual(self.cell("type", "Stop Lo5s").text, "Stop Loss")

    def test_symbols(self):
        self.assertEqual(self.cell("symbol", "e PEPPERSTONE-BTCUSD").text, "PEPPERSTONE:BTCUSD")   # icon + dash
        self.assertEqual(self.cell("symbol", "COMEX_MINI:MGCG2027").text, "COMEX_MINI:MGCG2027")
        self.assertTrue(self.cell("symbol", "··").doubt)

    def test_order_numbers_and_times(self):
        self.assertEqual(self.cell("orderId", "40625762O9").text, "4062576209")
        self.assertTrue(self.cell("orderId", "39").doubt)
        self.assertEqual(self.cell("time", "2026-12-09 09:05:22").doubt, "")
        self.assertTrue(self.cell("time", "yesterday-ish").doubt)

    def test_a_mark_read_after_the_colon_is_dropped(self):
        """Read from a real paper trading screenshot: the chip's edge came out as a dash after the colon."""
        self.assertEqual(self.cell("symbol", "CME_MINI:-MNQZ2026").text, "CME_MINI:MNQZ2026")
        self.assertEqual(self.cell("symbol", "CME_MINI:.MNQZ2026").text, "CME_MINI:MNQZ2026")

    def test_symbols_are_capitals_and_a_lost_colon_is_marked(self):
        self.assertEqual(self.cell("symbol", "COMEX:GcG2027").text, "COMEX:GCG2027")
        lost = self.cell("symbol", "CME_MINEESH2027")
        self.assertEqual(lost.text, "CME_MINEESH2027")
        self.assertIn("run together", lost.doubt)

    def test_a_thousands_comma_read_as_a_stop(self):
        c = self.cell("price", "4.210.5")
        self.assertEqual(c.text, "4,210.5")
        self.assertTrue(c.doubt)   # mended, and still to be checked

    def test_a_filled_order_with_no_fill_price_is_marked(self):
        pic = osh.Picture("p", headers=["Symbol", "Side", "Fill price", "Status"])
        pic.rows = [[osh.Cell("ES"), osh.Cell("Buy"), osh.Cell(""), osh.Cell("Filled")]]
        osh._cross_check(pic)
        self.assertIn("no fill price", pic.rows[0][2].doubt)


class HeaderAgain(unittest.TestCase):
    """A header line clipped beside a full-screen chart ("Sid", "Typ") is read again, larger (a Tradovate snip,
    where the whole table was otherwise left out)."""

    def test_a_line_starting_with_symbol_is_read_again_and_replaced(self):
        clipped = [osh.Word(t, 90, x, 100, x + 40, 112) for x, t in
                   ((10, "Symbol"), (200, "Sid"), (300, "Typ"), (500, "Qty"), (900, "Status"))]
        whole = [osh.Word(t, 95, x * 3, 30, x * 3 + 120, 66) for x, t in
                 ((10, "Symbol"), (200, "Side"), (300, "Type"), (500, "Qty"), (900, "Status"))]
        lines = [[osh.Word("chart", 90, 0, 10, 40, 20)], clipped]
        self.assertEqual(osh._header_line(lines), -1)
        g = np.zeros((300, 1200), np.uint8)
        with mock.patch.object(osh, "_tesseract_words", return_value=whole):
            self.assertEqual(osh._header_again("tesseract", g, lines, "."), 1)
        self.assertEqual([w.text for w in lines[1]], ["Symbol", "Side", "Type", "Qty", "Status"])
        self.assertEqual(osh._header_line(lines), 1)

    def test_no_symbol_line_no_second_reading(self):
        with mock.patch.object(osh, "_tesseract_words") as read:
            self.assertEqual(osh._header_again("tesseract", np.zeros((10, 10), np.uint8),
                                               [[osh.Word("Sid", 90, 0, 0, 5, 5)] * 5], "."), -1)
        read.assert_not_called()


class FitsTheOrders(unittest.TestCase):
    """A price read two ways keeps the reading the orders allow (both cases seen in real screenshots, where a 5
    was read as a 9); a single reading is marked only when it breaks a rule that can't be broken."""
    H = ["Symbol", "Side", "Type", "Qty", "Limit Price", "Stop Price", "Avg Fill Price", "Status", "Order ID"]

    def pic(self, *rows):
        return osh.Picture("p", headers=list(self.H), rows=[[osh.Cell(t) if not isinstance(t, osh.Cell) else t
                                                              for t in row] for row in rows])

    def two_ways(self, text, other):
        return osh.Cell(text, f"read differently at another size: {osh.CHECK}", other=other)

    def test_a_take_profit_on_the_wrong_side_of_its_entry_gives_way(self):
        tp = self.two_ways("26,853.00", "26,453.00")
        pic = self.pic(["MNQ", "Sell", "Limit", "1", "26,709.75", "", "", "Cancelled", "4071419332"],
                       ["MNQ", "Buy", "Stop Loss", "1", "", "26,748.50", "", "Cancelled", "4071419333"],
                       ["MNQ", "Buy", "Take Profit", "1", tp, "", "", "Cancelled", "4071419334"])
        osh._fits_the_orders(pic)
        self.assertEqual((tp.text, tp.doubt), ("26,453.00", ""))

    def test_a_limit_never_fills_worse_than_its_limit(self):
        fill = self.two_ways("26,534.50", "26,934.50")
        pic = self.pic(["MNQ", "Buy", "Limit", "1", "26,534.50", "", fill, "Filled", "706318965287"])
        osh._fits_the_orders(pic)
        self.assertEqual((fill.text, fill.doubt), ("26,534.50", ""))

    def test_both_readings_fitting_stay_marked(self):
        fill = self.two_ways("26,534.50", "26,531.50")
        pic = self.pic(["MNQ", "Buy", "Limit", "1", "26,534.50", "", fill, "Filled", "706318965287"])
        osh._fits_the_orders(pic)
        self.assertTrue(fill.doubt)

    def test_a_single_reading_is_marked_only_for_a_rule_that_cant_be_broken(self):
        fill = osh.Cell("26,934.50")
        moved = osh.Cell("26,700.00")   # a stop moved past the entry on purpose: not marked
        pic = self.pic(["MNQ", "Buy", "Limit", "1", "26,534.50", "", fill, "Filled", "706318965287"],
                       ["MNQ", "Sell", "Stop Loss", "1", "", moved, "", "Working", "706318965288"])
        osh._fits_the_orders(pic)
        self.assertIn("can't fill above its limit", fill.doubt)
        self.assertEqual(moved.doubt, "")


class Marked(unittest.TestCase):
    """A row with a mark left on it is sent as unread: no new trade is created from its contract."""

    def picture(self, doubt="", checked=False):
        pic = osh.Picture("orders.png", headers=["Symbol", "Side", "Type", "Quantity", "Fill price", "Status",
                                                 "Update Time", "Order ID"])
        pic.rows = [[osh.Cell(t) for t in ("CME_MINI:ESH2027", "Buy", "Limit", "1", "6,012.25", "Filled",
                                           "2026-12-09 10:15:09", "4062577144")],
                    [osh.Cell(t) for t in ("CME_MINI:ESH2027", "Sell", "Limit", "1", "6,030.00", "Filled",
                                           "2026-12-09 10:31:44", "4062577146")]]
        pic.rows[1][4] = osh.Cell("6,030.00", doubt, checked)
        return pic

    def test_a_marked_row_blocks_its_contract(self):
        load = osh.payload([self.picture("read with low confidence: check it")], "Australia/Sydney")
        self.assertEqual(len(load["fills"]), 1)
        self.assertEqual(load["tables"][0]["skipped"][0]["symbol"], "CME_MINI:ESH2027")
        parsed = fs.parse_payload(load)
        self.assertTrue(any("left out" in why for why in parsed.blocks.get("ESH2027", [])), parsed.blocks)

    def test_a_checked_reading_is_used(self):
        load = osh.payload([self.picture("read with low confidence: check it", checked=True)], "Australia/Sydney")
        self.assertEqual(len(load["fills"]), 2)
        self.assertEqual(fs.parse_payload(load).blocks, {})

    def test_the_same_order_read_differently_in_two_pictures_is_marked(self):
        a, b = self.picture(), self.picture()
        b.rows[0][4].text = "6,012.75"
        osh.cross_check_pictures([a, b])
        self.assertIn("reads differently", a.rows[0][4].doubt)
        self.assertIn("reads differently", b.rows[0][4].doubt)

    def test_the_same_order_in_two_pictures_is_one_fill(self):
        second = self.picture()
        second.label = "orders 2.png"
        load = osh.payload([self.picture(), second], "Australia/Sydney")
        self.assertEqual(len(load["fills"]), 2)


@needs_tesseract
class Window(unittest.TestCase):
    def setUp(self):
        self.dialog = osv.OrdersShotDialog(None, TODAY)

    def tearDown(self):
        self.dialog.deleteLater()

    def test_orders_alone_ask_for_the_activity_log(self):
        self.dialog.add_image(orders_picture(), "orders.png")
        self.assertFalse(self.dialog.go.isEnabled())
        self.assertIn("Activity log", self.dialog.picture_note.text())

    def test_orders_and_log_continue_to_the_review(self):
        self.dialog.add_image(orders_picture(), "orders.png")
        self.dialog.add_image(activity_picture(), "log.png")
        self.assertTrue(self.dialog.go.isEnabled())
        self.dialog.list.setCurrentRow(0)
        self.dialog.table.selectAll()
        self.dialog.mark_checked()       # you looked at every marked reading and it is right
        self.assertEqual(self.dialog.pictures[0].doubts(), 0)
        self.assertEqual(self.dialog.list.count(), 2)
        self.assertIn("Orders · 8 rows", self.dialog.list.item(0).text())
        self.dialog.zone.setCurrentIndex(self.dialog.zone.findData("UTC"))
        self.dialog._continue()
        self.assertEqual(self.dialog.payload["timeZone"]["name"], "UTC")
        self.assertEqual(len(self.dialog.payload["fills"]), 5)

    def test_typing_a_value_clears_its_mark(self):
        self.dialog.add_image(orders_picture(), "orders.png")
        pic = self.dialog.pictures[0]
        price = pic.columns["price"]
        r = next(i for i, row in enumerate(pic.rows) if row[price].text and not row[price].doubt)
        before = pic.doubts()
        pic.rows[r][price].doubt = "read with low confidence: check it"
        self.dialog._show_picture(0)
        self.dialog._refresh()
        j = osv.OrdersShotDialog._shown_columns(self.dialog, pic).index(price)
        self.assertIn(f"{before + 1} to check", self.dialog.list.item(0).text())
        self.dialog.table.item(r, j).setText("4,210.75")
        self.assertEqual(pic.rows[r][price].text, "4,210.75")
        self.assertEqual(pic.rows[r][price].open_doubt, "")
        self.assertEqual(pic.doubts(), before)

    def test_mark_selected_as_checked(self):
        self.dialog.add_image(orders_picture(), "orders.png")
        pic = self.dialog.pictures[0]
        price = pic.columns["price"]
        pic.rows[0][price].doubt = "read with low confidence: check it"
        self.dialog._show_picture(0)
        self.dialog._refresh()
        self.assertTrue(self.dialog.checked_btn.isEnabled())
        j = osv.OrdersShotDialog._shown_columns(self.dialog, pic).index(price)
        self.dialog.table.setCurrentCell(0, j)
        self.dialog.mark_checked()
        self.assertTrue(pic.rows[0][price].checked)
        self.dialog.table.selectAll()
        self.dialog.mark_checked()
        self.assertFalse(self.dialog.checked_btn.isEnabled())

    def test_the_selected_cell_is_shown_from_the_picture(self):
        self.dialog.add_image(orders_picture(), "orders.png")
        self.dialog.table.setCurrentCell(2, 3)
        self.assertFalse(self.dialog.strip.pixmap().isNull())

    def test_remove(self):
        self.dialog.add_image(orders_picture(), "orders.png")
        self.dialog.remove_current()
        self.assertEqual(self.dialog.pictures, [])
        self.assertFalse(self.dialog.go.isEnabled())


class NothingFilled(unittest.TestCase):
    """A picture whose orders were all cancelled holds no trade: Continue is off, and the window says why (not "add
    the Activity log", which wouldn't help)."""

    def test_the_window_says_there_is_no_trade_in_it(self):
        headers = ["Symbol", "Side", "Type", "Qty", "Limit Price", "Fill Price", "Status", "Placing Time", "Order ID"]
        rows = [[osh.Cell("CME_MINI:MNQZ2026"), osh.Cell(side), osh.Cell(kind), osh.Cell("1"), osh.Cell(price),
                 osh.Cell(""), osh.Cell("Cancelled"), osh.Cell("2026-12-10 21:44:57"), osh.Cell(oid)]
                for side, kind, price, oid in (("Sell", "Limit", "26,709.75", "4071419332"),
                                               ("Buy", "Take Profit", "26,453.00", "4071419334"))]
        dialog = osv.OrdersShotDialog(None, TODAY, pictures=[osh.Picture("Pasted screenshot", None, headers, rows)])
        self.addCleanup(dialog.deleteLater)
        self.assertFalse(dialog.go.isEnabled())
        self.assertIn("None of the orders in this picture filled (2 Cancelled)", dialog.picture_note.text())
        self.assertIn("Continue to review is off: none of the orders", dialog.go.toolTip())

    def cancelled(self):
        headers = ["Symbol", "Side", "Type", "Qty", "Limit Price", "Stop Price", "Status", "Placing Time", "Order ID"]
        rows = [[osh.Cell(t) for t in r] for r in (
            ["CME_MINI:MNQZ2026", "Sell", "Limit", "1", "26,709.75", "", "Cancelled", "2026-12-10 21:44:57", "4071419332"],
            ["CME_MINI:MNQZ2026", "Buy", "Stop Loss", "1", "", "26,748.50", "Cancelled", "2026-12-10 21:44:57", "4071419333"],
            ["CME_MINI:MNQZ2026", "Buy", "Take Profit", "1", "26,453.00", "", "Cancelled", "2026-12-10 21:44:57", "4071419334"])]
        return osh.Picture("Pasted screenshot", None, headers, rows)

    def test_the_planned_trade_of_orders_that_never_filled(self):
        plan = osh.unfilled_plan([self.cancelled()])
        self.assertEqual((plan["side"], plan["type"], plan["qty"], plan["entry"], plan["stop"], plan["target"]),
                         ("Sell", "Limit", 1.0, 26709.75, 26748.5, 26453.0))
        self.assertEqual(plan["placed"], "2026-12-10 21:44:57")
        note = osh.unfilled_note(plan)
        self.assertIn("Order never filled (3 Cancelled): Sell Limit at 26,709.75, stop loss 26,748.50, take profit "
                      "26,453.00, placed 2026-12-10 21:44:57", note)

    def test_pasted_it_can_fill_in_the_trade_anyway(self):
        dialog = osv.OrdersShotDialog(None, TODAY, pictures=[self.cancelled()], allow_unfilled=True)
        self.addCleanup(dialog.deleteLater)
        self.assertTrue(dialog.go.isEnabled())
        self.assertEqual(dialog.go.text(), "Fill in the trade")
        self.assertIn("says in its notes that the order never filled", dialog.picture_note.text())
        dialog._continue()
        self.assertEqual(dialog.payload["fills"], [])
        self.assertEqual(dialog.payload["unfilled"]["entry"], 26709.75)

    def test_a_picture_with_a_fill_still_goes_to_the_review(self):
        pic = self.cancelled()
        pic.rows[0][6] = osh.Cell("Filled")
        self.assertFalse(osh.never_filled(pic))
        self.assertIsNone(osh.unfilled_plan([pic]))

    def test_paper_trading_orders_point_to_order_history(self):
        headers = ["Symbol", "Side", "Type", "Qty", "Fill Price", "Status", "Placing Time", "Order ID"]
        rows = [[osh.Cell("CME_MINI:MNQZ2026"), osh.Cell("Sell"), osh.Cell("Market"), osh.Cell("1"),
                 osh.Cell("26,582.50"), osh.Cell("Filled"), osh.Cell("2026-12-10 21:44:57"), osh.Cell("4071419332")]]
        dialog = osv.OrdersShotDialog(None, TODAY, pictures=[osh.Picture("Pasted screenshot", None, headers, rows)])
        self.addCleanup(dialog.deleteLater)
        self.assertFalse(dialog.go.isEnabled())
        self.assertIn("Order history", dialog.picture_note.text())
        self.assertIn("Order history", dialog.go.toolTip())

    def test_a_switched_off_continue_looks_switched_off(self):
        for look in ("style_classic.py", "style_phone.py", "style_lab.py"):
            self.assertIn("QPushButton#primary:disabled", (CODE / look).read_text(encoding="utf-8"), look)


class MarkWithNothingSelected(unittest.TestCase):
    """Mark selected as checked after a click on the table's empty part: nothing is selected any more, but the strip
    still shows the last cell clicked. The button checks that cell, then selects the next marked one."""
    HEADERS = ["Symbol", "Side", "Type", "Qty", "Fill Price", "Status", "Order ID"]

    def setUp(self):
        mark = "read with low confidence: check it"
        self.pic = osh.Picture("Pasted screenshot", None, list(self.HEADERS), [
            [osh.Cell("CME_MINI:MNQZ2026", mark), osh.Cell("Sell"), osh.Cell("Market"), osh.Cell("1"),
             osh.Cell("26,582.50"), osh.Cell("Filled"), osh.Cell("3911")]
            for _ in range(3)])
        self.dialog = osv.OrdersShotDialog(None, TODAY, pictures=[self.pic])
        self.dialog.show()
        QApplication.processEvents()

    def tearDown(self):
        self.dialog.deleteLater()

    def test_the_cell_in_the_strip_is_checked_then_the_next_mark_is_selected(self):
        from PySide6.QtCore import QPoint
        from PySide6.QtTest import QTest
        table = self.dialog.table
        rect = table.visualItemRect(table.item(1, 0))
        QTest.mouseClick(table.viewport(), Qt.LeftButton, pos=rect.center())
        QTest.mouseClick(table.viewport(), Qt.LeftButton, pos=QPoint(rect.center().x(), table.viewport().height() - 4))
        self.assertEqual(table.selectedItems(), [])
        self.assertEqual((table.currentRow(), table.currentColumn()), (1, 0))
        QTest.mouseClick(self.dialog.checked_btn, Qt.LeftButton)
        self.assertEqual([row[0].checked for row in self.pic.rows], [False, True, False])
        self.assertEqual(self.pic.doubts(), 2)
        self.assertEqual((table.currentRow(), table.currentColumn()), (2, 0))   # on to the next mark
        QTest.mouseClick(self.dialog.checked_btn, Qt.LeftButton)
        self.assertEqual((table.currentRow(), table.currentColumn()), (0, 0))   # round to the start
        QTest.mouseClick(self.dialog.checked_btn, Qt.LeftButton)
        self.assertEqual(self.pic.doubts(), 0)
        self.assertFalse(self.dialog.checked_btn.isEnabled())

    def test_a_selection_without_a_mark_checks_only_the_cell_in_the_strip(self):
        self.dialog.table.setCurrentCell(2, 0)
        self.dialog.table.item(2, 1).setSelected(True)   # Side: nothing to check there
        self.dialog.table.item(2, 0).setSelected(False)
        self.dialog.mark_checked()
        self.assertEqual([row[0].checked for row in self.pic.rows], [False, False, True])


class WithoutTesseract(unittest.TestCase):
    def test_the_install_help_is_shown_and_nothing_is_read(self):
        dialog = osv.OrdersShotDialog(None, TODAY)
        with mock.patch.object(osv.osh, "find_tesseract", return_value=None), \
                mock.patch.object(QMessageBox, "information") as told:
            dialog.add_image(QImage(10, 10, QImage.Format_RGB32), "x.png")
        self.assertIn("Tesseract", told.call_args.args[2])
        self.assertEqual(dialog.pictures, [])
        with mock.patch.object(osh, "find_tesseract", return_value=None):
            self.assertEqual(osh.read_picture(QImage(10, 10, QImage.Format_RGB32), "x", TODAY).error,
                             osh.TESSERACT_MISSING)


class Wiring(unittest.TestCase):
    def test_the_menus_offer_it(self):
        main = (CODE / "main.py").read_text(encoding="utf-8")
        self.assertIn('"Import from Orders screenshot…", self.import_orders_shot', main)
        self.assertIn("self.review_fills(dialog.payload)", main)
        journal = (CODE / "journal_view.py").read_text(encoding="utf-8")
        self.assertIn("self.import_btn.clicked.connect(lambda: self.importRequested.emit())", journal)
        self.assertIn("self.journal.importRequested.connect(self.import_orders_shot)", main)

    def test_the_review_says_where_the_fills_came_from(self):
        view = (CODE / "fill_review_view.py").read_text(encoding="utf-8")
        self.assertIn('TITLE = "Review trade"', view)
        self.assertIn("self.setWindowTitle(TITLE)", view)


if __name__ == "__main__":
    unittest.main()
