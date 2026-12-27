"""The Journal's trade form as it is built (journal_view.TradeEditor._build): the order Tab goes through its named
inputs (the ones the editor keeps as attributes: not the choice rows' buttons, tags or partials).
The data folder is a fresh temp folder.
Run:  python -I -B -X utf8 -m unittest discover -s tests -p "test_journal_form.py" -v
"""
from __future__ import annotations

import atexit
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

CODE = Path(__file__).resolve().parents[1]
_TEMP_ROOT = Path(tempfile.gettempdir()).resolve()
if "config" not in sys.modules:
    WORK = Path(tempfile.mkdtemp(prefix="tj-form-")).resolve()
    os.environ["TRADING_JOURNAL_DIR"] = str(WORK)
    os.environ["AFTERBELL_JOURNAL_DIR"] = str(WORK)
    atexit.register(shutil.rmtree, str(WORK), True)
for folder in (CODE, CODE / "tests"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import config  # noqa: E402

assert _TEMP_ROOT in Path(config.DATA_DIR).resolve().parents, "refusing to run: the data folder isn't a temp folder"

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

APP = QApplication.instance() or QApplication(["test_journal_form"])


from db import Database  # noqa: E402
from journal_view import TradeEditor  # noqa: E402


class TabOrder(unittest.TestCase):
    def test_tab_goes_through_the_form_in_this_order(self):
        db = Database(Path(tempfile.mkdtemp(dir=config.DATA_DIR)) / "form.db")
        self.addCleanup(db.conn.close)
        ed = TradeEditor(db)
        self.addCleanup(ed.deleteLater)
        named = {id(w): name for name, w in vars(ed).items() if hasattr(w, "focusPolicy")}
        order, w = [], ed.nextInFocusChain()
        while w is not ed:
            if id(w) in named and ed.isAncestorOf(w) and (w.focusPolicy() & Qt.TabFocus) == Qt.TabFocus:
                order.append(named[id(w)])
            w = w.nextInFocusChain()
        self.assertEqual(order, [
            "chart_btn", "flag_btn", "delete_btn", "save_btn", "checklist_btn", "add_question_btn", "checklist_edit",
            "contract", "date", "time", "exit_time", "win_btn", "loss_btn", "be_btn", "pnl_override", "amount",
            "entry", "stop", "target", "rr_manual", "rr", "risk", "contracts", "exit_price",
            "upload_btn", "paste_btn", "view_btn", "read_btn", "remove_btn", "other", "notes"])


if __name__ == "__main__":
    unittest.main()
