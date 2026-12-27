"""Dialogs for managing tags, quick-pick symbols and accounts."""
from __future__ import annotations

import sqlite3

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QComboBox, QDialog, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit, QMessageBox, QPushButton,
    QTreeWidget, QTreeWidgetItem, QVBoxLayout,
)

from config import CURRENCY, money, parse_size, short_money
from db import Account, Database
from style import FAINT, XL, XS, M, S, caps
from widgets import as_written

SIZE_PRESETS = [25_000, 50_000, 100_000, 150_000]


class TimeframeManager(QDialog):
    """Edit the timeframe labels offered for screenshots (add, rename, reorder, remove).
    Removing a label never changes screenshots that already use it."""

    def __init__(self, db: Database, parent=None):
        super().__init__(parent)
        self.db = db
        self.setWindowTitle("Timeframe labels")
        self.resize(460, 520)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(XL, XL - 4, XL, XL)
        lay.setSpacing(M)
        lay.addWidget(QLabel("Timeframe labels", objectName="h1"))
        info = QLabel("These are the quick-pick labels for each screenshot. “Other” is always there for anything "
                      "else. Double-click a label to rename it. Removing one doesn't change screenshots already "
                      "labelled with it.", objectName="muted")
        info.setWordWrap(True)
        lay.addWidget(info)
        add = QHBoxLayout()
        add.setSpacing(S)
        self.name = QLineEdit(placeholderText="New label, e.g. 30m")
        self.name.returnPressed.connect(self._add)
        add_btn = QPushButton("Add", objectName="primary")
        add_btn.clicked.connect(self._add)
        add.addWidget(self.name, 1)
        add.addWidget(add_btn)
        lay.addLayout(add)
        from PySide6.QtWidgets import QListWidget, QAbstractItemView
        self.list = QListWidget(objectName="plainList")  # plain text rows: given the same breathing room as tables
        self.list.setDragDropMode(QAbstractItemView.InternalMove)  # drag to reorder
        self.list.itemDoubleClicked.connect(lambda *_: self._rename())
        for label in db.timeframes():
            self.list.addItem(label)
        lay.addWidget(self.list, 1)
        btns = QHBoxLayout()
        btns.setSpacing(S)
        for text, fn in (("Rename…", self._rename), ("Move up", lambda: self._move(-1)),
                         ("Move down", lambda: self._move(1)), ("Remove", self._remove)):
            b = QPushButton(text, objectName="danger" if text == "Remove" else "")
            b.clicked.connect(fn)
            btns.addWidget(b)
        btns.addStretch()
        done = QPushButton("Done")
        done.clicked.connect(self.accept)
        btns.addWidget(done)
        lay.addLayout(btns)
        self.accepted.connect(self._save)

    def _labels(self) -> list[str]:
        return [self.list.item(i).text() for i in range(self.list.count())]

    def _add(self):
        label = self.name.text().strip()
        if label and label not in self._labels():
            self.list.addItem(label)
            self.list.setCurrentRow(self.list.count() - 1)
        self.name.clear()

    def _rename(self):
        item = self.list.currentItem()
        if item:
            text, ok = QInputDialog.getText(self, "Rename label", "Label:", text=item.text())
            if ok and text.strip() and text.strip() not in self._labels():
                item.setText(text.strip())

    def _move(self, step: int):
        row = self.list.currentRow()
        if row < 0 or not 0 <= row + step < self.list.count():
            return
        item = self.list.takeItem(row)
        self.list.insertItem(row + step, item)
        self.list.setCurrentRow(row + step)

    def _remove(self):
        row = self.list.currentRow()
        if row >= 0:
            self.list.takeItem(row)

    def _save(self):
        self.db.set_timeframes(self._labels())


class AccountDialog(QDialog):
    """Create an account, or edit one: a name and, if you like, a size (presets or any custom amount)."""

    def __init__(self, db: Database, account: Account | None = None, parent=None):
        super().__init__(parent)
        self.db, self.account, self.account_id = db, account, account.id if account else None
        self.setWindowTitle("Edit account" if account else "New account")
        self.setMinimumWidth(460)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(XL, XL - 4, XL, XL)
        lay.setSpacing(M)
        lay.addWidget(QLabel("Edit account" if account else "New account", objectName="h1"))

        lay.addWidget(QLabel(caps("Account size (optional)"), objectName="fieldLabel"))
        presets = QHBoxLayout()
        presets.setSpacing(S)
        for value in SIZE_PRESETS:
            b = QPushButton(short_money(value), objectName="choice")
            b.clicked.connect(lambda _=False, v=value: self.size.setText(f"{v:,.0f}"))
            presets.addWidget(b)
        presets.addStretch()
        lay.addLayout(presets)
        self.size = QLineEdit(placeholderText="Or type any amount, e.g. 75,000 or 75k")
        self.size.textChanged.connect(self._sync_name)
        lay.addWidget(self.size)

        lay.addSpacing(XS)
        lay.addWidget(QLabel("NAME", objectName="fieldLabel"))
        self.name = QLineEdit(placeholderText="Shown on the account buttons, e.g. 50K or Apex #2")
        self.name.textEdited.connect(lambda: setattr(self, "_name_touched", True))
        lay.addWidget(self.name)
        self._name_touched = bool(account)

        lay.addSpacing(S)
        btns = QHBoxLayout()
        btns.addStretch()
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        save = QPushButton("Save account" if account else "Create account", objectName="primary")
        save.setDefault(True)
        save.clicked.connect(self._save)
        btns.addWidget(cancel)
        btns.addWidget(save)
        lay.addLayout(btns)
        if account:
            self.name.setText(account.name)
            self.size.setText(f"{account.size:,.2f}".rstrip("0").rstrip(".") if account.size else "")

    def _sync_name(self, text: str):
        """Until you type a name yourself, it follows the size (25,000 -> '25K')."""
        size = parse_size(text)
        if not self._name_touched:
            label = short_money(size) if size else ""
            self.name.setText(label.removeprefix(CURRENCY))

    def _save(self):
        size, name = parse_size(self.size.text()), self.name.text().strip()
        if self.size.text().strip() and not size:
            QMessageBox.information(self, "Account", "Type the account size like 25,000 or 25k, or leave it empty.")
            return
        if not name:
            QMessageBox.information(self, "Account", "Give the account a name.")
            return
        try:
            if self.account:
                self.db.update_account(self.account.id, name, size or 0)
            else:
                self.account_id = self.db.add_account(name, size or 0)
        except sqlite3.IntegrityError:
            QMessageBox.information(self, "Account", as_written(f"There's already an account called “{name}”."))
            return
        self.accept()


class AccountManager(QDialog):
    """List, add, edit and archive accounts."""

    def __init__(self, db: Database, parent=None):
        super().__init__(parent)
        self.db = db
        self.setWindowTitle("Manage accounts")
        self.resize(600, 480)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(XL, XL - 4, XL, XL)
        lay.setSpacing(M)
        head = QHBoxLayout()
        head.addWidget(QLabel("Accounts", objectName="h1"))
        head.addStretch()
        add_btn = QPushButton("+  New account", objectName="primary")
        add_btn.clicked.connect(self._add)
        head.addWidget(add_btn)
        lay.addLayout(head)
        info = QLabel("Every trade belongs to one account; stats and risk % are worked out per account. "
                      "Archived accounts are hidden from new trades but keep their history. "
                      "Changing a size updates the risk % on that account's trades.", objectName="muted")
        info.setWordWrap(True)
        lay.addWidget(info)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Account", "Size", "Trades", "Status"])
        self.tree.header().setStretchLastSection(False)  # each column as wide as its text; the name takes the rest
        self.tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        for col in (1, 2, 3):
            self.tree.header().setSectionResizeMode(col, QHeaderView.ResizeToContents)
        self.tree.setRootIsDecorated(False)
        self.tree.currentItemChanged.connect(self._on_select)
        self.tree.itemDoubleClicked.connect(lambda *_: self._edit())
        lay.addWidget(self.tree, 1)

        btns = QHBoxLayout()
        btns.setSpacing(S)
        self.edit_btn = QPushButton("Edit…")
        self.edit_btn.clicked.connect(self._edit)
        self.archive_btn = QPushButton("Archive")
        self.archive_btn.clicked.connect(self._toggle_archive)
        close = QPushButton("Done")
        close.clicked.connect(self.accept)
        btns.addWidget(self.edit_btn)
        btns.addWidget(self.archive_btn)
        btns.addStretch()
        btns.addWidget(close)
        lay.addLayout(btns)
        self._reload()

    def _reload(self, select: int | None = None):
        usage = self.db.account_usage()
        sticky = self.db.sticky_account_id()
        self.tree.clear()
        for a in self.db.accounts(active_only=False):
            n = usage.get(a.id, 0)
            status = ("Active" + ("  ·  default for new trades" if a.id == sticky else "")) if a.active else "Archived"
            item = QTreeWidgetItem([a.name, money(a.size, signed=False) if a.size else "", str(n), status])
            item.setData(0, Qt.UserRole, a.id)
            if not a.active:
                for c in range(4):
                    item.setForeground(c, QColor(FAINT))
            self.tree.addTopLevelItem(item)
            if a.id == select:
                self.tree.setCurrentItem(item)
        self._on_select()

    def _current(self) -> Account | None:
        item = self.tree.currentItem()
        return self.db.accounts_by_id().get(item.data(0, Qt.UserRole)) if item else None

    def _on_select(self, *_):
        a = self._current()
        self.edit_btn.setEnabled(a is not None)
        self.archive_btn.setEnabled(a is not None)
        self.archive_btn.setText("Restore" if a and not a.active else "Archive")

    def _add(self):
        dlg = AccountDialog(self.db, parent=self)
        if dlg.exec():
            self._reload(dlg.account_id)

    def _edit(self):
        a = self._current()
        if a and AccountDialog(self.db, a, self).exec():
            self._reload(a.id)

    def _toggle_archive(self):
        a = self._current()
        if not a:
            return
        if a.active and len(self.db.accounts()) == 1:
            QMessageBox.information(self, "Accounts", "Keep at least one active account for new trades.")
            return
        self.db.set_account_active(a.id, not a.active)
        self._reload(a.id)


class TagManager(QDialog):
    def __init__(self, db: Database, parent=None):
        super().__init__(parent)
        self.db = db
        self.setWindowTitle("Manage tags")
        self.resize(720, 640)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(XL, XL - 4, XL, XL)
        lay.setSpacing(M)
        lay.addWidget(QLabel("Tags", objectName="h1"))
        info = QLabel("Archived tags disappear from the trade form but stay on past trades and in your stats. "
                      "Type a new category name to create a category.", objectName="muted")
        info.setWordWrap(True)
        lay.addWidget(info)

        lay.addSpacing(XS)
        add = QHBoxLayout()
        add.setSpacing(S)
        self.category = QComboBox(editable=True)
        self.category.setMinimumWidth(150)
        self.category.setToolTip("Category — type a new name to create one")
        self.category.currentTextChanged.connect(self._fill_groups)
        self.group = QComboBox(editable=True)
        self.group.setMinimumWidth(150)
        self.group.setToolTip("Group within the category (optional) — related tags sit together on one row")
        self.group.lineEdit().setPlaceholderText("Group (optional)")
        self.name = QLineEdit(placeholderText="New tag name")
        self.name.returnPressed.connect(self._add)
        add_btn = QPushButton("Add tag", objectName="primary")
        add_btn.clicked.connect(self._add)
        add.addWidget(self.category)
        add.addWidget(self.group)
        add.addWidget(self.name, 1)
        add.addWidget(add_btn)
        lay.addLayout(add)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Tag", "Group", "Used on", "Status"])
        self.tree.header().setStretchLastSection(False)  # tag names get the spare room, so they show in full
        self.tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        for col in (1, 2, 3):
            self.tree.header().setSectionResizeMode(col, QHeaderView.ResizeToContents)
        self.tree.setRootIsDecorated(True)
        self.tree.currentItemChanged.connect(self._on_select)
        self.tree.itemDoubleClicked.connect(lambda *_: self._rename())
        lay.addWidget(self.tree, 1)

        btns = QHBoxLayout()
        btns.setSpacing(S)
        self.rename_btn = QPushButton("Rename…")
        self.rename_btn.clicked.connect(self._rename)
        self.archive_btn = QPushButton("Archive")
        self.archive_btn.clicked.connect(self._toggle_archive)
        close = QPushButton("Done")
        close.clicked.connect(self.accept)
        btns.addWidget(self.rename_btn)
        btns.addWidget(self.archive_btn)
        btns.addStretch()
        btns.addWidget(close)
        lay.addLayout(btns)
        self._reload()

    def _reload(self, select_id: int | None = None):
        usage = self.db.tag_usage()
        cats = self.db.categories()
        typed = self.category.currentText()
        self.category.clear()
        self.category.addItems(list(cats))
        if typed:
            self.category.setCurrentText(typed)

        self.tree.clear()
        bold = QFont(self.tree.font())
        bold.setWeight(QFont.DemiBold)
        for category, tags in cats.items():
            parent = QTreeWidgetItem([category])
            parent.setFont(0, bold)
            parent.setFlags(parent.flags() & ~Qt.ItemIsSelectable)
            self.tree.addTopLevelItem(parent)
            for tag in tags:
                n = usage.get(tag.id, 0)
                item = QTreeWidgetItem([tag.name, tag.grp, f"{n} trade{'s' * (n != 1)}",
                                        "Active" if tag.active else "Archived"])
                item.setData(0, Qt.UserRole, tag.id)
                if not tag.active:
                    for c in range(4):
                        item.setForeground(c, QColor(FAINT))
                parent.addChild(item)
                if tag.id == select_id:
                    self.tree.setCurrentItem(item)
            parent.setExpanded(True)
        self._on_select(self.tree.currentItem())

    def _current_tag(self):
        item = self.tree.currentItem()
        tag_id = item.data(0, Qt.UserRole) if item else None
        return self.db.tags_by_id().get(tag_id) if tag_id else None

    def _on_select(self, *_):
        tag = self._current_tag()
        self.rename_btn.setEnabled(tag is not None)
        self.archive_btn.setEnabled(tag is not None)
        self.archive_btn.setText("Restore" if tag and not tag.active else "Archive")
        if tag:
            self.category.setCurrentText(tag.category)
            self.group.setCurrentText(tag.grp)

    def _fill_groups(self, category: str):
        typed = self.group.currentText()
        self.group.clear()
        groups = sorted({t.grp for t in self.db.categories().get(category, []) if t.grp})
        self.group.addItems(groups)
        self.group.setCurrentText(typed if typed in groups else "")

    def _add(self):
        category, name = self.category.currentText().strip(), self.name.text().strip()
        if not category or not name:
            QMessageBox.information(self, "Add tag", "Choose or type a category, and enter a tag name.")
            return
        try:
            tag_id = self.db.add_tag(category, name, self.group.currentText())
        except sqlite3.IntegrityError:
            QMessageBox.information(self, "Add tag", as_written(f"“{name}” already exists in {category}."))
            return
        self.name.clear()
        self._reload(tag_id)

    def _rename(self):
        tag = self._current_tag()
        if not tag:
            return
        name, ok = QInputDialog.getText(self, "Rename tag", "New name:", text=tag.name)
        if ok and name.strip() and name.strip() != tag.name:
            try:
                self.db.rename_tag(tag.id, name)
            except sqlite3.IntegrityError:
                QMessageBox.information(self, "Rename tag", "A tag with that name already exists here.")
                return
            self._reload(tag.id)

    def _toggle_archive(self):
        tag = self._current_tag()
        if tag:
            self.db.set_tag_active(tag.id, not tag.active)
            self._reload(tag.id)


class SymbolManager(QDialog):
    """Add, rename and archive the quick-pick symbols."""

    def __init__(self, db: Database, parent=None):
        super().__init__(parent)
        self.db = db
        self.setWindowTitle("Manage symbols")
        self.resize(560, 520)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(XL, XL - 4, XL, XL)
        lay.setSpacing(M)
        lay.addWidget(QLabel("Symbols", objectName="h1"))
        info = QLabel("These appear as quick-pick buttons on every trade. Archived symbols are hidden from the "
                      "buttons but kept on past trades. Renaming also renames past trades.", objectName="muted")
        info.setWordWrap(True)
        lay.addWidget(info)
        lay.addSpacing(XS)

        add = QHBoxLayout()
        add.setSpacing(S)
        self.name = QLineEdit(placeholderText="New symbol, e.g. Micro E-mini S&P (MES)")
        self.name.returnPressed.connect(self._add)
        add_btn = QPushButton("Add symbol", objectName="primary")
        add_btn.clicked.connect(self._add)
        add.addWidget(self.name, 1)
        add.addWidget(add_btn)
        lay.addLayout(add)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Symbol", "Used on", "Status"])
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        for col in (1, 2):
            self.tree.header().setSectionResizeMode(col, QHeaderView.ResizeToContents)
        self.tree.setRootIsDecorated(False)
        self.tree.currentItemChanged.connect(self._on_select)
        self.tree.itemDoubleClicked.connect(lambda *_: self._rename())
        lay.addWidget(self.tree, 1)

        btns = QHBoxLayout()
        btns.setSpacing(S)
        self.rename_btn = QPushButton("Rename…")
        self.rename_btn.clicked.connect(self._rename)
        self.archive_btn = QPushButton("Archive")
        self.archive_btn.clicked.connect(self._toggle_archive)
        close = QPushButton("Done")
        close.clicked.connect(self.accept)
        btns.addWidget(self.rename_btn)
        btns.addWidget(self.archive_btn)
        btns.addStretch()
        btns.addWidget(close)
        lay.addLayout(btns)
        self._reload()

    def _reload(self, select: str | None = None):
        usage = self.db.symbol_usage()
        self.tree.clear()
        for row in self.db.symbol_rows():
            n = usage.get(row["name"], 0)
            item = QTreeWidgetItem([row["name"], f"{n} trade{'s' * (n != 1)}",
                                    "Active" if row["active"] else "Archived"])
            item.setData(0, Qt.UserRole, (row["name"], bool(row["active"])))
            if not row["active"]:
                for c in range(3):
                    item.setForeground(c, QColor(FAINT))
            self.tree.addTopLevelItem(item)
            if row["name"] == select:
                self.tree.setCurrentItem(item)
        self._on_select()

    def _current(self):
        item = self.tree.currentItem()
        return item.data(0, Qt.UserRole) if item else None

    def _on_select(self, *_):
        cur = self._current()
        self.rename_btn.setEnabled(cur is not None)
        self.archive_btn.setEnabled(cur is not None)
        self.archive_btn.setText("Restore" if cur and not cur[1] else "Archive")

    def _add(self):
        name = self.name.text().strip()
        if not name:
            return
        try:
            self.db.add_symbol(name)
        except sqlite3.IntegrityError:
            QMessageBox.information(self, "Add symbol", as_written(f"“{name}” is already in the list."))
            return
        self.name.clear()
        self._reload(name)

    def _rename(self):
        cur = self._current()
        if not cur:
            return
        name, ok = QInputDialog.getText(self, "Rename symbol", "New name:", text=cur[0])
        if ok and name.strip() and name.strip() != cur[0]:
            try:
                self.db.rename_symbol(cur[0], name)
            except sqlite3.IntegrityError:
                QMessageBox.information(self, "Rename symbol", "That symbol is already in the list.")
                return
            self._reload(name.strip())

    def _toggle_archive(self):
        cur = self._current()
        if cur:
            self.db.set_symbol_active(cur[0], not cur[1])
            self._reload(cur[0])
