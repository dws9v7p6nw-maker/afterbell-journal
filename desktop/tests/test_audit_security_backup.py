"""Security audit fixes S3a and F7e (backup.py, backup_view.py):

  S3a  a backup whose journal names a screenshot that isn't a plain file name in the screenshots folder (a full path,
       a \\\\server\\share path, ..\\) is refused before anything is changed: the app puts the folder in front of
       the name, and a full path would replace the folder, so pictures would load from anywhere.
  F7e  when Windows doesn't let the backup be written (Controlled folder access guards Documents), the message names
       the folder and says to choose another one.

The data folder is a fresh temp folder that is emptied for every test (test_backup.py's own helpers).

Run:  python -I -B -X utf8 -m unittest discover -s tests -p "test_audit_security_backup.py" -v
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
import zipfile
from contextlib import closing
from pathlib import Path
from unittest import mock

CODE = Path(__file__).resolve().parents[1]
for _p in (str(CODE / "tests"), str(CODE)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import test_backup as tb  # noqa: E402  (sets up the temp data folder, the QApplication and the helpers)

backup, backup_view, journal = tb.backup, tb.backup_view, tb.journal
QFileDialog, QMessageBox = tb.QFileDialog, tb.QMessageBox

OUTSIDE = getattr(backup, "OUTSIDE", "refused for its screenshot names")

UNC = "\\\\localhost\\C$\\audit-poc.png"
BAD_NAMES = (UNC, "//localhost/C$/audit-poc.png", "C:\\Windows\\audit-poc.png", "C:audit-poc.png", "/audit-poc.png",
             "..\\..\\audit-poc.png", "../audit-poc.png", "sub/audit-poc.png", "..", ".", "audit-poc.png:stream",
             "nul.png", "audit-poc.png.")


class ScreenshotNames(tb.Case):
    def setUp(self):
        super().setUp()
        self.before = self.fill()
        self.path = self.saved()
        with zipfile.ZipFile(self.path) as file:
            self.files = {n: file.read(n) for n in file.namelist() if n != "manifest.json"}

    def made(self, sql: str) -> Path:
        """The backup, with this done to its journal first, packed again exactly as the app packs one."""
        db = self.out / "changed.db"
        db.write_bytes(self.files["journal.db"])
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.executescript(sql)
        files = {**self.files, "journal.db": db.read_bytes()}
        path = self.out / "made.afterbellbackup"
        manifest = {"format": 1, "app": "1.0.0", "made": "2026-12-05 10:00", "files": {
            n: {"size": len(b), "sha256": hashlib.sha256(b).hexdigest()} for n, b in files.items()}}
        with zipfile.ZipFile(path, "w") as file:
            for name, data in files.items():
                file.writestr(zipfile.ZipInfo(name), data)
            file.writestr(zipfile.ZipInfo("manifest.json"), json.dumps(manifest))
        return path

    def refused(self, path: Path):
        with backup.restoring(), self.assertRaises(backup.Problem) as e:
            backup.check(path)
        self.assertEqual(str(e.exception), OUTSIDE)
        self.assertIn("Nothing was changed", str(e.exception))
        self.assertEqual(journal(), self.before)
        self.assertTidy()

    def test_plain_names_are_fine(self):
        with backup.restoring():
            found = backup.check(self.made("UPDATE trade_readings SET pictures = ''"))
        self.assertEqual((found.trades, found.missed_reads), (5, 1))

    def test_a_trade_picture(self):
        for name in BAD_NAMES:
            with self.subTest(name=name):
                self.refused(self.made(f"UPDATE trade_images SET filename = '{name}' WHERE id = 1"))

    def test_the_first_picture_of_a_trade(self):
        self.refused(self.made(f"UPDATE trades SET screenshot = '{UNC}' WHERE id = 1"))

    def test_a_missed_read_picture(self):
        self.refused(self.made(f"UPDATE missed_read_images SET filename = '{UNC}'"))

    def test_pictures_whose_prices_were_read(self):
        self.refused(self.made(f"INSERT INTO picture_readings (filename, method) VALUES ('{UNC}', 'screenshot')"))
        ok = self.made("INSERT INTO picture_readings (filename, method) VALUES ('a.png', 'screenshot')")
        with backup.restoring():
            backup.check(ok)

    def test_pictures_of_a_reading(self):
        trade = "INSERT INTO trade_readings (trade_id, field, price, method, pictures) VALUES (1, 'stop_price', 1, 'x', "
        self.refused(self.made(trade + f"'a.png/{UNC}')"))
        self.refused(self.made(trade + "'a.png/../evil.png')"))
        with backup.restoring():
            backup.check(self.made(trade + "'a.png/b.png')"))

    def test_not_text_at_all(self):
        self.refused(self.made("UPDATE trade_images SET filename = X'2E2E' WHERE id = 1"))

    def test_restore_says_so_and_changes_nothing(self):
        bad = self.made(f"UPDATE trade_images SET filename = '{UNC}' WHERE id = 1")
        with mock.patch.object(QFileDialog, "getOpenFileName", return_value=(str(bad), "")), \
                mock.patch.object(QMessageBox, "warning") as warned, \
                mock.patch.object(QMessageBox, "exec", return_value=0):   # (a question would wait for an answer)
            self.assertFalse(backup_view.restore_backup(None))
        self.assertIn(OUTSIDE, warned.call_args.args[2])
        self.assertEqual(journal(), self.before)
        self.assertTidy()


class SaveWhereWindowsSaysNo(tb.Case):
    def setUp(self):
        super().setUp()
        self.fill()
        self.path = self.out / "Documents" / "mine.afterbellbackup"
        self.patch(QFileDialog, "getSaveFileName", return_value=(str(self.path), ""))
        self.said = self.patch(QMessageBox, "information")
        self.warned = self.patch(QMessageBox, "warning")

    def test_the_folder_is_named_and_another_one_suggested(self):
        self.patch(backup, "save", side_effect=PermissionError(13, "Access is denied", str(self.path) + ".part"))
        backup_view.save_backup(None, False)
        text = self.warned.call_args.args[2]
        self.assertIn(str(self.path.parent), text)
        self.assertIn("another folder", text)
        self.assertIn("Controlled folder access", text)
        self.said.assert_not_called()

    def test_for_any_other_trouble_writing_too(self):
        self.patch(backup, "save", side_effect=OSError(28, "No space left on device"))
        backup_view.save_backup(None, False)
        text = self.warned.call_args.args[2]
        self.assertIn("No space left", text)
        self.assertIn(str(self.path.parent), text)
        self.assertIn("another folder", text)

    def test_with_controlled_folder_access_for_real(self):
        """The real save, into a folder Windows won't let it write in (Defender's block arrives as this error)."""
        self.path.parent.mkdir()
        with mock.patch.object(backup.zipfile, "ZipFile", side_effect=PermissionError(13, "Access is denied")):
            backup_view.save_backup(None, False)
        text = self.warned.call_args.args[2]
        self.assertIn(str(self.path.parent), text)
        self.assertIn("outside Documents", text)
        self.assertFalse(self.path.exists())


class DeletingNeverReachesOutside(tb.Case):
    """S3, the journal's side (db.Database.remove_screenshot): a trade or missed read whose stored picture name isn't a
    plain file name (one that got in some other way than a backup) is deleted, and the file that name points at, outside
    the screenshots folder, stays exactly where it is."""

    def setUp(self):
        super().setUp()
        self.db = tb.Database()
        self.addCleanup(self.db.conn.close)
        tb.config.SHOTS_DIR.mkdir(parents=True, exist_ok=True)
        self.outside = tb.DATA / "outside.png"          # next to the screenshots folder, not in it
        self.elsewhere = self.out / "elsewhere.png"     # somewhere else altogether, named by its full path
        for f in (self.outside, self.elsewhere):
            f.write_bytes(b"not the journal's")
        self.mine = self.db.new_screenshot_name()
        (tb.config.SHOTS_DIR / self.mine).write_bytes(b"the journal's own")
        self.names = ("..\\outside.png", "../outside.png", str(self.elsewhere), "C:" + str(self.elsewhere)[2:])

    def assertUntouched(self):
        import db
        for f in (self.outside, self.elsewhere):
            self.assertEqual(f.read_bytes(), b"not the journal's", f)
        set_aside = sorted(p.name for p in db.SHOT_BACKUP_DIR.iterdir()) if db.SHOT_BACKUP_DIR.exists() else []
        self.assertNotIn("outside.png", set_aside)
        self.assertNotIn("elsewhere.png", set_aside)

    def test_the_names_are_refused(self):
        import db
        for name in (*BAD_NAMES, *self.names):
            self.assertFalse(db.plain_file_name(name), name)
        self.assertTrue(db.plain_file_name(self.mine))

    def test_deleting_a_trade(self):
        for name in self.names:
            with self.subTest(name):
                trade_id = self.db.save_trade(tb.Trade(trade_date="2026-12-01", symbol="MNQ", amount=1.0, screenshot=name,
                                                       images=[tb.TradeImage(name, "15m")]))
                self.db.conn.execute("UPDATE trades SET screenshot = ? WHERE id = ?", (name, trade_id))
                self.db.conn.execute("UPDATE trade_images SET filename = ? WHERE trade_id = ?", (name, trade_id))
                self.db.conn.commit()
                self.assertEqual(self.db.trade(trade_id).screenshot, name)
                self.db.delete_trade(trade_id)
                self.assertIsNone(self.db.trade(trade_id))
                self.assertUntouched()
        # the journal's own pictures are still set aside as before
        trade_id = self.db.save_trade(tb.Trade(trade_date="2026-12-01", symbol="MNQ", amount=1.0,
                                               images=[tb.TradeImage(self.mine, "15m")]))
        self.db.delete_trade(trade_id)
        self.assertFalse((tb.config.SHOTS_DIR / self.mine).exists())
        self.assertUntouched()

    def test_deleting_a_missed_read(self):
        read_id = self.db.save_missed_read(tb.MissedRead(read_date="2026-12-01", images=[self.names[0], self.names[2]]))
        self.db.conn.execute("UPDATE missed_read_images SET filename = ? WHERE sort_order = 0", (self.names[0],))
        self.db.conn.execute("UPDATE missed_read_images SET filename = ? WHERE sort_order = 1", (self.names[2],))
        self.db.conn.commit()
        self.db.delete_missed_read(read_id)
        self.assertUntouched()


class OtherFilesWhereWindowsSaysNo(tb.Case):
    """F7e for the other files the app writes: Help > Report for the developer, and File > Export trades to CSV."""

    def setUp(self):
        super().setUp()
        self.db = tb.Database()
        self.addCleanup(self.db.conn.close)
        self.folder = self.out / "Documents"
        self.warned = self.patch(QMessageBox, "warning")

    def assertNamesTheFolder(self, title: str, what: str, controlled: bool):
        (_parent, shown_title, text), _ = self.warned.call_args
        self.assertEqual(shown_title, title)
        self.assertIn(f"{what} wasn’t saved", text)
        self.assertIn(str(self.folder), text)
        self.assertIn("another folder", text)
        self.assertEqual("Controlled folder access" in text and "outside Documents" in text, controlled, text)

    def test_the_report(self):
        import help_view
        dialog = help_view.ReportDialog(self.db)
        self.addCleanup(dialog.deleteLater)
        path = self.folder / "afterbell-journal-report.txt"
        self.patch(QFileDialog, "getSaveFileName", return_value=(str(path), ""))
        with mock.patch.object(help_view.Path, "write_text", side_effect=PermissionError(13, "Access is denied")):
            dialog._save()
        self.assertNamesTheFolder("Save the report", "The report", controlled=True)
        dialog._save()   # the folder isn't there: any other trouble names it too
        self.assertNamesTheFolder("Save the report", "The report", controlled=False)
        self.assertFalse(path.exists())

    def test_the_export(self):
        path = self.folder / "afterbell-journal.csv"
        self.patch(QFileDialog, "getSaveFileName", return_value=(str(path), ""))
        window = mock.Mock(db=self.db)
        with mock.patch.object(self.db, "export_csv", side_effect=PermissionError(13, "Access is denied")):
            tb.main.MainWindow.export_csv(window)
        self.assertNamesTheFolder("Export trades", "The file", controlled=True)
        self.assertIn("open in another program", self.warned.call_args.args[2])
        tb.main.MainWindow.export_csv(window)   # the folder isn't there
        self.assertNamesTheFolder("Export trades", "The file", controlled=False)
        window.statusBar.assert_not_called()
        self.folder.mkdir()
        tb.main.MainWindow.export_csv(window)   # and where it can be written, it is
        self.assertTrue(path.exists())
        window.statusBar().showMessage.assert_called_once()
