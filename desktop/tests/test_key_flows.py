"""The key flows of the PC app, each from where you start it to what the journal shows afterwards, through the real
code and its real entry points. The other test files go into every corner; these say that the whole way works.

  1. An Orders screenshot: TradingView's Orders table as read from a picture goes to the review window, which saves
     the trade (two partial exits, a stop and a take profit per contract), and the journal shows it.
  2. CSV import with an Orders file: the Import window reads both files, saves the trades, the journal shows them.
  3. View on chart: the TradingView link the journal opens, with the trade's contract and timeframe.
  4. Backup, then restore on a clean install: the first-run window's Restore, the restart, every trade is back.
  5. Updating: a newer version is found, installed, started by the launcher, and opens the same journal.

Nothing here touches the live journal or the internet: the data folder is a fresh temp folder, emptied before each
test, and everything that would go online is answered by a small server on this PC.

Run:  python -I -B -X utf8 -m unittest discover -s tests -p "test_key_flows.py" -v
"""
from __future__ import annotations

import atexit
import json
import threading
import os
import shutil

import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

CODE = Path(__file__).resolve().parents[1]
if "config" not in sys.modules:
    WORK = tempfile.mkdtemp(prefix="tj-key-flows-")
    os.environ["AFTERBELL_JOURNAL_DIR"] = WORK
    atexit.register(shutil.rmtree, WORK, True)
for _path in (str(CODE), str(CODE / "tests")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import config  # noqa: E402
import trader  # noqa: E402, F401

DATA = Path(config.DATA_DIR).resolve()
assert Path(tempfile.gettempdir()).resolve() in DATA.parents, f"{DATA} is not a temp folder, refusing to run"

import shiboken6  # noqa: E402
from PySide6.QtCore import QRect, Qt, QUrl  # noqa: E402
from PySide6.QtGui import QDesktopServices, QScreen  # noqa: E402
from PySide6.QtWidgets import QApplication, QFileDialog, QLabel, QMessageBox  # noqa: E402

APP = QApplication.instance() or QApplication(["test_key_flows"])

import style  # noqa: E402

style.apply_theme(APP)

import backup  # noqa: E402

import main  # noqa: E402
import orders_shot as osh  # noqa: E402
import setup_view  # noqa: E402
import test_update as signing  # a key made up for the tests, and files signed with it  # noqa: E402
import update  # noqa: E402
import update_launcher as installed  # noqa: E402
from db import Database, Trade, TradeExit, TradeImage  # noqa: E402
from fill_review_view import FillReviewDialog  # noqa: E402
from import_view import ImportDialog  # noqa: E402
from widgets import FormScroll  # noqa: E402

SAMPLES_SLTP = CODE / "tests" / "samples_sltp"
GOLD = "Micro Gold (COMEX)"
HEADERS = ["Symbol", "Side", "Type", "Qty", "Limit Price", "Stop Price", "Avg Fill Price", "Status", "Update Time",
           "Order ID"]
# TradingView's Orders table, newest first: bought 2 gold at 4,100, each contract with its own stop (4,095) and target
# (4,110 and 4,120). The first target filled and its stop was cancelled, then the second.
ORDERS = [["MGCZ2026", "Sell", "Stop", "1", "", "4,095.0", "", "Cancelled", "2026-12-03 10:30:00", "105"],
          ["MGCZ2026", "Sell", "Limit", "1", "4,120.0", "", "4,120.0", "Filled", "2026-12-03 10:30:00", "104"],
          ["MGCZ2026", "Sell", "Stop", "1", "", "4,095.0", "", "Cancelled", "2026-12-03 10:10:00", "103"],
          ["MGCZ2026", "Sell", "Limit", "1", "4,110.0", "", "4,110.0", "Filled", "2026-12-03 10:10:00", "102"],
          ["MGCZ2026", "Buy", "Market", "2", "", "", "4,100.0", "Filled", "2026-12-03 10:00:00", "101"]]


def orders_message() -> dict:
    """ORDERS as the screenshot reader gives them (orders_shot.payload), every cell read for sure."""
    picture = SimpleNamespace(label="Orders", error="", activity=False, headers=HEADERS, view="All",
                              rows=[[SimpleNamespace(text=text, open_doubt="") for text in row] for row in ORDERS])
    return osh.payload([picture], "Australia/Sydney", now=datetime(2026, 12, 3, 5, 0, tzinfo=timezone.utc))


def serve(files: dict[str, bytes]) -> tuple[str, HTTPServer]:
    """A small server on this PC in place of the internet: answers GET /name with files[name]."""
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            data = files.get(self.path[1:])
            self.send_response(404 if data is None else 200)
            self.end_headers()
            self.wfile.write(data or b"")

        def log_message(self, *_args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    return f"http://127.0.0.1:{server.server_port}/", server


def events():
    for _ in range(5):
        APP.processEvents()


class Flow(unittest.TestCase):
    def setUp(self):
        shutil.rmtree(DATA, ignore_errors=True)
        DATA.mkdir(parents=True)
        self.told = self.patch(QMessageBox, "information")

    def patch(self, *args, **kwargs):
        patcher = mock.patch.object(*args, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def window(self) -> main.MainWindow:
        """The app's window, on the journal in the data folder."""
        win = main.MainWindow()
        self.addCleanup(self.close, win)
        win.setAttribute(Qt.WA_DontShowOnScreen)
        win.show()
        events()
        return win

    @staticmethod
    def close(win):
        if not shiboken6.isValid(win):   # already closed by the test
            return
        win.journal.editor.dirty = False
        win.close()
        win.db.close()
        win.deleteLater()
        events()

    @staticmethod
    def review(win):
        """The fills of an Orders screenshot reach the review window, and Apply is pressed there."""
        with mock.patch.object(FillReviewDialog, "exec", lambda review: review._apply()):
            win.review_fills(orders_message())
            events()

    @staticmethod
    def listed(win) -> list[str]:
        """The journal's list of trades, as it reads."""
        rows = win.journal.list
        return [" ".join(label.text() for label in rows.itemWidget(rows.item(i)).findChildren(QLabel))
                for i in range(rows.count())]


class KeyFlows(Flow):
    def test_1_an_orders_screenshot_makes_a_trade_with_partials_and_a_stop_and_target_per_contract(self):
        win = self.window()
        self.review(win)

        (t,) = win.db.trades()
        self.assertEqual((t.trade_date, t.trade_time, t.exit_time, t.symbol, t.contract, t.opened, t.contracts),
                         ("2026-12-03", "10:00", "10:30", GOLD, "MGCZ2026", "buy", 2.0))
        self.assertEqual([(x.kind, x.size, x.price, x.pnl) for x in t.exits],
                         [("partial", 1.0, 4110.0, 100.0), ("runner", 1.0, 4120.0, 200.0)])   # $10 a point
        self.assertEqual((t.entry_price, t.stop_price, t.target_price, t.amount, t.outcome),
                         (4100.0, 4095.0, 4120.0, 300.0, "win"))
        self.assertIn("The furthest from the entry, 4120, is used as the Take profit; the other was at 4110 (in Partials).",
                      self.told.call_args.args[2])
        # What the journal shows: the trade in the list, and open in the form.
        self.assertEqual(self.listed(win), ["⚑ Thu 3 · 10:00 am · MGC 25K   Screenshot +$300.00"])
        ed = win.journal.editor
        self.assertEqual((ed.trade.id, ed.entry.text(), ed.stop.text(), ed.target.text(), ed.contracts.text(),
                          ed.amount.text()), (t.id, "4100", "4095", "4120", "2", "300.00"))

    def test_2_csv_import_with_an_orders_file(self):
        win = self.window()
        files = [str(SAMPLES_SLTP / "tradovate_fills_brackets.csv"), str(SAMPLES_SLTP / "tradovate_orders_brackets.csv")]
        self.patch(QFileDialog, "getOpenFileNames", return_value=(files, ""))   # both picked together
        self.patch(ImportDialog, "exec", lambda dialog: dialog.go.click())       # Import, at once
        win.import_csv("tradovate")                       # Import > Tradovate…
        events()

        self.assertEqual(self.told.call_args.args[2],
                         "Imported 28 trades, tagged “Imported”.\nStop loss and risk were filled in on 16; 12 still need "
                         "them: tick “Imported, missing stop or risk” above the Journal list. Strategy and notes are "
                         "blank for you to add.")
        self.assertEqual(len(win.db.trades()), 28)
        # The first: long 2 MNQ at 25,600 with its stop at 25,580 and target at 25,640 in the Orders file; out at
        # the target: +40 points × $2 × 2 = $160, risk 20 points × $2 × 2 = $80.
        (t,) = [t for t in win.db.trades() if (t.trade_date, t.trade_time) == ("2026-12-08", "00:00")]
        self.assertEqual((t.symbol, t.contracts, t.entry_price, t.stop_price, t.target_price, t.take_profits,
                          t.risk_amount, t.amount),
                         ("Micro E-mini NASDAQ (MNQ)", 2.0, 25600.0, 25580.0, 25640.0, [25640.0], 80.0, 160.0))
        self.assertIn("Tue 8 · 12:00 am · MNQ 25K   Imported +$160.00", self.listed(win))
        self.assertEqual(win.statusBar().currentMessage(), "Imported 28 trades")

    def test_3_view_on_chart(self):
        db = Database()
        tid = db.save_trade(Trade(trade_date="2026-12-03", trade_time="10:00", symbol=GOLD, contract="MGCZ2026",
                                  entry_price=4100.0, stop_price=4095.0, target_price=4120.0, contracts=2.0,
                                  exits=[TradeExit("partial", 4110.0, 1.0, 100.0), TradeExit("runner", 4120.0, 1.0, 200.0)]))
        db.close()
        win = self.window()
        win.open_trade(tid)
        opened = self.patch(QDesktopServices, "openUrl")   # no browser is started
        win.journal.editor.chart_btn.click()
        (url,), _ = opened.call_args
        # the exact contract and the timeframe, and nothing else about the trade
        self.assertEqual(url.toString(QUrl.FullyEncoded),
                         "https://www.tradingview.com/chart/?symbol=COMEX_MINI%3AMGCZ2026&interval=15")

    def test_4_backup_then_restore_on_a_clean_install(self):
        db = Database()
        picture = db.new_screenshot_name()
        (config.SHOTS_DIR / picture).write_bytes(b"a chart picture")
        for day in ("2026-11-02", "2026-11-03"):
            db.save_trade(Trade(trade_date=day, trade_time="09:30", symbol=GOLD, outcome="win", amount=150.0,
                                notes="Waited for the retest", images=[TradeImage(picture, "15m")]))
        db.close()
        path = Path(tempfile.mkdtemp(prefix="tj-key-flows-backup-")) / "mine.afterbellbackup"
        self.addCleanup(shutil.rmtree, path.parent, True)
        self.patch(QFileDialog, "getSaveFileName", return_value=(str(path), ""))
        self.patch(QFileDialog, "getOpenFileName", return_value=(str(path), ""))
        win = self.window()
        win.save_backup()                                    # File > Save a backup…
        self.close(win)
        self.assertTrue(path.exists())

        shutil.rmtree(DATA)                                  # a new PC: nothing there yet
        win = self.window()
        self.patch(setup_view.WelcomeDialog, "exec", return_value=setup_view.WelcomeDialog.RESTORE)
        self.patch(QMessageBox, "exec", lambda box: next(b for b in box.buttons() if b.text() == "Restore and restart").click())
        win.welcome()                                        # the first-run window: Restore a backup
        self.assertTrue(win._restart)
        self.assertFalse(win.isVisible())
        self.close(win)

        self.assertEqual(backup.finish_restore(), backup.RESTORED)   # the next start puts it in place
        win = self.window()
        self.assertFalse(setup_view.WelcomeDialog.wanted(win.db))
        win.journal.show_month(2026, 11)
        self.assertEqual(self.listed(win), ["Tue 3 · 9:30 am · MGC 25K +$150.00", "Mon 2 · 9:30 am · MGC 25K +$150.00"])
        self.assertEqual([t.notes for t in win.db.trades()], ["Waited for the retest"] * 2)
        self.assertEqual((config.SHOTS_DIR / picture).read_bytes(), b"a chart picture")

    def test_5_updating_to_a_newer_version_keeps_the_journal(self):
        db = Database()
        db.save_trade(Trade(trade_date="2026-11-02", trade_time="09:30", symbol=GOLD, outcome="win", amount=150.0))
        db.close()
        root = Path(tempfile.mkdtemp(prefix="tj-key-flows-installed-"))
        self.addCleanup(shutil.rmtree, root, True)
        (root / "app" / config.APP_VERSION).mkdir(parents=True)          # this version, installed
        (root / "app" / config.APP_VERSION / "build.json").write_text(signing.build_json(config.APP_VERSION, "aaaaaaaa"))
        (root / "runtime" / "aaaaaaaa").mkdir(parents=True)
        installed.set_current(root, config.APP_VERSION)
        # Version 9.0.0 opens the journal with the journal's own code, says what it found, and says it is open.
        new_app = signing.zipped({"build.json": signing.build_json("9.0.0", "aaaaaaaa"), "__main__.py": (
            f"import sys\nsys.path.insert(0, {str(CODE)!r})\nfrom db import Database\n"
            "open('found.txt', 'w').write(str(len(Database().trades())))\n"
            f"print({installed.OPENED!r}, flush=True)\n")})
        runtime = signing.zipped({"python.txt": "Python"})
        files = {"app.zip": new_app, "runtime.zip": runtime, "update.json": signing.sign({
            "version": "9.0.0", "runtime": "aaaaaaaa", "app": signing.described("app.zip", new_app),
            "libraries": signing.described("runtime.zip", runtime)})}
        address, server = serve(files)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        win = self.window()
        win.updates.address, win.updates.key, win.updates.root = address, signing.KEY, root
        win.updates.check()
        end = time.monotonic() + 20
        while win.updates.busy and time.monotonic() < end:
            APP.processEvents()
            time.sleep(0.01)
        events()
        ready = win.centralWidget().layout().itemAt(0).widget()
        self.assertIn("9.0.0 is ready", ready.text.text())
        ready.go.click()                                     # Restart to update
        self.assertTrue(win._restart)
        self.close(win)

        said = []
        self.patch(installed, "PYTHONW", sys.executable)    # (the runtime here is this Python)
        self.assertEqual(installed.run(root, say=said.append), 0)   # what the restart starts
        self.assertEqual(said, [])
        self.assertEqual(installed.current(root), {"version": "9.0.0", "previous": config.APP_VERSION, "failed": ""})
        self.assertEqual((root / "app" / "9.0.0" / "found.txt").read_text(), "1")
        self.assertTrue((DATA / "journal.before-update.db").exists())   # the journal as it was, kept just in case


class BackButton(Flow):
    def test_a_trade_opened_from_the_assistant_leads_back_to_the_answer(self):
        import ask as ask_module
        win = self.window()
        year = f"{config.home_zone.today().year}"
        tid = win.db.save_trade(Trade(trade_date=f"{year}-12-01", trade_time="10:00", symbol="MNQ", outcome="win",
                                      amount=675.0))
        win.db.save_trade(Trade(trade_date=f"{year}-12-02", trade_time="10:00", symbol="MNQ", outcome="loss", amount=100.0))
        win.tabs.setCurrentWidget(win.review)
        events()
        panel = win.review.assistant
        panel.ask("Best trades this year")
        events()
        links = [label for label in panel.findChildren(QLabel) if f'href="{ask_module.TRADE_LINK}{tid}"' in label.text()]
        self.assertTrue(links, "the answer lists the trade")
        links[0].linkActivated.emit(f"{ask_module.TRADE_LINK}{tid}")   # as a click on it does
        events()
        self.assertIs(win.tabs.currentWidget(), win.journal)
        self.assertEqual(win.journal.editor.trade.id, tid)
        self.assertFalse(win.journal.back_btn.isHidden())
        self.assertEqual(win.journal.back_btn.text(), "←  Back to Review")

        win.journal.back_btn.click()
        events()
        self.assertIs(win.tabs.currentWidget(), win.review)
        self.assertTrue(win.journal.back_btn.isHidden())
        self.assertTrue(any(shiboken6.isValid(label) and f"{ask_module.TRADE_LINK}{tid}" in label.text()
                            for label in panel.findChildren(QLabel)), "the answer is still there")

        win.tabs.setCurrentWidget(win.journal)   # going to the Journal by hand: nothing to go back to
        events()
        self.assertTrue(win.journal.back_btn.isHidden())


class Feedback(Flow):
    """No personal email ships in the app: without an address there is no Send feedback, rather than a broken one."""

    @staticmethod
    def help_items(win) -> list[str]:
        menu = next(a.menu() for a in win.menuBar().actions() if a.text() == "&Help")
        return [a.text() for a in menu.actions()]

    def test_the_app_ships_without_an_address_and_shows_no_send_feedback(self):
        self.assertEqual(config.FEEDBACK_EMAIL, "")
        win = self.window()
        self.assertNotIn(win.feedback_btn, win.statusBar().findChildren(type(win.feedback_btn)))
        self.assertFalse(win.feedback_btn.isVisible())
        self.assertNotIn("Send feedback…", self.help_items(win))

    def test_with_an_address_it_is_bottom_right_and_in_help(self):
        self.patch(main, "FEEDBACK_EMAIL", "feedback@example.com")
        win = self.window()
        self.assertTrue(win.feedback_btn.isVisible())
        self.assertIn("Send feedback…", self.help_items(win))


class SmallScreen(Flow):
    """A laptop, or a PC at 150 %: 1280 × 720 to work with."""

    def setUp(self):
        super().setUp()
        self.patch(QScreen, "availableGeometry", return_value=QRect(0, 0, 1280, 680))

    def test_the_window_opens_on_the_screen(self):
        win = self.window()
        self.assertLessEqual(win.width(), 1280)
        self.assertLessEqual(win.height(), 680)

    def test_the_gallery_with_its_filters_fits_on_the_screen(self):
        win = self.window()
        for name in ("Opening range breakout on the retest", "London session liquidity sweep"):
            win.db.add_strategy(name)
        win.db.add_tag("mistake", "Moved the stop too early on the news")
        for i, outcome in enumerate(("win", "loss", "breakeven") * 4):
            win.db.save_trade(Trade(trade_date=f"2026-12-0{i % 5 + 1}", trade_time="10:00", symbol="MGC", outcome=outcome,
                                    amount=1234.5, needs_review=True))
        win.tabs.setCurrentWidget(win.review)
        events()
        self.assertLessEqual(win.minimumSizeHint().width(), 1280)

    def test_a_trade_never_scrolls_sideways(self):
        win = self.window()
        win.db.save_trade(Trade(trade_date="2026-12-03", trade_time="10:00", exit_time="10:45", symbol="MGC",
                                outcome="win", amount=140.5, entry_price=4100, stop_price=4090, target_price=4130,
                                contracts=2, risk_amount=80))
        win.resize(1280, 680)
        win.journal.show_month(2026, 12)
        win.journal.open_trade(win.db.trades()[0].id)
        events()
        scroll = win.journal.editor.findChild(FormScroll)
        self.assertEqual(scroll.horizontalScrollBar().maximum(), 0)
        self.assertLessEqual(win.width(), 1280)


class GalleryMemory(Flow):
    def test_a_picture_replaced_or_deleted_is_not_kept_in_memory(self):
        """Every picture the gallery showed stayed in memory until the app closed (about 1 MB each), so replacing
        screenshots, or deleting trades, made it grow all day."""
        from PySide6.QtGui import QColor, QImage
        picture = QImage(1600, 900, QImage.Format_RGB32)
        picture.fill(QColor("#335577"))
        win = self.window()
        trade_id = None
        for n in range(5):
            name = f"shot-{n}.png"
            self.assertTrue(picture.save(str(config.SHOTS_DIR / name)))
            t = win.db.trade(trade_id) if trade_id else Trade(trade_date="2026-12-03", trade_time="10:00", symbol="MGC")
            t.images = [TradeImage(name)]
            trade_id = win.db.save_trade(t)
            win.tabs.setCurrentWidget(win.journal)
            win.tabs.setCurrentWidget(win.review)
            events()
        self.assertEqual(set(win.gallery._thumbs), {"shot-4.png"})
        win.db.delete_trade(trade_id)
        win.tabs.setCurrentWidget(win.journal)
        win.tabs.setCurrentWidget(win.review)
        events()
        self.assertEqual(win.gallery._thumbs, {})


if __name__ == "__main__":
    unittest.main()
