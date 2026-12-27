"""The "+" buttons: a tag of your own (a mistake...) from the end of its row, and a question of your own for the chosen
strategy's checklist, from beside Open checklist or from the checklist window. The data folder is a fresh temp folder.
Run:  python -I -B -X utf8 -m unittest discover -s tests -p "test_plus_buttons.py" -v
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
_TEMP_ROOT = Path(tempfile.gettempdir()).resolve()
if "config" not in sys.modules:
    WORK = Path(tempfile.mkdtemp(prefix="tj-plus-")).resolve()
    os.environ["TRADING_JOURNAL_DIR"] = str(WORK)
    os.environ["AFTERBELL_JOURNAL_DIR"] = str(WORK)
    atexit.register(shutil.rmtree, str(WORK), True)
for folder in (CODE, CODE / "tests"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import config  # noqa: E402

assert _TEMP_ROOT in Path(config.DATA_DIR).resolve().parents, "refusing to run: the data folder isn't a temp folder"

from PySide6.QtCore import QEvent  # noqa: E402
from PySide6.QtWidgets import QApplication, QInputDialog, QPushButton  # noqa: E402

APP = QApplication.instance() or QApplication(["test_plus_buttons"])


from db import Database  # noqa: E402
from journal_view import TradeEditor  # noqa: E402
from questions import Question  # noqa: E402


class Plus(unittest.TestCase):
    def setUp(self):
        self.db = Database(Path(tempfile.mkdtemp(dir=config.DATA_DIR)) / "plus.db")
        self.addCleanup(self.db.conn.close)
        self.ed = TradeEditor(self.db)
        self.addCleanup(self.ed.deleteLater)

    def plus_of(self, category):
        QApplication.sendPostedEvents(None, QEvent.DeferredDelete)   # rows rebuilt: the old buttons are gone
        return [b for b in self.ed.findChildren(QPushButton) if b.text() == "+" and b.toolTip() == f"Add your own to {category}"]

    def test_every_tag_row_ends_with_a_plus(self):
        categories = list(self.db.categories(active_only=True))
        self.assertIn("Mistakes", categories)
        for c in categories:
            self.assertEqual(len(self.plus_of(c)), 1, c)

    def test_plus_adds_your_own_mistake_ticked_on_this_trade(self):
        with mock.patch.object(QInputDialog, "getText", return_value=("  Didn't wait for the close ", True)):
            self.plus_of("Mistakes")[0].click()
        tag = next(t for t in self.db.tags() if t.name == "Didn't wait for the close")
        self.assertEqual((tag.category, tag.active), ("Mistakes", True))
        self.assertTrue(self.ed._tag_buttons[tag.id].isChecked())
        self.assertEqual(len(self.plus_of("Mistakes")), 1)   # still one "+", at the end

    def test_an_archived_mistake_of_the_same_name_comes_back(self):
        tag_id = self.db.add_tag("Mistakes", "Late entry")
        self.db.set_tag_active(tag_id, False)
        with mock.patch.object(QInputDialog, "getText", return_value=("late entry", True)):
            self.ed.add_tag("Mistakes")
        self.assertEqual([t.id for t in self.db.tags() if t.name.lower() == "late entry"], [tag_id])
        self.assertTrue(next(t for t in self.db.tags() if t.id == tag_id).active)

    def test_cancel_or_empty_adds_nothing(self):
        before = len(self.db.tags())
        for answer in (("x", False), ("   ", True)):
            with mock.patch.object(QInputDialog, "getText", return_value=answer):
                self.ed.add_tag("Mistakes")
        self.assertEqual(len(self.db.tags()), before)

    def pick_strategy(self, name="Breakout"):
        self.db.add_strategy(name)
        self.ed.reload_strategies()
        self.ed.strategy.set_value(name)
        self.ed._refresh_checklist_button()
        return self.ed.strategy.strategy_id()

    def test_question_plus_needs_a_strategy(self):
        self.ed._refresh_checklist_button()
        self.assertFalse(self.ed.add_question_btn.isEnabled())
        self.pick_strategy()
        self.assertTrue(self.ed.add_question_btn.isEnabled())

    def test_question_plus_adds_to_the_chosen_strategys_checklist(self):
        sid = self.pick_strategy()
        self.assertFalse(self.ed.checklist_btn.isEnabled())   # no checklist yet

        class Dialog:
            def __init__(self, question, answered, parent):
                self.question = Question("Was price at a key level?", "yesno", [], question.strategy_id)

            def exec(self):
                return True
        with mock.patch("strategies_view.QuestionDialog", Dialog):
            self.ed.add_question()
        self.assertEqual([(q.text, q.strategy_id) for q in self.db.questions()], [("Was price at a key level?", sid)])
        self.assertTrue(self.ed.checklist_btn.isEnabled())   # now it has one

    def test_the_checklist_window_has_add_question(self):
        self.pick_strategy()
        self.db.save_question(Question("First?", "yesno", [], self.ed.strategy.strategy_id()))
        self.ed._refresh_checklist_button()
        self.ed.open_checklist()
        self.addCleanup(self.ed.close_checklist)
        win = self.ed._checklist_win
        [add] = [b for b in win.findChildren(QPushButton) if "Add question" in b.text()]
        with mock.patch.object(self.ed, "add_question") as asked:
            win.add_question = self.ed.add_question
            add.click()
        asked.assert_called_once()


if __name__ == "__main__":
    unittest.main()
