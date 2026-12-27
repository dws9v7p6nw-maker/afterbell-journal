"""Security audit fixes (S2, S3b and the archived-account fallback): text that comes from outside the app (an
imported CSV, a restored backup) is always shown as written, never read as HTML, and "Open in default
viewer" only ever opens the journal's own pictures.

A label or tooltip that Qt takes for HTML loads <img src=...> straight away: a \\\\server\\share path makes Windows
connect to that server (and hand over a password hash). Every test here uses such a picture, pointed at this PC.

The data folder is a fresh temp folder. Nothing is downloaded, nothing is opened, no message box is shown.

Run:  python -I -B -X utf8 -m unittest discover -s tests -p "test_audit_security_display.py" -v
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
    WORK = tempfile.mkdtemp(prefix="tj-audit-display-")
    os.environ["AFTERBELL_JOURNAL_DIR"] = WORK
    atexit.register(shutil.rmtree, WORK, True)
if str(CODE) not in sys.path:
    sys.path.insert(0, str(CODE))

import config  # noqa: E402
import trader  # noqa: E402, F401

DATA = Path(config.DATA_DIR).resolve()
assert Path(tempfile.gettempdir()).resolve() in DATA.parents, f"{DATA} is not a temp folder, refusing to run"
DATA.mkdir(parents=True, exist_ok=True)
config.SHOTS_DIR.mkdir(parents=True, exist_ok=True)

from PySide6.QtCore import QSize, Qt  # noqa: E402
from PySide6.QtGui import QPixmap, QResizeEvent, QTextDocument  # noqa: E402
from PySide6.QtGui import Qt as GuiQt  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel, QMessageBox, QWidget  # noqa: E402

APP = QApplication.instance() or QApplication(["test_audit_security_display"])

import import_view  # noqa: E402
import trade_import as ti  # noqa: E402
import widgets  # noqa: E402
from db import Database  # noqa: E402
from import_view import C_SYMBOL, ImportDialog  # noqa: E402
from widgets import ElidedLabel, ImageViewer, TitleAndCaption  # noqa: E402

PICTURE = "<img src='\\\\localhost\\C$\\audit-poc.png'>"   # what the audit used: a picture on a share of this PC


def loads_a_picture(text: str, text_format=Qt.AutoText) -> bool:
    """Whether Qt would show `text` (in a label of this text format, or a tooltip: AutoText) with a picture in it."""
    rich = text_format == Qt.RichText or (text_format == Qt.AutoText and GuiQt.mightBeRichText(text))
    if not rich:
        return False
    doc = QTextDocument()
    doc.setHtml(text)
    return "<img" in doc.toHtml()


def pictures_shown(root: QWidget) -> list[str]:
    """Every label text and tooltip under `root` (itself included) that would load a picture."""
    found = []
    for w in [root, *root.findChildren(QWidget)]:
        if isinstance(w, QLabel) and loads_a_picture(w.text(), w.textFormat()):
            found.append(f"{type(w).__name__} {w.objectName()!r} text: {w.text()}")
        if loads_a_picture(w.toolTip()):
            found.append(f"{type(w).__name__} {w.objectName()!r} tooltip: {w.toolTip()}")
    return found


def pump(n: int = 3):
    for _ in range(n):
        APP.processEvents()


class TheCheckItself(unittest.TestCase):
    """The helper above sees the attack, so a pass below means something."""

    def test_it_sees_the_picture(self):
        self.assertTrue(loads_a_picture(PICTURE))
        self.assertTrue(loads_a_picture(f"USD {PICTURE}  ·  8:30 am"))
        self.assertFalse(loads_a_picture(PICTURE, Qt.PlainText))
        self.assertFalse(loads_a_picture(widgets.plain(PICTURE)))

    def test_as_written_leaves_ordinary_text_alone(self):
        for text in ("", "MNQZ6", "Bank Holiday & more", "a < b > c", "line one\nline two"):
            self.assertEqual(widgets.as_written(text), text)
        self.assertIn("&lt;img", widgets.as_written(PICTURE))


# ---- S2: an imported CSV ---------------------------------------------------------------------------------------

class CsvText(unittest.TestCase):
    def setUp(self):
        self.work = Path(tempfile.mkdtemp(prefix="tj-audit-csv-", dir=DATA))
        self.db = Database(self.work / "journal.db")
        self.addCleanup(self.db.close)
        self.boxes = []
        for kind in ("warning", "information"):
            patcher = mock.patch.object(QMessageBox, kind, lambda *a, **_k: self.boxes.append(a))
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.object(QMessageBox, "question", return_value=QMessageBox.No)
        patcher.start()
        self.addCleanup(patcher.stop)

    def open(self, text: str) -> ImportDialog:
        dlg = ImportDialog(self.db, ti.read_table(text, "audit.csv"), "generic")
        dlg.setAttribute(Qt.WA_DontShowOnScreen)
        dlg.show()
        pump()
        self.addCleanup(lambda: (dlg.hide(), dlg.deleteLater()))
        return dlg

    def test_the_example_beside_each_column(self):
        dlg = self.open(f"Symbol,Side,Qty,Date,Entry Price,Exit Price\n\"{PICTURE}\",Long,1,2026-11-10,25000,25010\n")
        self.assertIs(dlg.stack.currentWidget(), dlg.map_page)
        sample = dlg._samples["symbol"]
        self.assertIn("audit-poc.png", sample.text())
        self.assertEqual(sample.textFormat(), Qt.PlainText)
        sample.resize(20, sample.height())   # too narrow: the whole text becomes the tooltip
        sample._fit()
        self.assertTrue(sample.toolTip())
        self.assertEqual(pictures_shown(dlg), [])

    def test_the_preview_its_account_and_its_rows(self):
        dlg = self.open(f"Account,Symbol,Side,Qty,Date,Time,Entry Price,Exit Price\n"
                        f"\"{PICTURE}\",\"{PICTURE}\",Long,1,2026-11-10,10:00,25000,25010\n"
                        f"\"{PICTURE}\",MNQZ6,Long,one,2026-11-10,11:00,25000,25010\n")
        dlg._mapping_done()
        pump()
        self.assertIs(dlg.stack.currentWidget(), dlg.preview_page)
        label = dlg._account_widgets[0]
        self.assertIn("audit-poc.png", label.full_text())
        self.assertEqual(label.textFormat(), Qt.PlainText)
        label.setMaximumWidth(20)
        label.resize(20, label.height())
        label._fit()
        found = pictures_shown(dlg)
        for r in range(dlg.rows.rowCount()):
            for c in range(dlg.rows.columnCount()):
                item = dlg.rows.item(r, c)
                if item is not None and loads_a_picture(item.toolTip()):
                    found.append(f"row {r} column {c} tooltip: {item.toolTip()}")
        self.assertEqual(found, [])
        symbol = dlg.rows.item(0, C_SYMBOL)
        self.assertIn("audit-poc.png", symbol.toolTip().lower(), "the symbol's tooltip is still there")

    def test_a_message_about_the_file(self):
        with mock.patch.object(import_view.ti, "read_table", side_effect=ti.CsvError(f"Can't read {PICTURE}")):
            import_view.run_import(None, self.db, "generic", str(self.work / "audit.csv"))
        (_parent, _title, text), = self.boxes
        self.assertIn("audit-poc.png", text)
        self.assertFalse(loads_a_picture(text), text)

    def test_an_archived_account_falls_back_to_the_one_in_use(self):
        first = self.db.accounts()[0].id
        archived = self.db.add_account("Was used for this file", 50_000)
        in_use = self.db.add_account("In use now", 25_000)
        self.db.set_sticky_account(in_use)
        ti.remember_accounts(self.db, {"ACC-1": archived})
        self.db.set_account_active(archived, False)
        self.assertNotEqual(first, in_use)
        dlg = self.open("Account,Symbol,Side,Qty,Date,Time,Entry Price,Exit Price\n"
                        "ACC-1,MNQZ6,Long,1,2026-11-10,10:00,25000,25010\n")
        dlg._mapping_done()
        pump()
        self.assertEqual(dlg._chosen_accounts(), {"ACC-1": in_use}, "not the first account in the list")

    def test_a_remembered_account_still_wins(self):
        other = self.db.add_account("Other", 25_000)
        kept = self.db.add_account("Kept", 50_000)
        self.db.set_sticky_account(other)
        ti.remember_accounts(self.db, {"ACC-1": kept})
        dlg = self.open("Account,Symbol,Side,Qty,Date,Time,Entry Price,Exit Price\n"
                        "ACC-1,MNQZ6,Long,1,2026-11-10,10:00,25000,25010\n")
        dlg._mapping_done()
        pump()
        self.assertEqual(dlg._chosen_accounts(), {"ACC-1": kept})


class SharedLabels(unittest.TestCase):
    """widgets.py's own labels, used all over the app for names that may come from a file or a restored backup."""

    def test_elided_label(self):
        label = ElidedLabel(PICTURE)
        self.addCleanup(label.deleteLater)
        label.resize(20, 20)
        label._fit()
        self.assertEqual(label.textFormat(), Qt.PlainText)
        self.assertTrue(label.toolTip())
        self.assertEqual(pictures_shown(label), [])

    def test_title_and_caption(self):
        both = TitleAndCaption(PICTURE * 5, PICTURE)
        self.addCleanup(both.deleteLater)
        both.resize(200, 20)   # too narrow: the heading is shortened and the whole of it is the tooltip
        both.resizeEvent(QResizeEvent(QSize(200, 20), QSize()))
        self.assertTrue(both.title.toolTip())
        self.assertEqual(both.title.textFormat(), Qt.PlainText)
        self.assertEqual(pictures_shown(both), [])

    def test_chip_and_image_tabs(self):
        self.assertEqual(pictures_shown(widgets.chip(PICTURE)), [])
        tabs = widgets.ImageTabs(thumbnails=False)
        self.addCleanup(tabs.deleteLater)
        tabs.set_items([(PICTURE, None)])
        self.assertEqual(pictures_shown(tabs), [])


# ---- a restored backup: names typed on another PC, or written into the journal by hand ----------------------------

NAME = "<img src='\\\\localhost\\x\\y.png'>"   # a strategy, account, tag, symbol, note... named like this


class RestoredBackupNames(unittest.TestCase):
    """Every name in the journal (account, strategy, tag, symbol, notes, timeframe, question) is shown as written on
    every view of the app: the journal, Review (gallery, calendar, missed reads), Stats and its review report, the
    floating checklist and what shows while the app is switched off. A backup holds them all, and restoring one brings
    them in from wherever it was made."""

    @classmethod
    def setUpClass(cls):
        from datetime import date
        from db import MissedRead, Trade, TradeImage
        from questions import Question
        cls.db = db = Database()   # the app's own journal: a fresh one in the temp data folder
        cls.addClassCleanup(db.close)
        cls.account = db.add_account(f"{NAME} account", 50_000)
        db.set_sticky_account(cls.account)
        db.add_strategy(f"{NAME} strategy")
        mistake = db.add_tag("mistakes", f"{NAME} tag")
        grouped = db.add_tag("reasons", f"{NAME} reason", f"{NAME} group")
        db.add_symbol(f"{NAME}MNQ")
        db.set_timeframes([f"{NAME} 15m"])
        cls.question = db.save_question(Question(f"{NAME} patient?", "yesno"))
        picture = db.new_screenshot_name()
        QPixmap(40, 30).save(str(config.SHOTS_DIR / picture), "PNG")
        today = date.today().isoformat()
        cls.trades = [db.save_trade(Trade(
            account_id=cls.account, trade_date=today, trade_time="10:00", exit_time="11:00", symbol=f"{NAME}MNQ",
            strategy=f"{NAME} strategy", outcome=outcome, amount=100.0, entry_price=100.0, stop_price=99.0,
            target_price=102.0, contracts=1, risk_amount=50.0, notes=f"{NAME} note", other_reason=f"{NAME} other",
            tag_ids={mistake, grouped}, images=[TradeImage(picture, f"{NAME} 15m")], needs_review=True,
            contract=f"{NAME}C", checklist={})) for outcome in ("win", "loss", "win")]
        cls.missed = db.save_missed_read(MissedRead(read_date=today, symbol=f"{NAME}MNQ", setup=f"{NAME} strategy",
                                                    notes=f"{NAME} missed", images=[picture]))

    def assertShownAsWritten(self, root: QWidget, *more: QWidget):
        """Nothing under `root` would load the picture, and the names are there, as words."""
        pump()
        found = [f for w in (root, *more) for f in pictures_shown(w)]
        self.assertEqual(found, [])
        written = [w.text() for w in (root, *more) for w in [w, *w.findChildren(QLabel)]
                   if isinstance(w, QLabel) and "<img" in w.text()]
        self.assertTrue(written, "the names show somewhere on it")

    def test_the_whole_window(self):
        import main
        win = main.MainWindow()
        self.addCleanup(win.deleteLater)
        win.setAttribute(Qt.WA_DontShowOnScreen)
        win.resize(1600, 1000)
        win.show()
        self.addCleanup(win.hide)
        win.journal.open_trade(self.trades[0])
        for i in range(win.tabs.count()):
            with self.subTest(tab=win.tabs.tabText(i)):
                win.tabs.setCurrentIndex(i)
                pump()
                self.assertEqual(pictures_shown(win), [])
        self.assertIn("<img", win.journal.editor.title.text())
        self.assertEqual(win.journal.editor.title.textFormat(), Qt.PlainText)

    def test_the_journal(self):
        import journal_view
        view = journal_view.JournalView(self.db)
        self.addCleanup(view.deleteLater)
        view.open_trade(self.trades[0])
        self.assertShownAsWritten(view)
        self.assertIn(f"{NAME}MNQ", view.editor.title.text())
        self.assertIn(f"{NAME} strategy", view.editor.add_question_btn.toolTip().replace("&lt;", "<")
                      .replace("&gt;", ">").replace("&#x27;", "'"))

    def test_the_gallery(self):
        import gallery_view
        view = gallery_view.GalleryView(self.db)
        self.addCleanup(view.deleteLater)
        view.refresh()
        self.assertShownAsWritten(view)

    def test_a_days_trades_on_the_calendar(self):
        import calendar_view
        row = calendar_view.TradeRow(self.db.trade(self.trades[0]))
        self.addCleanup(row.deleteLater)
        self.assertShownAsWritten(row)
        self.assertTrue(all(lbl.textFormat() == Qt.PlainText for lbl in row.findChildren(QLabel) if "<img" in lbl.text()))

    def test_stats_and_the_review_report(self):
        import stats_view
        view = stats_view.StatsView(self.db)
        self.addCleanup(view.deleteLater)
        view.refresh()
        reports = view.findChildren(stats_view.ReviewReport)
        for report in reports:
            for kind in ("week", "month", "all"):
                report._kind = kind
                report._render()
        self.assertShownAsWritten(view)

    def test_a_missed_read(self):
        import missed_view
        view = missed_view.MissedView(self.db)
        self.addCleanup(view.deleteLater)
        view.refresh(self.missed)
        view.editor.load(self.db.missed_read(self.missed))
        self.assertShownAsWritten(view)
        self.assertEqual(view.editor.title.textFormat(), Qt.PlainText)

    def test_the_checklist_window(self):
        import checklist_window
        from questions import Question
        win = checklist_window.ChecklistWindow()
        self.addCleanup(win.deleteLater)
        win.set_state(f"{NAME} strategy", [Question(f"{NAME} patient?", "yesno", id=1)], {}, f"{NAME}MNQ · today")
        self.assertShownAsWritten(win)

    def test_the_list_of_strategies(self):
        import strategies_view
        from PySide6.QtWidgets import QTreeWidget
        tree = QTreeWidget()
        tree.setColumnCount(2)
        self.addCleanup(tree.deleteLater)
        strategies_view._row(tree, [f"{NAME} strategy"], 1, True, False)
        tip = tree.topLevelItem(0).toolTip(0)
        self.assertIn("y.png", tip)
        self.assertFalse(loads_a_picture(tip), tip)


# ---- S3b: "Open in default viewer" -----------------------------------------------------------------------------

class OpenInDefaultViewer(unittest.TestCase):
    def setUp(self):
        self.outside = Path(tempfile.mkdtemp(prefix="tj-audit-outside-"))
        self.addCleanup(shutil.rmtree, self.outside, True)
        self.pix = QPixmap(4, 4)
        patcher = mock.patch.object(os, "startfile", create=True)
        self.started = patcher.start()
        self.addCleanup(patcher.stop)

    def viewer(self, path: str) -> ImageViewer:
        v = ImageViewer(self.pix, "Picture", path)
        self.addCleanup(v.deleteLater)
        return v

    def button(self, v: ImageViewer):
        return next((b for b in v.findChildren(widgets.QPushButton) if b.text() == "Open in default viewer"), None)

    def test_a_picture_of_the_journal_opens(self):
        shot = config.SHOTS_DIR / "audit-mine.png"
        shot.write_bytes(b"\x89PNG")
        self.addCleanup(shot.unlink, True)
        v = self.viewer(str(shot))
        self.button(v).click()
        self.started.assert_called_once()
        self.assertEqual(os.path.normcase(self.started.call_args.args[0]), os.path.normcase(str(shot)))

    def test_anything_else_has_no_button(self):
        hta = config.SHOTS_DIR / "audit-program.hta"
        hta.write_bytes(b"<script>")
        self.addCleanup(hta.unlink, True)
        elsewhere = self.outside / "elsewhere.png"
        elsewhere.write_bytes(b"\x89PNG")
        sub = config.SHOTS_DIR / "sub"
        sub.mkdir(exist_ok=True)
        self.addCleanup(shutil.rmtree, sub, True)
        (sub / "deeper.png").write_bytes(b"\x89PNG")
        for path in (str(hta), str(elsewhere), str(config.SHOTS_DIR / ".." / "screenshots" / ".." / "x.png"),
                     str(config.SHOTS_DIR / os.path.relpath(elsewhere, config.SHOTS_DIR)), str(sub / "deeper.png"),
                     str(config.SHOTS_DIR / "missing.png"), ""):
            with self.subTest(path=path):
                self.assertIsNone(self.button(self.viewer(path)))
        self.started.assert_not_called()

    def test_a_network_path_is_never_even_looked_at(self):
        """As if the share answered: the old viewer showed the button for it."""
        looked = []
        with mock.patch.object(os.path, "exists", lambda p: looked.append(p) or True), \
                mock.patch.object(os.path, "isfile", lambda p: looked.append(p) or True):
            for path in ("\\\\localhost\\C$\\audit-poc.png", "//localhost/C$/audit-poc.png",
                         "\\\\?\\UNC\\localhost\\C$\\audit-poc.png", "C:\\Windows\\audit-poc.png"):
                with self.subTest(path=path):
                    self.assertIsNone(self.button(self.viewer(path)))
                    self.assertEqual(widgets.openable_image(path), "")
        self.assertFalse([p for p in looked if "localhost" in str(p)], looked)
        self.started.assert_not_called()


if __name__ == "__main__":
    unittest.main()
