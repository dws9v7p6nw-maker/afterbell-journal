"""Afterbell Journal — entry point."""
import os
import sys
import threading
import time

import app_log
import one_window

if __name__ == "__main__":   # before the rest is loaded: that can go wrong too, and it reads the journal's settings
    if not one_window.take():
        import update
        update.tell_launcher(update.installed.NO_WINDOW)
        sys.exit()
    CRASHED = app_log.start()
    import backup
    RESTORED = backup.finish_restore()

import base64

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QLocale, Qt, QTimer
from PySide6.QtGui import QAction, QActionGroup, QFont, QImage, QKeySequence
from PySide6.QtWidgets import (
    QApplication, QFileDialog, QFrame, QHBoxLayout, QMainWindow, QMessageBox, QPushButton, QScrollArea,
    QTabWidget, QVBoxLayout, QWidget,
)

from app_log import LOG_PATH, log, log_error
from backup_view import not_saved, restore_backup, save_backup
from config import APP_NAME, DATA_DIR, FEEDBACK_EMAIL
from db import Database, MissedRead, Trade
from fill_review import describe_tables as fs_describe, known_positions, parse_payload, sightings_of
from fill_review_view import TITLE as REVIEW_TITLE, FillReviewDialog, bring_to_front
from feedback import open_feedback
from help_view import AboutDialog, ReportDialog
import home_zone
from import_view import run_import
import orders_shot as osh
from orders_shot_view import OrdersShotDialog, zones as shot_zones
from journal_view import ORDERS_SHOT, JournalView
from review_view import ReviewView
from setup_view import TimeZoneDialog, WelcomeDialog
from stats_view import StatsView
from strategies_view import QuestionManager, StrategyManager
import style
from style import apply_theme, make_icon
import sources
import trade_import
from tag_manager import AccountManager, SymbolManager, TagManager, TimeframeManager
from update import restart_command
from update_view import add_updates
from widgets import as_written


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.db = Database()
        self.setWindowTitle(APP_NAME)
        room = QApplication.primaryScreen().availableGeometry()   # never bigger than the screen (a laptop, or 150 %)
        self.resize(min(1440, room.width()), min(900, room.height() - 40))

        self.tabs = QTabWidget(documentMode=True)
        self.tabs.tabBar().setObjectName("mainTabBar")
        self.tabs.tabBar().setDrawBase(False)
        self.journal = JournalView(self.db)
        self.journal.editor.orders_picture = self.paste_orders_picture   # a pasted Orders table makes the whole trade
        self.review = ReviewView(self.db)  # Gallery + Calendar sub-tabs
        self.gallery = self.review.gallery
        self.stats = StatsView(self.db)
        self.tabs.addTab(self.journal, "Journal")
        self.tabs.addTab(self.review, "Review")
        self.tabs.addTab(self.stats, "Stats")
        self.tabs.currentChanged.connect(self._on_tab)
        self.review.openTrade.connect(self.open_trade)
        self.journal.backRequested.connect(self.go_back)
        self.journal.importRequested.connect(
            lambda key: self.import_orders_shot() if key == ORDERS_SHOT else self.import_csv(key))
        self.gallery.reviewChanged.connect(self.journal.review_flag_cleared)
        content_max = getattr(style, "CONTENT_MAX", 0)  # design-lab looks: the work area stops growing on wide screens
        if content_max:
            shell = QWidget(objectName="page")
            row = QHBoxLayout(shell)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(0)
            row.addStretch(1)
            row.addWidget(self.tabs, 1000)
            row.addStretch(1)
            self.tabs.setMaximumWidth(max(content_max, self.tabs.minimumSizeHint().width()))
        self.pages = shell if content_max else self.tabs
        central = QWidget(objectName="page")
        column = QVBoxLayout(central)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        column.addWidget(self.pages, 1)
        self.setCentralWidget(central)
        self.updates = add_updates(self)
        # Bottom right of the window: an email to the developer (feedback.py). Only when there is an address for it.
        self.feedback_btn = QPushButton("Send feedback", objectName="link")
        self.feedback_btn.setToolTip("Opens an email to the developer in your own mail app")
        self.feedback_btn.clicked.connect(lambda: open_feedback(self))
        if FEEDBACK_EMAIL:
            self.statusBar().addPermanentWidget(self.feedback_btn)
        self._build_menu()

        # Fills read from Orders screenshots are reviewed here (see fill_review_view.py).
        self._fill_dialog: FillReviewDialog | None = None
        self._importing = False  # a CSV Import window is open
        self._restoring = False  # a backup is being restored: the journal is about to be replaced
        self._fills_open = False  # fills are being dealt with: until the end of their review

        self._tag_sources()  # trades read before the Source tags existed get theirs now
        self._fit_screen(room)

    def _fit_screen(self, room):
        """On a screen too small for everything the tabs hold (a small laptop, or Windows' scaling at 125 % and up), the
        pages scroll inside the window instead of the window going past the bottom (or the side) of the screen, where
        nothing can be reached. On a screen with room, nothing changes."""
        need = self.minimumSizeHint()
        if need.width() <= room.width() and need.height() <= room.height() - 40:   # (40: the window's title bar)
            return
        column = self.centralWidget().layout()
        at = column.indexOf(self.pages)
        column.removeWidget(self.pages)
        self.page_scroll = QScrollArea(widgetResizable=True, frameShape=QFrame.NoFrame)
        self.page_scroll.setWidget(self.pages)
        column.insertWidget(at, self.page_scroll, 1)
        self.centralWidget().updateGeometry()   # the window's smallest size, worked out again now: it was for the pages
        self.layout().invalidate()              # as they were, and would make the window too big when it is shown
        self.layout().activate()
        self.resize(min(self.width(), room.width() - 16), min(self.height(), room.height() - 40))   # (16: its sides)

    def _tag_sources(self) -> set[int]:
        """Gives trades their Source tag (Screenshot / Imported) from their fills; returns the trades that got one."""
        try:
            tagged = sources.apply(self.db)
        except Exception:  # a tag must never stop the journal
            log_error("giving trades their Source tag")
            return set()
        if tagged:
            self.journal.reload_tags()
            self.journal.fills_applied(tagged)
        return tagged

    def review_fills(self, payload: dict):
        """Fills read from Orders screenshots: show what they match and let you choose what to apply."""
        try:   # before anything can turn the review away: a moved stop is only known from what earlier screenshots saw
            self.db.add_sightings(sightings_of(parse_payload(payload), known_positions(self.db)))
        except Exception:  # the review still opens, and says what is wrong with the message
            log_error("remembering the orders")
        try:
            self._review_fills(payload)
        except Exception:  # the app has no console: record it rather than lose it
            log_error("review_fills")
            QMessageBox.warning(self, REVIEW_TITLE, "Something went wrong showing the fills. "
                                                    f"Details are in {LOG_PATH}")

    def _review_fills(self, payload: dict):
        log(f"journal got the fills (review already open: {self._fill_dialog is not None})")
        if self._fill_dialog is not None:  # one review at a time
            bring_to_front(self._fill_dialog)
            self.statusBar().showMessage("Finish the open review first, then try again.", 8000)
            return
        if self._fills_open:  # a second click while the review is being prepared
            self.statusBar().showMessage("Still getting the last fills ready — one moment.", 5000)
            return
        if self._importing:  # an Import window is open: both would decide about the same trades
            self.statusBar().showMessage("Finish or cancel the Import window first, then try again.", 8000)
            return
        if self._restoring:
            return
        if self.isMinimized():
            self.showNormal()
        self.raise_()
        self.activateWindow()
        self._fills_open = True
        try:
            self._show_fill_review(payload)
        finally:
            self._fills_open = False

    def _new_trade_settled(self, title: str, what: str) -> bool:
        """A new trade typed in the editor and not saved yet is in no list the review or an import compares with, so
        the same trade would be made a second time (and then saved twice once the editor's copy is saved too). Asks to
        save it first. False = cancelled (or it couldn't be saved): `what` is not to go ahead, and the typing stays."""
        editor = self.journal.editor
        if not editor.dirty or editor.trade.id is not None:  # an edited trade already saved is left alone (busy_id)
            return True
        choice = QMessageBox.question(
            self, title, f"The new trade you're typing isn't saved yet, so {what} can't see that it's already in your "
                         "journal and could add it a second time.\n\nSave it first? (Cancel: nothing happens. Save "
                         "or discard the new trade yourself, then try again.)",
            QMessageBox.Save | QMessageBox.Cancel, QMessageBox.Save)
        return choice == QMessageBox.Save and editor.save()

    def _show_fill_review(self, payload: dict):
        if not self._new_trade_settled(REVIEW_TITLE, "the review"):
            log("review not opened: a new trade in the editor isn't saved")
            self.statusBar().showMessage("These fills were not looked at. Save or discard the new trade, then "
                                         "try again.", 10000)
            return
        editor = self.journal.editor
        busy = editor.trade.id if editor.dirty else None
        try:
            self._fill_dialog = FillReviewDialog(self.db, payload, busy, self)
        except Exception as e:  # a malformed message must never take the journal down
            log_error("building the review window")
            QMessageBox.warning(self, REVIEW_TITLE, as_written(f"Couldn't read the fills:\n{e}"))
            return
        try:
            self._fill_dialog.exec()
            changed = self._fill_dialog.applied
            open_id = self._fill_dialog.open_trade_id
            blank_prices = self._fill_dialog.blank_prices
        finally:
            self._fill_dialog = None
        if changed:
            self._tag_sources()
            self.journal.fills_applied(changed)
            self._on_tab(self.tabs.currentIndex())
        if open_id is not None:
            self.open_trade(open_id)  # asks first if the open trade has unsaved edits
        self.journal.flag_blank_prices(blank_prices)  # take profit / stop loss the chart picture couldn't give

    def _build_menu(self):
        file_menu = self.menuBar().addMenu("&File")
        self._action(file_menu, "Import from Orders screenshot…", self.import_orders_shot)
        import_menu = file_menu.addMenu("Import trades from CSV")
        for key, label in trade_import.SOURCES.items():
            self._action(import_menu, f"{label}…", lambda _=False, key=key: self.import_csv(key))
        self._action(file_menu, "Export trades to CSV…", self.export_csv)
        self._action(file_menu, "Save a backup…", self.save_backup)
        self._action(file_menu, "Restore a backup…", self.restore_backup)
        self._action(file_menu, "Open data folder", self.open_data_folder)
        file_menu.addSeparator()
        self._action(file_menu, "Quit", self.close, QKeySequence.Quit)
        accounts_menu = self.menuBar().addMenu("&Accounts")
        self._action(accounts_menu, "Manage accounts…", self.manage_accounts)
        tags_menu = self.menuBar().addMenu("&Tags")
        self._action(tags_menu, "Manage tags…", self.manage_tags, "Ctrl+T")
        self._action(tags_menu, "Manage strategies and checklists…", self.manage_strategies)
        self._action(tags_menu, "Manage questions…", self.manage_questions)
        self._action(tags_menu, "Manage symbols…", self.manage_symbols)
        self._action(tags_menu, "Manage timeframes…", self.manage_timeframes)
        view_menu = self.menuBar().addMenu("&View")
        for i, name in enumerate(("Journal", "Review", "Stats")):
            self._action(view_menu, name, lambda _=False, i=i: self.tabs.setCurrentIndex(i), f"Ctrl+{i + 1}")
        view_menu.addSeparator()
        self._action(view_menu, "Time zone…", self.change_zone)
        view_menu.addSeparator()
        look_menu = view_menu.addMenu("Look")  # the two looks, then the three design previews (style.py)
        looks = QActionGroup(self)
        for group in (style.LOOKS, style.LAB_LOOKS):
            if group is style.LAB_LOOKS:
                look_menu.addSeparator()
            for key, label in group.items():
                act = QAction(label, self, checkable=True, checked=key == style.LOOK)
                act.triggered.connect(lambda _=False, key=key: self.set_look(key))
                looks.addAction(act)
                look_menu.addAction(act)
        help_menu = self.menuBar().addMenu("&Help")
        if FEEDBACK_EMAIL:
            self._action(help_menu, "Send feedback…", lambda: open_feedback(self))
        self._action(help_menu, "Save a report for the developer…", lambda: ReportDialog(self.db, self).exec())
        self._action(help_menu, f"About {APP_NAME}", lambda: AboutDialog(self.updates.told(), self).exec())

    def _action(self, menu, text, slot, shortcut=None):
        act = QAction(text, self)
        if shortcut:
            act.setShortcut(QKeySequence(shortcut))
        act.triggered.connect(slot)
        menu.addAction(act)
        return act

    def _on_tab(self, _index):
        current = self.tabs.currentWidget()
        if current is not self.journal:
            self.journal.hide_back()   # it only leads back from a trade you were sent to
        if current in (self.review, self.stats):
            current.refresh()
        elif current is self.journal:   # a strategy may have been added on a missed read
            self.journal.editor.reload_strategies()

    def open_trade(self, trade_id: int):
        came_from = self.tabs.currentWidget()
        self.tabs.setCurrentWidget(self.journal)
        self.journal.open_trade(trade_id)
        if came_from is not self.journal:   # e.g. a trade in an Assistant answer: "Back to Review" returns to it
            self._back_to = came_from
            self.journal.show_back(self.tabs.tabText(self.tabs.indexOf(came_from)))

    def go_back(self):
        """Back to the tab the trade was opened from. The Assistant's answer, the calendar month and the gallery are
        as you left them."""
        self.tabs.setCurrentWidget(getattr(self, "_back_to", None) or self.review)

    def _managed(self, window):
        """Opens a Manage… window. Once it's closed, the journal's buttons (tags, accounts, symbols, strategies)
        and the open tab show what changed."""
        window.exec()
        self.journal.reload_tags()
        self._on_tab(self.tabs.currentIndex())

    def manage_tags(self):
        self._managed(TagManager(self.db, self))

    def manage_accounts(self):
        self._managed(AccountManager(self.db, self))

    def manage_timeframes(self):
        TimeframeManager(self.db, self).exec()
        self.journal.editor.reload_timeframes()

    def manage_symbols(self):
        self._managed(SymbolManager(self.db, self))

    def manage_strategies(self):
        self._managed(StrategyManager(self.db, self.journal.editor.unsaved_answers(), self))

    def manage_questions(self):
        self._managed(QuestionManager(self.db, None, self.journal.editor.unsaved_answers(), self))

    def change_zone(self):
        if not self.db.has_records() and not (self.journal.confirm_leave() and self.review.missed.confirm_leave()):
            return
        if self.db.has_records():
            QMessageBox.information(
                self, "Time zone", f"Your journal is on {home_zone.label()}.\n\nThis can’t be changed once something is "
                                   "logged: every saved time means the time there, so a change would move your trades to "
                                   "another moment.")
            return
        TimeZoneDialog(self.db, self).exec()
        self._start_blank()

    def welcome(self):
        """A short set-up, the first time the journal opens."""
        if WelcomeDialog.wanted(self.db):
            while WelcomeDialog(self.db, self).exec() == WelcomeDialog.RESTORE:
                if self.restore_backup():
                    return
            self._start_blank()

    def _start_blank(self):
        """Nothing is logged yet: the empty forms, on the journal's own clock."""
        self.journal.editor.load(Trade())
        self.review.missed.editor.load(MissedRead())
        today = home_zone.today()
        self.journal.show_month(today.year, today.month)

    def paste_orders_picture(self, img: QImage) -> bool:
        """A picture pasted, dropped or uploaded into a trade. When it shows TradingView's Orders table, the whole trade
        comes from it: times, contracts, entry and exit, stop, take profits, partials and P/L, worked out by
        fill_review.py, then the trade review (the picture is kept with the trade). Readings that
        need checking are shown next to the picture first. False = no Orders table in it (or another
        window is busy): the chart's price and time readers go on as before."""
        if (self._fill_dialog is not None or self._importing or self._restoring
                or img.isNull() or osh.find_tesseract() is None):
            return False
        self.statusBar().showMessage("Looking for the Orders table in the picture…")
        QApplication.setOverrideCursor(Qt.WaitCursor)
        QApplication.processEvents()
        try:
            pic = osh.read_picture(img, "Pasted screenshot")
        except Exception:  # a strange picture must never take the journal down
            log_error("reading a pasted screenshot")
            return False
        finally:
            QApplication.restoreOverrideCursor()
            self.statusBar().clearMessage()
        if pic.error == osh.NOT_ENGLISH:   # TradingView's Orders in another language: say why nothing came of it
            QMessageBox.information(self, "Orders screenshot", pic.error)
            return False
        if pic.error or not (pic.activity or "status" in pic.columns):
            return False   # a chart, or a table that isn't TradingView's Orders
        payload = osh.payload([pic], shot_zones()[0])
        if pic.doubts() or pic.activity or not payload["fills"]:
            # Something to check, or paper trading's Orders without their Activity log: the Orders screenshot window,
            # with this picture in it, where more pictures can be added.
            self._importing = True
            try:
                dialog = OrdersShotDialog(self, pictures=[pic], title="Pasted screenshot: check the marked readings",
                                          allow_unfilled=True)
                bring_to_front(dialog)
                dialog.exec()
            finally:
                self._importing = False
            if dialog.payload is None:
                return True   # cancelled: the picture was for the Orders table, not the trade's chart
            payload = dialog.payload
            if not payload["fills"] and payload.get("unfilled"):
                self._fill_unfilled(payload["unfilled"], payload["timeZone"]["name"], img)
                return True
        payload["screenshot"] = _png_url(img)   # kept with the trade
        log(f"pasted Orders screenshot: {fs_describe(payload)}")
        self.review_fills(payload)
        return True

    def _fill_unfilled(self, plan: dict, zone: str, img: QImage):
        """Orders that never filled (orders_shot.unfilled_plan) -> the trade being edited (orders_shot.unfilled_values),
        with the picture. Not saved here."""
        from PySide6.QtGui import QPixmap
        values = osh.unfilled_values(plan, zone, self.db.symbols())
        log(f"pasted Orders screenshot, nothing filled: {plan} -> {values['symbol']} {values.get('date')} "
            f"{values.get('time')}")
        self.journal.editor.fill_unfilled(values, QPixmap.fromImage(img))

    def import_orders_shot(self):
        """Import from pictures of TradingView's trading panel (File > Import from Orders screenshot, or the Import
        menu): read on this PC, then the trade review."""
        if self._fill_dialog is not None:  # a review is open already: finish that first
            bring_to_front(self._fill_dialog)
            return
        if self._importing or self._restoring:
            return
        self._importing = True
        try:
            dialog = OrdersShotDialog(self)
            dialog.exec()
        finally:
            self._importing = False
        if dialog.payload is not None:
            log(f"orders screenshot: {fs_describe(dialog.payload)}")
            self.review_fills(dialog.payload)   # what the orders show is remembered first

    def import_csv(self, source: str):
        """Import trades from a broker's CSV (the Import button on the Journal tab, or File > Import). The preview
        window shows what would be created; nothing is saved unless "Import" is pressed there."""
        if self._fill_dialog is not None:  # a trade review is open: finish that first
            bring_to_front(self._fill_dialog)
            return
        if self._importing:  # one import window at a time
            return
        self._importing = True
        editor = self.journal.editor
        try:
            if not self._new_trade_settled("Import", "the import"):
                return
            busy = editor.trade.id if editor.dirty else None
            saved = run_import(self, self.db, source, busy_id=busy)
        except Exception as e:  # a strange file must never take the journal down
            log_error("importing a CSV")
            QMessageBox.warning(self, "Import", as_written(f"Couldn’t import that file:\n{e}"))
            return
        finally:
            self._importing = False
        if saved is None or not (saved.trade_ids or saved.updated_ids):
            return
        wanted = set(saved.trade_ids)
        if wanted:
            editor.rebuild_tags()  # the "Imported" tag may be new: its button appears without a restart
        self.journal.fills_applied(wanted | set(saved.updated_ids))
        if wanted:
            newest = max((t for t in self.db.trades() if t.id in wanted), key=lambda t: (t.trade_date, t.trade_time))
            self.journal.show_month(newest.year, newest.month)  # the list only: the open trade is left alone
        self._on_tab(self.tabs.currentIndex())
        closed = len(saved.closed_ids)
        (does, n), *rest = [x for x in (("Imported", len(saved.trade_ids)), ("Closed", closed),
                                        ("Filled in", len(saved.updated_ids) - closed)) if x[1]]
        self.statusBar().showMessage(f"{does} {n} trade{'s' * (n != 1)}"
                                     + "".join(f" · {does.lower()} {k}" for does, k in rest), 8000)

    def export_csv(self):
        path, _ = QFileDialog.getSaveFileName(self, "Export trades", "afterbell-journal.csv", "CSV files (*.csv)")
        if path:
            try:
                self.db.export_csv(path)
            except OSError as e:   # the file open in another program, or a folder Windows guards (Documents)
                QMessageBox.warning(self, "Export trades", not_saved(
                    e, path, "The file", "export the trades",
                    "If the file is open in another program (a spreadsheet, say), close it there first. "))
                return
            self.statusBar().showMessage(f"Exported to {path}", 5000)

    def save_backup(self):
        save_backup(self, unsaved=self.journal.editor.dirty or self.review.missed.editor.dirty)

    def restore_backup(self) -> bool:
        """The whole journal is replaced by the one in a backup, while the app restarts. False when it isn't after all."""
        if not (self.journal.confirm_leave() and self.review.missed.confirm_leave()):
            return False
        self._restoring = True
        ready = False
        try:
            ready = restore_backup(self)
        finally:
            self._restoring = ready
        if ready:
            self._restart = True
            self.close()
        return ready

    def open_data_folder(self):
        os.startfile(DATA_DIR)

    def set_look(self, key: str):
        """Save the chosen look; it shows after a restart (offered here; unsaved edits are asked about first)."""
        try:
            style.save_look(key)
        except OSError as e:
            QMessageBox.warning(self, "Look", f"Couldn't save the choice:\n{e}")
            return
        if key == style.LOOK:
            return
        answer = QMessageBox.question(self, "Look", f"{style.ALL_LOOKS[key]} shows after the journal restarts.\n\n"
                                                    "Restart now?")
        if answer == QMessageBox.Yes:
            self._restart = True
            self.close()  # closeEvent asks about unsaved edits; if you cancel, nothing restarts

    def closeEvent(self, event):
        # Saved trades are already on disk; this only asks about edits not yet saved.
        # (The database is closed in main() once the event loop has fully stopped.)
        # Nothing can be added to a journal that is being replaced.
        if self._restoring or self.journal.confirm_leave() and self.review.missed.confirm_leave():
            self.journal.editor.close_checklist()  # an independent window: close it too, or the app would stay running
            event.accept()
        else:
            self._restart = False
            event.ignore()


_report_after = 0.0


def report_error(kind, error, trace):
    """An error nothing else dealt with (the disk is full, say). The app has no console, so it is said here. One that comes
    with another, or right after it, is only logged: an error in something drawn again and again can't fill the screen."""
    global _report_after
    app_log.record(error)
    if threading.current_thread() is threading.main_thread() and time.monotonic() >= _report_after:
        _report_after = float("inf")
        QMessageBox.warning(None, APP_NAME, "Something went wrong, so what you just did may not have been saved.\n\n"
                                            f"{error or kind.__name__}\n\nDetails are in {LOG_PATH}")
        _report_after = time.monotonic() + 2


def why_not(error: Exception) -> str:
    """Why the journal can't be opened."""
    if isinstance(error, PermissionError) or getattr(error, "sqlite_errorname", "").startswith(
            ("SQLITE_READONLY", "SQLITE_CANTOPEN")):
        return (f"Windows doesn't let {APP_NAME} change the files in this folder:\n{DATA_DIR}\n\nYour journal is as it was. "
                "Restart your PC and try again. If that doesn't help, check that the folder and the files in it aren't "
                "read-only.")
    return str(error)


def start_again():
    import subprocess
    one_window.let_go()
    subprocess.Popen(restart_command(), cwd=os.path.dirname(os.path.abspath(__file__)))


def _png_url(img: QImage) -> str:
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.WriteOnly)
    img.save(buffer, "PNG")
    return "data:image/png;base64," + base64.b64encode(bytes(data)).decode()


def main(crashed: bool = False, restored: str = ""):
    """`crashed`: the app didn't close as it should the last time. `restored`: what to tell about a backup."""
    if sys.platform == "win32":
        try:  # own taskbar icon/group instead of python.exe's
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("AfterbellJournal.App")
        except Exception:
            pass
    QLocale.setDefault(QLocale.c())   # the app is in English, whatever Windows' region: so are the dates in it
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setFont(QFont("Segoe UI", 10))
    apply_theme(app)
    app.setWindowIcon(make_icon())
    sys.excepthook = report_error
    app.aboutToQuit.connect(app_log.stop)   # (also when Windows shuts down)
    try:
        window = MainWindow()
    except Exception as e:  # e.g. data folder not writable
        log_error("opening the journal")
        app_log.stop()
        box = QMessageBox(QMessageBox.Critical, APP_NAME, f"Couldn't open the journal.\n\n{why_not(e)}", QMessageBox.Close)
        restore = box.addButton("Restore a backup…", QMessageBox.ActionRole)
        box.exec()
        if box.clickedButton() is restore and restore_backup(None):
            start_again()
        return 1
    window.show()
    QTimer.singleShot(0, window.updates.start)
    if restored:
        QTimer.singleShot(0, lambda: QMessageBox.information(window, "Restore a backup", restored))
    if crashed:
        bar = window.statusBar()
        bar.showMessage("  ".join(filter(None, (
            bar.currentMessage(), f"{APP_NAME} didn't close properly last time. If that keeps happening, use Help > Save a "
                                  "report for the developer."))), 30000)
    QTimer.singleShot(0, window.welcome)
    # A moment after the window is up: shrink the screenshots for the Review tab's gallery in the background and
    # build its cards, so the first click on Review doesn't have to.
    QTimer.singleShot(1000, window.gallery.preload)
    code = app.exec()
    window.db.close()  # every save was already committed; this just releases the file
    if getattr(window, "_restart", False):  # View > Look, "Restart to update", or a backup to put back
        start_again()
    return code


if __name__ == "__main__":
    sys.exit(main(CRASHED, RESTORED))
