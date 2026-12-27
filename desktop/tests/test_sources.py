"""Source tags (sources.py): "Screenshot" for trades whose fills came from the screenshot import, "Imported" for trades from a CSV
file, set by the journal itself and shown locked in the trade editor (a click never switches them off).

Nothing here touches the live journal: the data folder is a fresh temp folder (set before any app module is
imported) and every database is a new file inside it. Message boxes are stubs that record what they were asked.

Run:  python -I -B -X utf8 -m unittest discover -s tests -p "test_sources.py" -v
"""
from __future__ import annotations

import atexit
import itertools
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

CODE = Path(__file__).resolve().parents[1]
TESTS = CODE / "tests"

# ---- the environment, BEFORE any app module is imported -----------------------------------------------------
_TEMP_ROOT = Path(tempfile.gettempdir()).resolve()
WORK = Path(tempfile.mkdtemp(prefix="tj-sources-")).resolve()
if "config" in sys.modules:
    _DATA = Path(sys.modules["config"].DATA_DIR).resolve()
    if _TEMP_ROOT not in _DATA.parents:
        raise RuntimeError(f"refusing to run: the journal's data folder is {_DATA}, not a temp folder")
    _OWN_DATA_DIR = False
else:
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
_DATA.mkdir(parents=True, exist_ok=True)

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtGui import QFont  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox  # noqa: E402

APP = QApplication.instance() or QApplication(["test_sources"])
APP.setFont(QFont("Segoe UI", 10))

import chart_link  # noqa: E402
import style  # noqa: E402

style.apply_theme(APP)

import journal_view  # noqa: E402
import main as tj_main  # noqa: E402
import sources  # noqa: E402
from db import Database, Trade  # noqa: E402
from widgets import LockedTagButton, TagButton  # noqa: E402



# ---- stubs --------------------------------------------------------------------------------------------------

CALLS: list[tuple[str, tuple]] = []
_originals: list[tuple[object, str, object]] = []


def _patch(owner, name: str, value):
    _originals.append((owner, name, owner.__dict__[name] if isinstance(owner, type) else getattr(owner, name)))
    setattr(owner, name, value)


def setUpModule():
    def box(kind, result):
        def call(*args, **_kwargs):
            CALLS.append((kind, args))
            return result
        return staticmethod(call)

    _patch(QMessageBox, "information", box("information", QMessageBox.Ok))
    _patch(QMessageBox, "warning", box("warning", QMessageBox.Ok))
    _patch(QMessageBox, "critical", box("critical", QMessageBox.Ok))
    _patch(QMessageBox, "question", box("question", QMessageBox.No))
    _patch(QFileDialog, "getOpenFileName", box("file", ("", "")))
    _patch(QFileDialog, "getOpenFileNames", box("file", ([], "")))

    _patch(chart_link, "open_chart", lambda url, parent=None: None)


def tearDownModule():
    pump()
    while _originals:
        owner, name, value = _originals.pop()
        setattr(owner, name, value)


# ---- helpers ------------------------------------------------------------------------------------------------

def pump(times: int = 4):
    for _ in range(times):
        APP.processEvents()


_numbers = itertools.count(1)


def new_db() -> Database:
    return Database(WORK / f"sources-{next(_numbers)}.db")


def add_trade(db: Database, tag_ids=(), notes: str = "") -> int:
    """A complete, saveable trade typed by hand."""
    t = Trade(trade_date="2026-11-10", trade_time="10:00", symbol="MNQ", strategy="Pullback", outcome="win",
              amount=100.0, rules_followed=True, notes=notes, tag_ids=set(tag_ids))
    return db.save_trade(t)


def add_fill(db: Database, trade_id: int, key: str):
    n = next(_numbers)
    with db.conn:
        db.conn.execute(
            "INSERT INTO trade_fills (trade_id, fill_key, symbol, side, qty, price, filled_at, order_id) "
            "VALUES (?, ?, 'MNQZ2026', 'buy', 1, 25000, ?, ?)",
            (trade_id, key, f"2026-11-10 10:00:{n % 60:02d}", f"o{n}"))


def read_trade(db: Database, **kw) -> int:
    tid = add_trade(db, **kw)
    add_fill(db, tid, f"tv:{next(_numbers)}")
    return tid


def csv_trade(db: Database, **kw) -> int:
    tid = add_trade(db, **kw)
    add_fill(db, tid, f"csv:{next(_numbers)}")
    return tid


def tags_of(db: Database, trade_id: int) -> set[int]:
    return {r[0] for r in db.conn.execute("SELECT tag_id FROM trade_tags WHERE trade_id = ?", (trade_id,))}


def tag_named(db: Database, category: str, name: str):
    return [t for t in db.tags() if t.category == category and t.name == name]


# ==== sources.apply ==========================================================================================

class Apply(unittest.TestCase):
    def setUp(self):
        self.db = new_db()

    def tearDown(self):
        self.db.close()

    def test_read_and_imported(self):
        s, c, h = read_trade(self.db), csv_trade(self.db), add_trade(self.db)
        changed = sources.apply(self.db)
        self.assertEqual(changed, {s, c})
        sid, iid = sources.shot_tag_id(self.db), sources.import_tag_id(self.db)
        self.assertIsNotNone(sid)
        self.assertIsNotNone(iid)
        self.assertNotEqual(sid, iid)
        tag = self.db.tags_by_id()[sid]
        self.assertEqual((tag.category, tag.name, tag.active), ("Source", "Screenshot", True))
        self.assertEqual(self.db.tags_by_id()[iid].category, "Source")
        self.assertEqual(tags_of(self.db, s), {sid})
        self.assertEqual(tags_of(self.db, c), {iid})
        self.assertEqual(tags_of(self.db, h), set(), "a hand-typed trade gets nothing")

    def test_both_kinds_of_fills_get_both(self):
        tid = add_trade(self.db)
        add_fill(self.db, tid, "tv:a")
        add_fill(self.db, tid, "csv:b")
        self.assertEqual(sources.apply(self.db), {tid})
        self.assertEqual(tags_of(self.db, tid), {sources.shot_tag_id(self.db), sources.import_tag_id(self.db)})

    def test_nothing_to_tag_creates_no_tag(self):
        add_trade(self.db)
        self.assertEqual(sources.apply(self.db), set())
        self.assertIsNone(sources.shot_tag_id(self.db))
        self.assertEqual(tag_named(self.db, "Source", "Screenshot"), [])
        self.assertEqual(sources.source_tips(self.db), {})

    def test_idempotent(self):
        read_trade(self.db)
        csv_trade(self.db)
        sources.apply(self.db)
        before = sorted(tuple(r) for r in self.db.conn.execute("SELECT * FROM trade_tags"))
        tags_before = len(self.db.tags())
        self.assertEqual(sources.apply(self.db), set())
        self.assertEqual(sorted(tuple(r) for r in self.db.conn.execute("SELECT * FROM trade_tags")), before)
        self.assertEqual(len(self.db.tags()), tags_before)
        self.assertEqual(len(tag_named(self.db, "Source", "Screenshot")), 1)

    def test_never_removes_a_tag(self):
        other = next(t.id for t in self.db.tags() if t.category != "Source")
        s = read_trade(self.db, tag_ids={other})
        sources.apply(self.db)
        sid = sources.shot_tag_id(self.db)
        self.assertEqual(tags_of(self.db, s), {other, sid}, "the trade's own tags stay")
        # a trade tagged Screenshot by hand (no fills) keeps it; a read trade whose fills went keeps it too
        hand = add_trade(self.db, tag_ids={sid})
        with self.db.conn:
            self.db.conn.execute("DELETE FROM trade_fills WHERE trade_id = ?", (s,))
        self.assertEqual(sources.apply(self.db), set())
        self.assertEqual(tags_of(self.db, hand), {sid})
        self.assertEqual(tags_of(self.db, s), {other, sid})

    def test_archived_read_tag_is_used_and_stays_archived(self):
        first = read_trade(self.db)
        sources.apply(self.db)
        sid = sources.shot_tag_id(self.db)
        self.db.set_tag_active(sid, False)
        second = read_trade(self.db)
        self.assertEqual(sources.apply(self.db), {second})
        self.assertEqual(tags_of(self.db, second), {sid})
        self.assertEqual(tags_of(self.db, first), {sid})
        self.assertFalse(self.db.tags_by_id()[sid].active, "an archived Screenshot tag is not brought back")
        self.assertEqual(len(tag_named(self.db, "Source", "Screenshot")), 1, "no second Screenshot tag")

    def test_archived_imported_tag_stays_archived(self):
        csv_trade(self.db)
        sources.apply(self.db)
        iid = sources.import_tag_id(self.db)
        self.db.set_tag_active(iid, False)
        c = csv_trade(self.db)
        self.assertEqual(sources.apply(self.db), {c})
        self.assertFalse(self.db.tags_by_id()[iid].active)

    def test_fills_of_a_deleted_trade_are_ignored(self):
        gone = read_trade(self.db)
        self.db.conn.execute("PRAGMA foreign_keys = OFF")
        try:
            with self.db.conn:
                self.db.conn.execute("DELETE FROM trades WHERE id = ?", (gone,))
                self.db.conn.execute(
                    "INSERT INTO trade_fills (trade_id, fill_key, symbol, side, qty, price, filled_at) "
                    "VALUES (99999, 'csv:orphan', 'MNQZ2026', 'buy', 1, 1, '2026-11-10 10:00:00')")
        finally:
            self.db.conn.execute("PRAGMA foreign_keys = ON")
        self.assertEqual(self.db.conn.execute("SELECT COUNT(*) FROM trade_fills").fetchone()[0], 2)
        self.assertEqual(sources.apply(self.db), set())
        self.assertEqual(self.db.conn.execute("SELECT COUNT(*) FROM trade_tags").fetchone()[0], 0)
        self.assertIsNone(sources.shot_tag_id(self.db), "no tag made for fills with no trade")

    def test_renamed_read_tag_is_found_by_id(self):
        read_trade(self.db)
        sources.apply(self.db)
        sid = sources.shot_tag_id(self.db)
        self.db.rename_tag(sid, "From TradingView")
        self.assertEqual(sources.shot_tag_id(self.db), sid)
        new = read_trade(self.db)
        self.assertEqual(sources.apply(self.db), {new})
        self.assertEqual(tags_of(self.db, new), {sid})
        self.assertEqual(tag_named(self.db, "Source", "Screenshot"), [], "no new Screenshot tag made beside the renamed one")
        self.assertIn(sid, sources.source_tips(self.db))

    def test_source_tips(self):
        read_trade(self.db)
        csv_trade(self.db)
        sources.apply(self.db)
        tips = sources.source_tips(self.db)
        self.assertEqual(set(tips), {sources.shot_tag_id(self.db), sources.import_tag_id(self.db)})
        self.assertTrue(all(tips.values()))


# ==== the trade editor =======================================================================================

class Editor(unittest.TestCase):
    def setUp(self):
        CALLS.clear()
        self.db = new_db()
        self.other_tag = next(t for t in self.db.tags(active_only=True) if t.category != "Source")
        self.from_shot = read_trade(self.db, tag_ids={self.other_tag.id})
        self.csv = csv_trade(self.db)
        self.both = add_trade(self.db)
        add_fill(self.db, self.both, "tv:both")
        add_fill(self.db, self.both, "csv:both")
        self.hand = add_trade(self.db)
        sources.apply(self.db)
        self.sid, self.iid = sources.shot_tag_id(self.db), sources.import_tag_id(self.db)
        self.ed = journal_view.TradeEditor(self.db)
        self.ed.setAttribute(Qt.WA_DontShowOnScreen)
        self.ed.resize(900, 2400)
        self.ed.show()
        pump()

    def tearDown(self):
        self.ed.dirty = False
        self.ed.close()
        self.ed.deleteLater()
        pump()
        self.db.close()

    def open(self, trade_id: int):
        self.ed.load(self.db.trade(trade_id))
        pump()
        self.assertFalse(self.ed.dirty)

    def visible_sources(self) -> set[int]:
        return {tid for tid, b in self.ed._source_buttons.items() if b.isVisibleTo(self.ed)}

    def test_source_tags_are_locked_buttons_in_their_own_section(self):
        self.assertEqual(set(self.ed._source_buttons), {self.sid, self.iid})
        for tid in (self.sid, self.iid):
            b = self.ed._tag_buttons[tid]
            self.assertIsInstance(b, LockedTagButton)
            self.assertIs(b, self.ed._source_buttons[tid])
            self.assertEqual(b.focusPolicy(), Qt.NoFocus)
            self.assertTrue(b.toolTip())
        normal = self.ed._tag_buttons[self.other_tag.id]
        self.assertNotIsInstance(normal, LockedTagButton)
        # exactly one button per tag (the Source tags are not also in the ordinary tag groups)
        buttons = self.ed.findChildren(TagButton)
        tags = [b.tag.id for b in buttons if b.tag.id in (self.sid, self.iid)]
        self.assertEqual(sorted(tags), sorted([self.sid, self.iid]))

    def test_read_trade_shows_only_the_read_chip(self):
        self.open(self.from_shot)
        self.assertTrue(self.ed._source_box.isVisibleTo(self.ed))
        self.assertEqual(self.visible_sources(), {self.sid})
        self.assertTrue(self.ed._source_buttons[self.sid].isChecked())
        self.assertFalse(self.ed._source_buttons[self.iid].isChecked())

    def test_both_shows_both_chips(self):
        self.open(self.both)
        self.assertEqual(self.visible_sources(), {self.sid, self.iid})

    def test_clicking_the_chip_does_not_switch_it_off(self):
        self.open(self.from_shot)
        b = self.ed._source_buttons[self.sid]
        self.assertTrue(b.isVisible())
        QTest.mouseClick(b, Qt.LeftButton)
        pump()
        self.assertTrue(b.isChecked(), "a click must not unhighlight a Source tag")
        self.assertFalse(self.ed.dirty, "a click on a Source tag changes nothing")
        b.click()
        QTest.mouseClick(b, Qt.LeftButton)
        QTest.keyClick(b, Qt.Key_Space)
        pump()
        self.assertTrue(b.isChecked())
        self.assertFalse(self.ed.dirty)
        self.assertIn(self.sid, self.ed.collect().tag_ids)

    def test_hand_typed_trade_hides_the_source_section(self):
        self.open(self.from_shot)
        self.open(self.hand)
        self.assertFalse(self.ed._source_box.isVisibleTo(self.ed))
        self.assertEqual(self.visible_sources(), set())

    def test_new_trade_hides_the_source_section(self):
        self.open(self.from_shot)
        self.ed.load(Trade())
        pump()
        self.assertFalse(self.ed._source_box.isVisibleTo(self.ed))
        self.assertEqual(self.visible_sources(), set())
        self.assertNotIn(self.sid, self.ed.collect().tag_ids)

    def test_saving_a_read_trade_keeps_the_tag(self):
        self.open(self.from_shot)
        self.ed.notes.setPlainText("edited by hand")
        self.assertTrue(self.ed.dirty)
        self.assertTrue(self.ed.save(), f"save refused: {CALLS}")
        saved = self.db.trade(self.from_shot)
        self.assertEqual(saved.notes, "edited by hand")
        self.assertEqual(saved.tag_ids, {self.sid, self.other_tag.id})
        self.assertTrue(self.ed._source_buttons[self.sid].isChecked())
        self.assertEqual(self.visible_sources(), {self.sid})

    def test_saving_keeps_an_archived_read_tag(self):
        self.db.set_tag_active(self.sid, False)
        self.ed.rebuild_tags()
        self.open(self.from_shot)
        self.assertNotIn(self.sid, self.visible_sources())
        self.ed.notes.setPlainText("x")
        self.assertTrue(self.ed.save(), f"save refused: {CALLS}")
        self.assertIn(self.sid, self.db.trade(self.from_shot).tag_ids)

    def test_rebuild_keeps_the_section_right(self):
        self.open(self.from_shot)
        self.ed.rebuild_tags()
        pump()
        self.assertEqual(self.visible_sources(), {self.sid})
        self.assertTrue(self.ed._source_box.isVisibleTo(self.ed))
        self.open(self.hand)
        self.ed.rebuild_tags()
        pump()
        self.assertFalse(self.ed._source_box.isVisibleTo(self.ed))

    def test_stale_editor_cannot_drop_the_read_tag(self):
        # the trade lost its Screenshot tag, and it is open in the editor without it
        with self.db.conn:
            self.db.conn.execute("DELETE FROM trade_tags WHERE trade_id = ? AND tag_id = ?", (self.from_shot, self.sid))
        self.assertNotIn(self.sid, tags_of(self.db, self.from_shot))
        self.open(self.from_shot)
        self.assertFalse(self.ed._source_buttons[self.sid].isChecked(), "the editor was loaded without the tag")
        self.ed.notes.setPlainText("edited while stale")
        self.assertTrue(self.ed.dirty)
        # the journal puts the tag back in the database while the editor is mid-edit (it does not reload a dirty one)
        self.assertEqual(sources.apply(self.db), {self.from_shot})
        self.assertIn(self.sid, tags_of(self.db, self.from_shot))
        self.assertFalse(self.ed._source_buttons[self.sid].isChecked(), "the editor is still stale")
        self.assertTrue(self.ed.save(), f"save refused: {CALLS}")
        saved = self.db.trade(self.from_shot)
        self.assertEqual(saved.notes, "edited while stale")
        self.assertIn(self.sid, saved.tag_ids, "saving a stale editor must not drop the Screenshot tag")
        self.assertIn(self.other_tag.id, saved.tag_ids)
        self.assertEqual(sources.required(self.db, self.from_shot), {self.sid})

    def test_stale_editor_keeps_read_even_before_apply(self):
        # the tag is missing in the database and nothing has put it back yet: saving still gives it back
        with self.db.conn:
            self.db.conn.execute("DELETE FROM trade_tags WHERE trade_id = ? AND tag_id = ?", (self.from_shot, self.sid))
        self.open(self.from_shot)
        self.ed.notes.setPlainText("x")
        self.assertTrue(self.ed.save(), f"save refused: {CALLS}")
        self.assertIn(self.sid, self.db.trade(self.from_shot).tag_ids)

    def test_hand_typed_trade_never_gets_a_source_tag(self):
        self.open(self.hand)
        self.assertEqual(sources.required(self.db, self.hand), set())
        self.ed.notes.setPlainText("typed by hand")
        self.assertTrue(self.ed.dirty)
        self.assertTrue(self.ed.save(), f"save refused: {CALLS}")
        saved = self.db.trade(self.hand)
        self.assertEqual(saved.notes, "typed by hand")
        self.assertFalse(saved.tag_ids & {self.sid, self.iid}, "a hand-typed trade gets no Source tag")
        self.assertEqual(self.visible_sources(), set())
        self.assertEqual(sources.apply(self.db), set())
        self.assertFalse(self.db.trade(self.hand).tag_ids & {self.sid, self.iid})

    def test_new_trade_saved_gets_no_source_tag(self):
        # a brand-new trade (no id yet) calls for no Source tag; once saved it is hand-typed like any other
        self.ed.load(Trade())
        pump()
        self.assertEqual(sources.required(self.db, None), set())
        self.assertFalse(self.ed.collect().tag_ids & {self.sid, self.iid})
        tid = add_trade(self.db, notes="new")
        self.open(tid)
        self.ed.notes.setPlainText("new, edited")
        self.assertTrue(self.ed.save(), f"save refused: {CALLS}")
        self.assertFalse(self.db.trade(tid).tag_ids & {self.sid, self.iid})

    def test_ordinary_tags_still_toggle(self):
        self.open(self.from_shot)
        b = self.ed._tag_buttons[self.other_tag.id]
        self.assertTrue(b.isChecked())
        QTest.mouseClick(b, Qt.LeftButton)
        pump()
        self.assertFalse(b.isChecked())
        self.assertTrue(self.ed.dirty)
        QTest.mouseClick(b, Qt.LeftButton)
        pump()
        self.assertTrue(b.isChecked())


# ==== the main window ========================================================================================

class MainWindowStartup(unittest.TestCase):
    def test_startup_tags_existing_read_trades(self):
        path = WORK / "main-window-sources.db"
        db = Database(path)
        s, c, h = read_trade(db), csv_trade(db), add_trade(db)
        db.close()
        real = tj_main.Database
        tj_main.Database = lambda *a, **k: real(path)
        try:
            win = tj_main.MainWindow()
        finally:
            tj_main.Database = real
        try:
            self.assertEqual(Path(win.db.path).resolve(), path.resolve())
            win.setAttribute(Qt.WA_DontShowOnScreen)
            win.show()
            pump(6)
            sid, iid = sources.shot_tag_id(win.db), sources.import_tag_id(win.db)
            self.assertIsNotNone(sid)
            self.assertIn(sid, win.db.trade(s).tag_ids)
            self.assertIn(iid, win.db.trade(c).tag_ids)
            self.assertEqual(win.db.trade(h).tag_ids, set())
            self.assertIn(sid, win.journal.editor._source_buttons, "the editor knows the new tag")
            self.assertEqual(win._tag_sources(), set(), "a second run changes nothing")
        finally:
            win.journal.editor.dirty = False
            win.close()
            pump()
            win.db.close()
            win.deleteLater()
            pump()


if __name__ == "__main__":
    unittest.main()
