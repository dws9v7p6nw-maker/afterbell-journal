"""Reusable widgets: flow layout, tag toggles, star rating, image boxes, read-only tables."""
from __future__ import annotations

import html
import os
from pathlib import Path

from PySide6.QtCore import (
    QEasingCurve, QEvent, QLocale, QObject, QPoint, QPointF, QRect, QRectF, QSignalBlocker, QSize, Qt, QVariantAnimation,
    Signal,
)
from PySide6 import QtGui
from PySide6.QtGui import (
    QColor, QDoubleValidator, QFont, QImage, QImageReader, QKeySequence, QPainter, QPen, QPixmap,
)
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QButtonGroup, QDialog, QFrame, QHBoxLayout, QLabel, QLayout, QLineEdit, QListWidget,
    QPlainTextEdit, QPushButton, QScrollArea, QSizePolicy, QTableWidget, QTableWidgetItem, QToolButton, QVBoxLayout,
    QWidget,
)

import config
from config import fmt_quality, is_mistake, plain_number, quality_label
from contracts import journal_root
from db import group_tags
from style import BORDER, BORDER_STRONG, CONTROL_H, L, M, MUTED, PHONE, RADIUS_CARD, S, SURFACE, caps
import style as _style

_LAB_PAINT_CARD = getattr(_style, "paint_card", None)  # design-lab looks draw cards their own way (style_lab.py)

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp"}
IMAGE_FILTER = "Images (*.png *.jpg *.jpeg *.bmp *.gif *.webp)"


def repolish(w: QWidget):
    w.style().unpolish(w)
    w.style().polish(w)


def plain(text: str) -> str:
    """Text for a tooltip or a message box, which take anything that looks like HTML for HTML: shown as it is written."""
    return f'<p style="white-space: pre-wrap">{html.escape(text)}</p>' if text else ""


def as_written(text: str) -> str:
    """Text from a file or a backup, for a tooltip or a message box: unchanged when Qt shows it as it is anyway,
    and escaped (plain) when Qt would take it for HTML, so "<img src=...>" in it stays words and is never fetched."""
    return plain(text) if text and QtGui.Qt.mightBeRichText(text) else text


def clear_layout(layout: QLayout):
    while layout.count():
        item = layout.takeAt(0)
        if item.widget():
            item.widget().hide()  # don't linger on screen until the deferred delete runs
            item.widget().deleteLater()
        elif item.layout():
            clear_layout(item.layout())


class NumberValidator(QDoubleValidator):
    """For a box read with parse_number: the same numbers can be typed whatever region Windows is set to."""

    def __init__(self, low: float, high: float, decimals: int, parent: QObject):
        super().__init__(low, high, decimals, parent)
        self.setNotation(QDoubleValidator.StandardNotation)
        self.setLocale(QLocale.c())

    def validate(self, text: str, at: int):
        return super().validate(plain_number(text), at)[0], text, at

    def fixup(self, text: str) -> str:
        return text   # Qt's own takes every comma out


class ImagePasteFilter(QObject):
    """Makes Ctrl+V add a screenshot even while the cursor is in a text box.

    A text box takes Ctrl+V for itself, and with only a picture on the clipboard it has nothing to paste, so
    nothing happened. Now: picture and no text on the clipboard -> `paste()` is called instead (text pastes into
    the box exactly as before). Only acts on text boxes inside `owner`, and only while it's on screen."""

    def __init__(self, owner: QWidget, paste):
        super().__init__(owner)
        self._owner, self._paste = owner, paste
        QApplication.instance().installEventFilter(self)

    def eventFilter(self, obj, event):
        if event.type() == QEvent.KeyPress and isinstance(obj, (QLineEdit, QPlainTextEdit)) \
                and event.matches(QKeySequence.Paste) and self._owner.isVisible() and self._owner.isAncestorOf(obj):
            mime = QApplication.clipboard().mimeData()
            if mime is not None and mime.hasImage() and not mime.hasText():
                self._paste()
                return True
        return False


def stars_text(q: float) -> str:
    """'★★★☆☆' for 3, '★★★½☆' for 3.5 — used in lists and cards. "" for a trade that isn't rated."""
    if not q:
        return ""
    full = int(q)
    half = q - full >= 0.5
    return "★" * full + ("½" if half else "") + "☆" * (5 - full - half)


if _style.LAB:  # design-lab looks: a real half star instead of "½"
    stars_text = _style.stars_text  # noqa: F811


def short_symbol(symbol: str) -> str:
    """'Micro E-mini NASDAQ (MNQ)' -> 'MNQ', 'Micro Gold (COMEX)' -> 'MGC': the contract's ticker, for places too
    narrow for the full name (the phone app does the same). Uses the mapping "View on chart" already has; a symbol
    with no shorter ticker comes back unchanged. Display only: the stored symbol is never touched."""
    try:
        root = journal_root(symbol)
    except Exception:
        root = ""
    return root if root and len(root) < len(symbol or "") else (symbol or "")


class ElidedLabel(QLabel):
    """One line of text that ends in "…" when it runs out of room, instead of being chopped mid-letter.
    Whenever it is shortened, the full text is the tooltip.

    compact         a shorter way to say the same thing (e.g. with the ticker instead of the full contract name),
                    used only when the full text does not fit. A list gives several, tried longest first.

    give_way=True   takes whatever width is left over and never pushes its neighbours (list rows: the P/L on
                    the right always shows in full)
    give_way=False  asks for its full width, but can be squeezed when the row is too narrow
    """

    def __init__(self, text: str = "", give_way: bool = True, compact: str | list[str] | None = None, parent=None,
                 **kwargs):
        super().__init__(parent, **kwargs)
        # always plain text: what it shows often comes from a file (an imported CSV, say), and a QLabel left to guess
        # would read "<img src=...>" in it as a picture to fetch
        self.setTextFormat(Qt.PlainText)
        self._full = ""
        self._compact = [compact] if isinstance(compact, str) else list(compact or [])
        self.setSizePolicy(QSizePolicy.Ignored if give_way else QSizePolicy.Preferred, QSizePolicy.Preferred)
        self.setMinimumWidth(28)
        self.setText(text)

    def setText(self, text: str):
        self._full = text or ""
        self._fit()
        self.updateGeometry()

    def full_text(self) -> str:
        return self._full

    def _fit(self):
        fm, room = self.fontMetrics(), max(self.width() - 1, 0)
        options = [self._full, *self._compact]
        shown = next((o for o in options if fm.horizontalAdvance(o) <= room), None)
        if shown is None:  # not even the shortest fits: end it in "…"
            shown = fm.elidedText(options[-1], Qt.ElideRight, room)
        if shown != QLabel.text(self):
            QLabel.setText(self, shown)
        self.setToolTip(as_written(self._full) if shown != self._full else "")   # (a tooltip takes what looks like HTML for HTML)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._fit()

    def changeEvent(self, e):
        super().changeEvent(e)
        if e.type() in (QEvent.FontChange, QEvent.StyleChange):
            self._fit()

    def sizeHint(self) -> QSize:
        return QSize(self.fontMetrics().horizontalAdvance(self._full) + 2, super().sizeHint().height())

    def minimumSizeHint(self) -> QSize:
        return QSize(self.minimumWidth(), super().minimumSizeHint().height())


class FormScroll(QScrollArea):
    """Scrolls a form up and down: it is never narrower than the form, so beside a list (a splitter) the list gives
    way on a small screen instead. Only a form too wide for the screen even then scrolls sideways."""

    def minimumSizeHint(self) -> QSize:
        form = self.widget()
        width = form.minimumSizeHint().width() + self.verticalScrollBar().sizeHint().width() if form else 0
        room = self.screen().availableGeometry().width() - 300   # (the list at its narrowest and the margins)
        return QSize(min(width, room), super().minimumSizeHint().height())

    def setWidget(self, form: QWidget):
        super().setWidget(form)
        form.installEventFilter(self)

    def eventFilter(self, obj, event):
        if obj is self.widget() and event.type() == QEvent.LayoutRequest:
            self.updateGeometry()   # the form got wider (a trade with more in it): so does this
        return super().eventFilter(obj, event)


class TitleAndCaption(QWidget):
    """A heading with a quieter caption right after it, on one line (e.g. a symbol and its date on a gallery card).

    When the line is too narrow for both in full, the heading first switches to its short form (the ticker), and
    only then does the caption end in "…". Nothing is ever chopped mid-letter; the full text is the tooltip.
    """

    def __init__(self, title: str, caption: str, compact: str | None = None, parent=None):
        super().__init__(parent)
        self._full, self._compact = title, compact or title
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(S)
        self.title = QLabel(title, objectName="h2", textFormat=Qt.PlainText)
        self.caption = ElidedLabel(caption, objectName="caption")
        lay.addWidget(self.title)
        lay.addWidget(self.caption, 1)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        fm = self.title.fontMetrics()
        need = fm.horizontalAdvance(self._full) + S + self.caption.sizeHint().width()
        text = self._full if need <= self.width() else self._compact
        shown = fm.elidedText(text, Qt.ElideRight, max(self.width() - 2, 0))
        if shown != self.title.text():
            self.title.setText(shown)
        self.title.setToolTip(as_written(self._full) if shown != self._full else "")

    def sizeHint(self) -> QSize:
        fm = self.title.fontMetrics()
        return QSize(fm.horizontalAdvance(self._full) + S + self.caption.sizeHint().width(), super().sizeHint().height())


class Card(QFrame):
    """A section of the screen. How it looks depends on the chosen look (style.py):

    classic  a raised surface: rounded fill, hairline border and a soft painted shadow. The shadow is
             painted (not a QGraphicsEffect) so text keeps crisp ClearType rendering.
    phone    no box at all, like the phone app: the section sits straight on the black under a faint
             hairline; clickable cards shade softly on hover.

    set_colors() gives the card a fill: green / red days on the calendar, the day pop-up (shadow=True).
    Either way the shadow's small margin is kept: SHADOW (left, top, right, bottom), which layouts
    account for via STACK_GAP, so switching looks moves nothing.
    """

    SHADOW = (2, 1, 2, 5)
    STACK_GAP = L - 6  # layout spacing that gives a 16 px visual gap between stacked cards
    GRID_HGAP = L - 4

    def __init__(self, padding: int = 20, hoverable: bool = False, parent=None):
        super().__init__(parent, objectName="card")
        self._hover = 0.0
        self._anim = None
        self._shadow = False
        self._bar = None  # design-lab looks only: a coloured signal bar along the top edge (set_bar)
        if PHONE:
            self._fill = self._border = self._border_hover = None  # hairline only
        else:
            self._fill, self._border, self._border_hover = SURFACE, BORDER, BORDER_STRONG
        if hoverable:
            self.setAttribute(Qt.WA_Hover)
            self._anim = QVariantAnimation(self, duration=getattr(_style, "HOVER_MS", None) or (120 if PHONE else 140),
                                           easingCurve=QEasingCurve.OutCubic)
            self._anim.valueChanged.connect(self._set_hover)
        self.set_padding(padding)

    def set_padding(self, p: int):
        l, t, r, b = self.SHADOW
        self.setContentsMargins(p + l, p + t, p + r, p + b)

    def set_colors(self, fill: str | None = None, border: str | None = None, border_hover: str | None = None,
                   shadow: bool = False):
        """Tint the card, e.g. green / red for profit / loss days on the calendar. No fill: the look's plain card."""
        if fill is None and not PHONE:
            fill, border, border_hover = SURFACE, BORDER, BORDER_STRONG
        self._fill, self._border, self._border_hover = fill, border, border_hover or border
        self._shadow = shadow
        self.update()

    def set_bar(self, colour: str | None):
        """Design-lab looks: a thin coloured bar along the card's top edge (e.g. profit / loss days)."""
        self._bar = colour
        self.update()

    def _set_hover(self, v):
        self._hover = float(v)
        self.update()

    def event(self, e):
        if self._anim is not None and e.type() in (QEvent.HoverEnter, QEvent.HoverLeave):
            self._anim.stop()
            self._anim.setStartValue(self._hover)
            self._anim.setEndValue(1.0 if e.type() == QEvent.HoverEnter else 0.0)
            self._anim.start()
        return super().event(e)

    def paintEvent(self, _e):
        if _LAB_PAINT_CARD is not None:
            _LAB_PAINT_CARD(self)
        elif PHONE:
            self._paint_phone()
        else:
            self._paint_classic()

    def _paint_classic(self):
        l, t, r, b = self.SHADOW
        vis = QRectF(self.rect()).adjusted(l, t, -r, -b)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        lift = self._hover
        for i, alpha in enumerate((34, 22, 13, 7, 3), 1):
            p.setBrush(QColor(0, 0, 0, int(alpha * (1 + 0.5 * lift))))
            p.drawRoundedRect(vis.translated(0, i * 0.8).adjusted(-i * 0.35, 0, i * 0.35, 0),
                              RADIUS_CARD + i * 0.4, RADIUS_CARD + i * 0.4)
        border = QColor(self._border)
        strong = QColor(self._border_hover)
        border.setRgbF(*(a + (b_ - a) * lift for a, b_ in zip(border.getRgbF()[:3], strong.getRgbF()[:3])))
        p.setBrush(QColor(self._fill))
        p.setPen(QPen(border, 1))
        p.drawRoundedRect(vis.adjusted(0.5, 0.5, -0.5, -0.5), RADIUS_CARD, RADIUS_CARD)
        p.setPen(QPen(QColor(255, 255, 255, 7), 1))  # faint top highlight for a lit edge
        p.drawLine(QPointF(vis.left() + RADIUS_CARD, vis.top() + 1.5), QPointF(vis.right() - RADIUS_CARD, vis.top() + 1.5))
        p.end()

    def _paint_phone(self):
        from style import PRESS
        l, t, r, b = self.SHADOW
        vis = QRectF(self.rect()).adjusted(l, t, -r, -b)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        lift = self._hover
        if self._fill is None:
            if lift:
                shade = QColor(PRESS)
                shade.setAlphaF(lift)
                p.setBrush(shade)
                p.drawRoundedRect(vis, RADIUS_CARD, RADIUS_CARD)
            p.fillRect(QRectF(vis.left(), vis.top(), vis.width(), 1), QColor(BORDER))  # the hairline
            p.end()
            return
        if self._shadow:  # only for something floating over the page
            for i, alpha in enumerate((60, 40, 24, 12, 5), 1):
                p.setBrush(QColor(0, 0, 0, alpha))
                p.drawRoundedRect(vis.translated(0, i * 0.8).adjusted(-i * 0.35, 0, i * 0.35, 0),
                                  RADIUS_CARD + i * 0.4, RADIUS_CARD + i * 0.4)
        p.setBrush(QColor(self._fill))
        if self._border:
            border, strong = QColor(self._border), QColor(self._border_hover)
            border.setRgbF(*(a + (b_ - a) * lift for a, b_ in zip(border.getRgbF()[:3], strong.getRgbF()[:3])))
            p.setPen(QPen(border, 1))
        p.drawRoundedRect(vis.adjusted(0.5, 0.5, -0.5, -0.5), RADIUS_CARD, RADIUS_CARD)
        p.end()


def card(title: str | None = None, spacing: int = M, padding: int = 20) -> tuple[Card, QVBoxLayout]:
    frame = Card(padding)
    lay = QVBoxLayout(frame)
    lay.setSpacing(spacing)
    if title:
        lay.addWidget(QLabel(caps(title), objectName="section"))
    return frame, lay


def load_image(path: str, max_width: int | None = None) -> QImage:
    """Load an image, optionally downscaled on read (fast for big screenshots). Safe to call from a background
    thread (QPixmap is not — turn the result into one on the main thread)."""
    if not path or not os.path.exists(path):
        return QImage()
    reader = QImageReader(path)
    reader.setAutoTransform(True)
    if max_width:
        size = reader.size()
        if size.isValid() and size.width() > max_width:
            reader.setScaledSize(size.scaled(max_width, 100000, Qt.KeepAspectRatio))
    return reader.read()


class FlowLayout(QLayout):
    """Lays widgets out left-to-right, wrapping onto new lines."""

    def __init__(self, parent=None, hspacing=6, vspacing=6):
        super().__init__(parent)
        self._items = []
        self._h, self._v = hspacing, vspacing
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item):
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, i):
        return self._items[i] if 0 <= i < len(self._items) else None

    def takeAt(self, i):
        return self._items.pop(i) if 0 <= i < len(self._items) else None

    def expandingDirections(self):
        return Qt.Orientation(0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._do_layout(QRect(0, 0, width, 0), test=True)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._do_layout(rect, test=False)

    def sizeHint(self):
        # Natural size is everything on one line; heightForWidth handles wrapping.
        items = [i for i in self._items if not i.isEmpty()]
        m = self.contentsMargins()
        width = sum(i.sizeHint().width() for i in items) + self._h * max(len(items) - 1, 0)
        height = max((i.sizeHint().height() for i in items), default=0)
        return QSize(width + m.left() + m.right(), height + m.top() + m.bottom())

    def minimumSize(self):
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        m = self.contentsMargins()
        return size + QSize(m.left() + m.right(), m.top() + m.bottom())

    def _do_layout(self, rect, test):
        m = self.contentsMargins()
        r = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        x, y, line_h = r.x(), r.y(), 0
        for item in self._items:
            if item.isEmpty():
                continue
            hint = item.sizeHint()
            if x + hint.width() > r.right() + 1 and line_h > 0:
                x = r.x()
                y += line_h + self._v
                line_h = 0
            if not test:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x += hint.width() + self._h
            line_h = max(line_h, hint.height())
        return y + line_h - rect.y() + m.bottom()


class TagButton(QPushButton):
    def __init__(self, tag, parent=None):
        super().__init__(tag.name.replace("&", "&&"), parent, objectName="tag", checkable=True)
        self.tag = tag
        if is_mistake(tag):
            self.setProperty("mistake", True)


class LockedTagButton(TagButton):
    """A tag the journal sets itself (a Source tag: where the trade came from). It looks like any other tag but a
    click never switches it on or off, and it takes no keyboard focus."""

    def __init__(self, tag, tip: str = "", parent=None):
        super().__init__(tag, parent)
        self.setFocusPolicy(Qt.NoFocus)
        self.setCursor(Qt.ArrowCursor)
        if tip:
            self.setToolTip(tip)

    def nextCheckState(self):
        pass  # a click leaves it as it is


def toggle_pill(text: str) -> QPushButton:
    """A checkable pill styled like the tag toggles (used for filter choices)."""
    return QPushButton(text.replace("&", "&&"), objectName="tag", checkable=True)


class ChoiceRow(QWidget):
    """Pick exactly one option from a row of buttons. With an `other_label` (strategy, timeframe), one more
    button by that name reveals a text field for a custom value; None leaves it out."""

    changed = Signal()

    def __init__(self, other_label: str | None = "Other", placeholder: str = "", trailing: QWidget | None = None,
                 parent=None):
        super().__init__(parent)
        self.other_label = other_label
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(S)
        holder = QWidget()
        self._flow = FlowLayout(holder, S, S)
        lay.addWidget(holder)
        self.other_edit = QLineEdit(placeholderText=placeholder)
        self.other_edit.setMaximumWidth(320)
        self.other_edit.hide()
        self.other_edit.textChanged.connect(self.changed)
        lay.addWidget(self.other_edit)
        self._trailing = trailing
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._group.buttonToggled.connect(self._on_toggled)
        self._buttons: dict[str, QPushButton] = {}

    def set_options(self, names: list[str], tooltips: dict[str, str] | None = None):
        choice, other = self.value()
        while self._flow.count():
            w = self._flow.takeAt(0).widget()
            if w is not None and w is not self._trailing:
                self._group.removeButton(w)
                w.hide()
                w.deleteLater()
        self._buttons = {}
        for name in [*names] + ([self.other_label] if self.other_label else []):
            b = QPushButton(name.replace("&", "&&"), objectName="choice", checkable=True)  # "&" isn't a shortcut
            if tooltips and name in tooltips:
                b.setToolTip(as_written(tooltips[name]))
            self._group.addButton(b)
            self._buttons[name] = b
            self._flow.addWidget(b)
        if self._trailing is not None:
            self._flow.addWidget(self._trailing)
        self.set_value(choice if choice in self._buttons else (self.other_label if other else ""), other)

    def _on_toggled(self, button, on):
        if self.other_label and button is self._buttons.get(self.other_label):
            self.other_edit.setVisible(on)
            if on and self.isVisible():
                self.other_edit.setFocus()
        if on:
            self.changed.emit()

    def value(self) -> tuple[str, str]:
        choice = next((n for n, b in self._buttons.items() if b.isChecked()), "")
        return choice, self.other_edit.text().strip()

    def offer_and_pick(self, names: list[str], choice: str):
        """Offers `names`, plus `choice` when it isn't one of them (a symbol from an import, or one archived since),
        and picks `choice`: so saving keeps it as it is."""
        self.set_options(names + ([choice] if choice and choice not in names else []))
        self.set_value(choice)

    def set_value(self, choice: str, other: str = ""):
        blocker = QSignalBlocker(self)
        self._group.setExclusive(False)  # allow "nothing selected"
        for name, b in self._buttons.items():
            b.setChecked(name == choice)
        self._group.setExclusive(True)
        self.other_edit.setText(other)
        self.other_edit.setVisible(choice == self.other_label)
        blocker.unblock()


GROUP_LABEL_WIDTH = 168


def tabular_figures(widget: QWidget):
    """Figures of equal width, so prices and P/L line up in columns."""
    font = QFont(widget.font())
    try:
        font.setFeature(QFont.Tag("tnum"), 1)
    except Exception:  # noqa: BLE001 (an older Qt: the look's own figures are used)
        return
    widget.setFont(font)


def plain_table(columns: list[str] | tuple[str, ...]) -> QTableWidget:
    """A plain read-only table, set up like the Stats breakdown tables."""
    t = QTableWidget(0, len(columns))
    t.setHorizontalHeaderLabels(list(columns))
    t.verticalHeader().setVisible(False)
    t.verticalHeader().setDefaultSectionSize(CONTROL_H)
    t.setFocusPolicy(Qt.NoFocus)
    t.setTabKeyNavigation(False)   # Tab goes on from a row's tick box to the next one, instead of stopping there
    t.setEditTriggers(QAbstractItemView.NoEditTriggers)
    t.setSelectionMode(QAbstractItemView.NoSelection)
    t.setSelectionBehavior(QAbstractItemView.SelectRows)   # the whole row lights up under the mouse
    t.setAlternatingRowColors(True)
    t.setShowGrid(False)
    t.setWordWrap(False)
    t.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
    t.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
    t.horizontalHeader().setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
    t.horizontalHeader().setHighlightSections(False)
    tabular_figures(t)
    return t


def table_item(text: str, right: bool = False, colour: str | None = None, tip: str = "") -> QTableWidgetItem:
    """A read-only cell: left or right aligned, in a colour, with a tooltip shown as written."""
    item = QTableWidgetItem(text)
    item.setTextAlignment((Qt.AlignRight if right else Qt.AlignLeft) | Qt.AlignVCenter)
    if colour:
        item.setForeground(QColor(colour))
    if tip:
        item.setToolTip(as_written(tip))   # often the file's own words: never read as HTML
    return item


def field_box(label: str, widget: QWidget) -> QVBoxLayout:
    """A form field: its label in small capitals, the input under it."""
    lay = QVBoxLayout()
    lay.setSpacing(S)
    lay.addWidget(QLabel(caps(label), objectName="fieldLabel"))
    lay.addWidget(widget)
    return lay


def select_by_id(items: QListWidget, item_id):
    """Selects the row whose id (Qt.UserRole) is `item_id`, or none, without telling anyone (no signals)."""
    items.blockSignals(True)
    items.setCurrentItem(None)
    for i in range(items.count()):
        if items.item(i).data(Qt.UserRole) == item_id:
            items.setCurrentRow(i)
    items.blockSignals(False)


def add_tag_groups(layout: QVBoxLayout, categories: dict, make_button, add_button=None):
    """Lay out tag toggles: a heading per category, then one labelled row per group.

    Groups ("Fair Value Gap", "Change of character", …) keep related tags together;
    a category without group names is a single wrapping row. `make_button(tag)`
    returns the button to place; `add_button(category)`, when given, a button that ends the category's last row.
    """
    for i, (category, tags) in enumerate(categories.items()):
        if i:
            layout.addSpacing(M)
        layout.addWidget(QLabel(caps(category), objectName="section", textFormat=Qt.PlainText))
        groups = group_tags(tags)
        labelled = any(groups)
        for grp, group in groups.items():
            row = QHBoxLayout()
            row.setSpacing(M)
            if labelled:
                lbl = QLabel(grp or "Other", objectName="caption", textFormat=Qt.PlainText)
                lbl.setFixedWidth(GROUP_LABEL_WIDTH)
                lbl.setContentsMargins(0, 6, 0, 0)  # centre on the first row of 28 px pills
                row.addWidget(lbl, 0, Qt.AlignTop)
            holder = QWidget()
            flow = FlowLayout(holder, S, S)
            for tag in group:
                flow.addWidget(make_button(tag))
            if add_button is not None and grp == list(groups)[-1]:
                flow.addWidget(add_button(category))
            row.addWidget(holder, 1)
            layout.addLayout(row)


def chip(text: str, mistake: bool = False, other: bool = False, strategy: bool = False,
         review: bool = False) -> QLabel:
    lbl = QLabel(text, objectName="chip", textFormat=Qt.PlainText)   # tag and strategy names: shown as written
    for name, on in (("mistake", mistake), ("other", other), ("strategy", strategy), ("review", review)):
        if on:
            lbl.setProperty(name, True)
    return lbl


class ImageTabs(QWidget):
    """A row of labelled tabs, one per screenshot (with thumbnails if given). Pick one to show it."""

    selected = Signal(int)

    def __init__(self, thumbnails: bool = True, parent=None):
        super().__init__(parent)
        self._thumbs = thumbnails
        self._flow = FlowLayout(self, S, S)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._group.idClicked.connect(self.selected)

    def set_items(self, items: list[tuple[str, QPixmap | None]], current: int = 0):
        for b in self._group.buttons():
            self._group.removeButton(b)
        while self._flow.count():
            w = self._flow.takeAt(0).widget()
            w.hide()
            w.deleteLater()
        for i, (label, pix) in enumerate(items):
            b = QToolButton(objectName="imgTab", checkable=True)
            b.setText(label.replace("&", "&&"))
            if self._thumbs and pix is not None and not pix.isNull():
                b.setIcon(pix.scaled(96, 54, Qt.KeepAspectRatio, Qt.SmoothTransformation))
                b.setIconSize(QSize(96, 54))
                b.setToolButtonStyle(Qt.ToolButtonTextUnderIcon)
            b.setToolTip(as_written(f"Show {label}"))
            self._group.addButton(b, i)
            self._flow.addWidget(b)
        self.set_current(current)
        self.setVisible(bool(items))

    def set_current(self, i: int):
        b = self._group.button(i)
        if b is not None:
            b.setChecked(True)


def image_label(timeframe: str, index: int) -> str:
    return timeframe.strip() or f"Image {index + 1}"


class _Stars(QWidget):
    """Five painted stars that can show halves. Left half of a star = .5, right half = whole."""

    picked = Signal(float)
    hovered = Signal(float)  # 0 when the pointer leaves

    SIZE, GAP = 26, 8

    def __init__(self, parent=None):
        super().__init__(parent)
        self.value = 0.0
        self.setMouseTracking(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedSize(5 * self.SIZE + 4 * self.GAP, self.SIZE + 4)
        self.setToolTip("Click the left half of a star for a half star, the right half for a whole star. "
                        "Click the same one again to take the rating off.")

    def value_at(self, x: float) -> float:
        step = self.SIZE + self.GAP
        i = min(max(int(x // step), 0), 4)
        within = x - i * step
        return i + (0.5 if within < self.SIZE / 2 else 1.0)

    def mouseMoveEvent(self, e):
        self.hovered.emit(self.value_at(e.position().x()))

    def leaveEvent(self, e):
        self.hovered.emit(0)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.picked.emit(self.value_at(e.position().x()))

    def paintEvent(self, _e):
        from style import STAR, STAR_OFF
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        for i in range(5):
            x = i * (self.SIZE + self.GAP)
            path = _star_path(QRectF(x, 2, self.SIZE, self.SIZE))
            p.setBrush(QColor(STAR_OFF))
            p.drawPath(path)
            fill = min(max(self.value - i, 0.0), 1.0)
            if fill:
                p.save()
                p.setClipRect(QRectF(x, 0, self.SIZE * fill, self.height()))
                p.setBrush(QColor(STAR))
                p.drawPath(path)
                p.restore()
        p.end()


def _star_path(r: QRectF):
    import math
    from PySide6.QtGui import QPainterPath
    cx, cy = r.center().x(), r.center().y() + r.height() * 0.04
    outer, inner = r.width() / 2, r.width() / 2 * 0.45
    path = QPainterPath()
    for k in range(10):
        rad = outer if k % 2 == 0 else inner
        ang = math.radians(-90 + k * 36)
        pt = QPointF(cx + rad * math.cos(ang), cy + rad * math.sin(ang))
        path.moveTo(pt) if k == 0 else path.lineTo(pt)
    path.closeSubpath()
    return path


class StarRating(QWidget):
    """Setup quality, 0.5 to 5 in half steps; 0 = not rated."""

    changed = Signal(float)

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self._stars = _Stars()
        self._stars.picked.connect(lambda v: self.set_value(0 if v == self._value else v, emit=True))
        self._stars.hovered.connect(lambda v: self._show(v or self._value))  # preview, revert on leave
        lay.addWidget(self._stars)
        self._label = QLabel(objectName="muted")
        lay.addSpacing(M)
        lay.addWidget(self._label)
        lay.addStretch()
        self._value = 0
        self.set_value(0)

    def value(self):
        return self._value

    def _show(self, v):
        self._stars.value = v
        self._stars.update()
        self._label.setText(f"{fmt_quality(v)}/5 · {quality_label(v)}" if v else "Not rated")

    def set_value(self, v, emit=False):
        self._value = v
        self._show(v)
        if emit:
            self.changed.emit(v)


class ImageBox(QFrame):
    """Paints a pixmap scaled to fit (never cropped), or placeholder text."""

    clicked = Signal()

    def __init__(self, placeholder="", height=None, object_name="imageBox", parent=None):
        super().__init__(parent, objectName=object_name)
        self._pix = QPixmap()
        self._scaled = None
        self._scaled_for = None
        self._placeholder = placeholder
        if height:
            self.setFixedHeight(height)
            self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        else:
            self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

    def set_pixmap(self, pix: QPixmap | None):
        self._pix = pix if pix is not None and not pix.isNull() else QPixmap()
        self._scaled = None
        if self.property("filled") != self.has_image():
            self.setProperty("filled", self.has_image())
            repolish(self)
        self.update()

    def has_image(self) -> bool:
        return not self._pix.isNull()

    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        r = self.contentsRect().adjusted(6, 6, -6, -6)
        if self._pix.isNull():
            p.setPen(QColor(MUTED))
            p.drawText(r, Qt.AlignCenter | Qt.TextWordWrap, self._placeholder)
        else:
            dpr = self.devicePixelRatioF()
            if self._scaled is None or self._scaled_for != (r.size(), dpr):
                self._scaled = self._pix.scaled(r.size() * dpr, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                self._scaled.setDevicePixelRatio(dpr)
                self._scaled_for = (r.size(), dpr)
            w = self._scaled.width() / dpr
            h = self._scaled.height() / dpr
            p.drawPixmap(int(r.x() + (r.width() - w) / 2), int(r.y() + (r.height() - h) / 2), self._scaled)
        p.end()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)


class DropImageBox(ImageBox):
    """ImageBox that accepts image files dragged in from Explorer."""

    fileDropped = Signal(str)

    def __init__(self, placeholder="", height=None, parent=None):
        super().__init__(placeholder, height, parent=parent)
        self.setAcceptDrops(True)
        self.setAttribute(Qt.WA_Hover)
        self.setCursor(Qt.PointingHandCursor)

    @staticmethod
    def _image_path(mime):
        for url in mime.urls():
            if url.isLocalFile() and Path(url.toLocalFile()).suffix.lower() in IMAGE_EXTS:
                return url.toLocalFile()
        return None

    def dragEnterEvent(self, event):
        if self._image_path(event.mimeData()):
            event.acceptProposedAction()

    def dropEvent(self, event):
        path = self._image_path(event.mimeData())
        if path:
            event.acceptProposedAction()
            self.fileDropped.emit(path)


def openable_image(path: str) -> str:
    """The picture at `path` as a full path, when it is safe to hand to Windows ("Open in default viewer"): a picture
    file in the journal's own screenshots folder. Otherwise "". A name read from a doctored backup could point anywhere
    (a network share, a program dressed up as a picture); none of that is ever opened. Looks at the disk only once
    the path is known to be in the screenshots folder, so a network path is never even touched."""
    if not path or Path(path).suffix.lower() not in IMAGE_EXTS:
        return ""
    try:
        full = os.path.normcase(os.path.abspath(path))
        folder = os.path.normcase(os.path.abspath(config.SHOTS_DIR))
        if full.startswith(("\\\\", "//")) or os.path.dirname(full) != folder or not os.path.isfile(full):
            return ""
        real = os.path.normcase(os.path.realpath(full))   # (a link in the folder that leads somewhere else)
        if os.path.dirname(real) != os.path.normcase(os.path.realpath(folder)) \
                or os.path.splitext(real)[1] not in IMAGE_EXTS:
            return ""
    except (OSError, ValueError):
        return ""
    return full


class ImageViewer(QDialog):
    """Full-size screenshot viewer."""

    def __init__(self, pix: QPixmap, title: str, path: str = "", parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        box = ImageBox(object_name="viewer")
        box.set_pixmap(pix)
        lay.addWidget(box)
        bar = QHBoxLayout()
        bar.setContentsMargins(L, M, L, M)
        bar.setSpacing(S)
        bar.addWidget(QLabel(f"{pix.width()} × {pix.height()}  ·  Esc to close", objectName="caption"))
        bar.addStretch()
        self.open_btn = None
        if openable_image(path):   # only the journal's own pictures: never a path from elsewhere
            self.open_btn = QPushButton("Open in default viewer")
            self.open_btn.clicked.connect(lambda: (safe := openable_image(path)) and os.startfile(safe))
            bar.addWidget(self.open_btn)
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.accept)
        bar.addWidget(close_btn)
        lay.addLayout(bar)
        screen = (parent.screen() if parent else self.screen()).availableGeometry()
        self.resize(int(screen.width() * 0.85), int(screen.height() * 0.85))
