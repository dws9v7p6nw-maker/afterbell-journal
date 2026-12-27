"""Send feedback (feedback.py): the email it opens, and what happens when no mail app opens it.

Run:  python -I -B -X utf8 -m unittest discover -s tests -p "test_feedback.py" -v
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

CODE = Path(__file__).resolve().parents[1]
if "config" not in sys.modules:
    WORK = tempfile.mkdtemp(prefix="tj-feedback-")
    os.environ["AFTERBELL_JOURNAL_DIR"] = WORK
if str(CODE) not in sys.path:
    sys.path.insert(0, str(CODE))

from PySide6.QtCore import QUrl  # noqa: E402
from PySide6.QtGui import QDesktopServices, QGuiApplication  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

APP = QApplication.instance() or QApplication(["test_feedback"])

import config  # noqa: E402
import feedback  # noqa: E402


class Feedback(unittest.TestCase):
    def setUp(self):   # the shipped app has no address (FEEDBACK_EMAIL = ""): these tests give it a made-up one
        patcher = mock.patch.object(feedback, "FEEDBACK_EMAIL", "feedback@example.com")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_email(self):
        link = urlsplit(feedback.mail_link())
        self.assertEqual((link.scheme, link.path), ("mailto", "feedback@example.com"))
        asked = parse_qs(link.query)
        self.assertEqual(asked["subject"], ["Afterbell Journal feedback"])
        self.assertIn(f"(Afterbell Journal {config.APP_VERSION})", asked["body"][0])

    def test_it_opens_the_mail_app(self):
        with mock.patch.object(QDesktopServices, "openUrl", return_value=True) as opened, \
                mock.patch.object(QMessageBox, "information") as told:
            self.assertTrue(feedback.open_feedback())
        self.assertEqual(opened.call_args.args[0], QUrl(feedback.mail_link()))
        told.assert_not_called()

    def test_without_a_mail_app_the_address_is_copied_and_shown(self):
        with mock.patch.object(QDesktopServices, "openUrl", return_value=False), \
                mock.patch.object(QMessageBox, "information") as told:
            self.assertFalse(feedback.open_feedback())
        self.assertEqual(QGuiApplication.clipboard().text(), "feedback@example.com")
        self.assertIn("feedback@example.com", told.call_args.args[2])

    def test_the_window_has_it_bottom_right_and_in_help(self):
        source = (CODE / "main.py").read_text(encoding="utf-8")
        self.assertIn('QPushButton("Send feedback", objectName="link")', source)
        self.assertIn("statusBar().addPermanentWidget(self.feedback_btn)", source)
        self.assertIn('"Send feedback…", lambda: open_feedback(self)', source)


if __name__ == "__main__":
    unittest.main()
