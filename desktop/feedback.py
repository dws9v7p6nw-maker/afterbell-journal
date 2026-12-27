"""Send feedback: opens an email to the developer in the person's own mail app, with the app's version in it. Nothing is
sent by the app itself, and nothing about the person's trades is put in the email."""
from __future__ import annotations

from urllib.parse import quote

from config import APP_NAME, APP_VERSION, FEEDBACK_EMAIL

SUBJECT = f"{APP_NAME} feedback"


def mail_link() -> str:
    """The mailto: address the button opens."""
    body = f"\n\n\n({APP_NAME} {APP_VERSION})"
    return f"mailto:{FEEDBACK_EMAIL}?subject={quote(SUBJECT)}&body={quote(body)}"


def open_feedback(parent=None) -> bool:
    """Opens a new email. When no mail app opens it, the address is put on the clipboard and shown instead."""
    from PySide6.QtCore import QUrl
    from PySide6.QtGui import QDesktopServices, QGuiApplication
    from PySide6.QtWidgets import QMessageBox
    if QDesktopServices.openUrl(QUrl(mail_link())):
        return True
    QGuiApplication.clipboard().setText(FEEDBACK_EMAIL)
    QMessageBox.information(parent, "Send feedback",
                            f"No email app opened, so the address is copied for you:\n\n{FEEDBACK_EMAIL}\n\n"
                            f"Paste it into any email. Saying which version you have ({APP_VERSION}) helps.")
    return False
