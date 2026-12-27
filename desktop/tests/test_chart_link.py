"""View on chart: the exact link the app opens, and the buttons on a trade and on a Gallery card.

    https://www.tradingview.com/chart/?symbol=<TV symbol>&interval=<TV interval>

Nothing here starts a browser, or goes online.

Run:  python -I -B -X utf8 -m unittest discover -s tests -p "test_chart_link.py" -v
"""
from __future__ import annotations

import atexit
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

CODE = Path(__file__).resolve().parents[1]
if "config" not in sys.modules:
    WORK = tempfile.mkdtemp(prefix="tj-chart-link-")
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

from PySide6.QtCore import QUrl  # noqa: E402
from PySide6.QtGui import QDesktopServices, QPixmap  # noqa: E402
from PySide6.QtWidgets import QApplication, QPushButton  # noqa: E402

APP = QApplication.instance() or QApplication(["test_chart_link"])

import style  # noqa: E402

style.apply_theme(APP)

import chart_link  # noqa: E402
import gallery_view  # noqa: E402
import journal_view  # noqa: E402
from db import Database, Trade, TradeExit  # noqa: E402

TV = "https://www.tradingview.com/chart/"
GOLD = "Micro Gold (COMEX)"


class TheLink(unittest.TestCase):
    """The link format, pinned character for character."""

    def test_the_symbol(self):
        for typed, sent in (("MNQ", "CME_MINI%3AMNQ1%21"), (GOLD, "COMEX_MINI%3AMGC1%21"),
                            ("BINANCE:ETHUSDT", "BINANCE%3AETHUSDT"), ("eurusd", "EURUSD"),
                            ("Micro E-mini S&P (MES)", "MES"), ("S&P 500", "S%26P500")):
            with self.subTest(symbol=typed):
                self.assertEqual(chart_link.chart_url(typed), TV + "?symbol=" + sent + "&interval=15")

    def test_the_exact_contract_beats_the_continuous_chart(self):
        self.assertEqual(chart_link.chart_url(GOLD, (), tv_override="COMEX_MINI:MGCZ2026"),
                         TV + "?symbol=COMEX_MINI%3AMGCZ2026&interval=15")

    def test_the_interval(self):
        for labels, sent in (([], "15"), (["", "Other", "4H", "1m"], "240"), (["Daily"], "D"), (["2h"], "120"),
                             (["Weekly"], "W"), (["3 days"], "3D"), (["nonsense"], "15")):
            with self.subTest(labels=labels):
                self.assertTrue(chart_link.chart_url("MNQ", labels).endswith(f"&interval={sent}"))

    def test_missing_symbol(self):
        self.assertEqual(chart_link.chart_problem("MNQ"), "")
        for symbol in ("", "   ", None):
            with self.subTest(symbol=symbol):
                self.assertEqual(chart_link.chart_problem(symbol), "add symbol first")
                self.assertIsNone(chart_link.chart_url(symbol))


class Buttons(unittest.TestCase):
    """The button at the top of a trade and the one on each Gallery card build the same link and open it."""

    def setUp(self):
        patcher = mock.patch.object(QDesktopServices, "openUrl")
        self.opened = patcher.start()
        self.addCleanup(patcher.stop)
        folder = Path(tempfile.mkdtemp(prefix="tj-chart-buttons-", dir=DATA))
        self.db = Database(folder / "journal.db")
        self.addCleanup(self.db.close)
        self.trade_id = self.db.save_trade(Trade(
            trade_date="2026-12-03", trade_time="10:00", symbol=GOLD, contract="MGCZ2026", entry_price=4100.0,
            stop_price=4095.0, target_price=4120.0, contracts=2.0,
            exits=[TradeExit("partial", 4110.0, 1.0, 100.0), TradeExit("runner", 4120.0, 1.0, 200.0)]))

    def assertOpened(self, symbol: str = "COMEX_MINI%3AMGCZ2026"):
        self.opened.assert_called_once()
        self.assertEqual(self.opened.call_args.args[0].toString(QUrl.FullyEncoded), f"{TV}?symbol={symbol}&interval=15")

    def editor(self) -> journal_view.TradeEditor:
        ed = journal_view.TradeEditor(self.db)
        self.addCleanup(ed.deleteLater)
        ed.load(self.db.trade(self.trade_id))
        return ed

    def card(self, t: Trade) -> QPushButton:
        card = gallery_view.GalleryCard(t, {}, [], QPixmap(), lambda *_: None, lambda *_: None, lambda *_: None,
                                        get_contract=lambda trade: trade.contract)
        self.addCleanup(card.deleteLater)
        (button,) = [b for b in card.findChildren(QPushButton) if b.text().startswith("View on chart")]
        return button

    def test_the_trade_button(self):
        ed = self.editor()
        self.assertTrue(ed.chart_btn.isEnabled())
        self.assertEqual(ed.chart_btn.text(), "View on chart")
        self.assertIn("COMEX_MINI:MGCZ2026", ed.chart_btn.toolTip())
        ed.chart_btn.click()
        self.assertOpened()

    def test_it_works_without_a_time(self):
        ed = self.editor()
        ed.time.setText("")
        self.assertTrue(ed.chart_btn.isEnabled())
        ed.view_on_chart()
        self.assertOpened()

    def test_a_new_trade_waits_for_a_symbol(self):
        ed = journal_view.TradeEditor(self.db)
        self.addCleanup(ed.deleteLater)
        ed.load(Trade(trade_date="2026-12-03"))
        ed._refresh_chart_button()
        self.assertFalse(ed.chart_btn.isEnabled())
        self.assertEqual(ed.chart_btn.text(), "View on chart · add symbol first")
        ed.view_on_chart()
        self.opened.assert_not_called()

    def test_the_gallery_card(self):
        button = self.card(self.db.trade(self.trade_id))
        self.assertTrue(button.isEnabled())
        button.click()
        self.assertOpened()

    def test_a_gallery_card_without_a_symbol(self):
        t = self.db.trade(self.trade_id)
        t.symbol = ""
        button = self.card(t)
        self.assertFalse(button.isEnabled())
        self.assertEqual(button.text(), "View on chart · add symbol first")


if __name__ == "__main__":
    unittest.main()
