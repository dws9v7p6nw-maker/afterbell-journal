"""Design tokens, Qt stylesheet, app-wide widget polish and the app icon.

Everything visual is defined here so every screen stays consistent:
  spacing  4 / 8 / 12 / 16 / 24        radius  6 (controls) · 10 (cards) · pills
  type     9 / 10 / 12 / 17 pt         weight  400, plus 600 for emphasis
  controls 34 px tall (tag toggles 28 px)
"""
import tempfile
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QEvent, QObject, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPalette, QPen, QPixmap
from PySide6.QtWidgets import (
    QAbstractButton, QAbstractScrollArea, QAbstractSpinBox, QComboBox, QDateEdit, QLineEdit, QPushButton,
    QStyledItemDelegate, QTabBar,
)

# ---- spacing & geometry -------------------------------------------------------
XS, S, M, L, XL = 4, 8, 12, 16, 24
PAGE_MARGIN = XL
RADIUS_CONTROL = 6
RADIUS_CARD = 10
CONTROL_H = 34
TAG_H = 28

# ---- type -----------------------------------------------------------------------
FONT = "Segoe UI"
CAPTION, BODY, TITLE, DISPLAY = 9, 10, 12, 17  # pt

# ---- colour ---------------------------------------------------------------------
BG = "#0d1015"
SURFACE = "#14181f"
SURFACE_2 = "#1a1f27"
SURFACE_3 = "#212731"
BORDER = "#232933"
BORDER_STRONG = "#2f3642"
TEXT = "#e3e6eb"
TEXT_2 = "#b3b9c4"
MUTED = "#7f8796"
FAINT = "#545b68"
ACCENT = "#5b84d6"
ACCENT_HOVER = "#6b91de"
ACCENT_PRESS = "#4e75c2"
ACCENT_TINT = "#1b2537"
WIN = "#4fae7f"
WIN_TINT = "#14251d"
LOSS = "#d4686d"
LOSS_TINT = "#291719"
WARN = "#c8a056"
WARN_TINT = "#241e13"
STAR = WARN
STAR_OFF = "#2b313b"


def _asset_dir() -> Path:
    d = Path(tempfile.gettempdir()) / "afterbell-journal-ui"
    d.mkdir(exist_ok=True)
    return d


def _draw_asset(path: Path, size: int, draw):
    pix = QPixmap(size, size)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing)
    draw(p, size)
    p.end()
    pix.save(str(path), "PNG")


def asset(name: str) -> str:
    """Path of a generated UI icon (created by apply_theme)."""
    return (_asset_dir() / f"{name}.png").as_posix()


def _make_assets() -> dict[str, str]:
    d = _asset_dir()

    def chevron(p, s):
        p.setPen(QPen(QColor(MUTED), s / 9, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        path = QPainterPath(QPointF(s * 0.25, s * 0.38))
        path.lineTo(QPointF(s * 0.5, s * 0.62))
        path.lineTo(QPointF(s * 0.75, s * 0.38))
        p.drawPath(path)

    def chevron_up(p, s):
        p.setPen(QPen(QColor(TEXT_2), s / 9, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        path = QPainterPath(QPointF(s * 0.25, s * 0.62))
        path.lineTo(QPointF(s * 0.5, s * 0.38))
        path.lineTo(QPointF(s * 0.75, s * 0.62))
        p.drawPath(path)

    def check(p, s):
        p.setPen(QPen(QColor("white"), s / 8, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        path = QPainterPath(QPointF(s * 0.24, s * 0.52))
        path.lineTo(QPointF(s * 0.43, s * 0.70))
        path.lineTo(QPointF(s * 0.76, s * 0.32))
        p.drawPath(path)

    assets = {}
    for name, fn in (("chevron", chevron), ("chevron_up", chevron_up), ("check", check)):
        f = d / f"{name}.png"
        _draw_asset(f, 32, fn)
        assets[name] = f.as_posix()
    return assets


def build_qss(a: dict[str, str]) -> str:
    return f"""
* {{ font-family: "{FONT}"; font-size: {BODY}pt; color: {TEXT}; outline: 0; }}
QMainWindow, QDialog, QWidget#page {{ background: {BG}; }}
QToolTip {{ background: {SURFACE_3}; color: {TEXT}; border: 1px solid {BORDER_STRONG}; padding: 4px 8px; }}

/* ---- text ---- */
QLabel {{ background: transparent; }}
QLabel#h1 {{ font-size: {DISPLAY}pt; font-weight: 600; }}
QLabel#h2 {{ font-size: {TITLE}pt; font-weight: 600; }}
QLabel#muted {{ color: {MUTED}; }}
QLabel#caption {{ color: {MUTED}; font-size: {CAPTION}pt; }}
QLabel#section, QLabel#fieldLabel {{ color: {MUTED}; font-size: {CAPTION}pt; font-weight: 600; }}
QLabel#rowTitle {{ font-weight: 600; }}
QLabel#notes {{ color: {TEXT_2}; }}
QLabel#stars {{ color: {STAR}; }}
QLabel#pnlPos {{ color: {WIN}; font-weight: 600; }}
QLabel#pnlNeg {{ color: {LOSS}; font-weight: 600; }}
QLabel#pnlOpen {{ color: {TEXT_2}; font-weight: 600; }}
QLabel#empty {{ color: {MUTED}; padding: 48px; }}
QLabel#listEmpty {{ color: {MUTED}; padding: 28px 16px; }}
QLabel#statValue {{ font-size: {DISPLAY}pt; font-weight: 600; }}
QLabel#statValue[tone="pos"] {{ color: {WIN}; }}
QLabel#statValue[tone="neg"] {{ color: {LOSS}; }}

QLabel#chip, QLabel#pillWin, QLabel#pillLoss {{
    font-size: {CAPTION}pt; border-radius: 10px; padding: 2px 8px; border: 1px solid {BORDER_STRONG};
    background: {SURFACE_2}; color: {TEXT_2};
}}
QLabel#chip[mistake="true"] {{ color: {WARN}; background: {WARN_TINT}; border-color: #3b3220; }}
QLabel#chip[other="true"] {{ border-style: dashed; }}
QLabel#chip[strategy="true"] {{ color: {TEXT}; background: {ACCENT_TINT}; border-color: #2c3d5e; font-weight: 600; }}
QLabel#pillWin {{ color: {WIN}; background: {WIN_TINT}; border-color: #1f3a2c; font-weight: 600; }}
QLabel#pillLoss {{ color: {LOSS}; background: {LOSS_TINT}; border-color: #432428; font-weight: 600; }}

/* ---- inputs ---- */
QLineEdit, QPlainTextEdit, QComboBox, QDateEdit {{
    background: {SURFACE_2}; border: 1px solid {BORDER}; border-radius: {RADIUS_CONTROL}px;
    padding: 0 10px; selection-background-color: {ACCENT}; selection-color: white;
}}
QPlainTextEdit {{ padding: 8px 10px; }}
QLineEdit:hover, QPlainTextEdit:hover, QComboBox:hover, QDateEdit:hover {{ border-color: {BORDER_STRONG}; }}
QLineEdit:focus, QPlainTextEdit:focus, QComboBox:focus, QDateEdit:focus, QComboBox:on {{ border-color: {ACCENT}; }}
QLineEdit:disabled, QComboBox:disabled {{ color: {FAINT}; }}
QLineEdit[readOnly="true"] {{ background: {SURFACE}; color: {TEXT}; font-weight: 600; }}
QLineEdit[readOnly="true"]:hover {{ border-color: {BORDER}; }}
QAbstractSpinBox QLineEdit, QComboBox QLineEdit {{ background: transparent; border: none; padding: 0; margin: 0; }}
QComboBox {{ padding-right: 28px; }}
QComboBox::drop-down, QDateEdit::drop-down {{
    subcontrol-origin: padding; subcontrol-position: center right; width: 28px; border: none; background: transparent;
}}
QComboBox::down-arrow, QDateEdit::down-arrow {{ image: url("{a['chevron']}"); width: 12px; height: 12px; }}
QComboBox QAbstractItemView {{
    background: {SURFACE_2}; border: 1px solid {BORDER_STRONG}; padding: 4px;
    selection-background-color: {SURFACE_3}; selection-color: {TEXT};
}}
QComboBox QAbstractItemView::item {{ min-height: 30px; padding: 0 8px; border-radius: 4px; }}
QComboBox QAbstractItemView::item:hover {{ background: {SURFACE_3}; }}

QCheckBox {{ spacing: 8px; color: {TEXT_2}; }}
QCheckBox:hover {{ color: {TEXT}; }}
QCheckBox::indicator {{
    width: 16px; height: 16px; border-radius: 4px; border: 1px solid {BORDER_STRONG}; background: {SURFACE_2};
}}
QCheckBox::indicator:hover {{ border-color: {MUTED}; }}
QCheckBox::indicator:checked {{ background: {ACCENT}; border-color: {ACCENT}; image: url("{a['check']}"); }}
QCheckBox:disabled {{ color: {FAINT}; }}
QCheckBox::indicator:disabled, QCheckBox::indicator:checked:disabled {{
    background: {SURFACE}; border-color: {BORDER}; image: none;
}}
QCheckBox#inline {{ font-size: {CAPTION}pt; color: {MUTED}; spacing: 6px; }}
QCheckBox#inline:hover {{ color: {TEXT_2}; }}
QCheckBox#inline::indicator {{ width: 13px; height: 13px; border-radius: 3px; }}

/* ---- buttons ---- */
QPushButton {{
    background: {SURFACE_2}; border: 1px solid {BORDER}; border-radius: {RADIUS_CONTROL}px;
    padding: 0 14px; color: {TEXT};
}}
QPushButton:hover {{ background: {SURFACE_3}; border-color: {BORDER_STRONG}; }}
QPushButton:pressed {{ background: {SURFACE}; border-color: {BORDER_STRONG}; }}
QPushButton:disabled {{ background: {SURFACE}; border-color: {BORDER}; color: {FAINT}; }}

QPushButton#primary {{ background: {ACCENT}; border-color: {ACCENT}; color: white; font-weight: 600; }}
QPushButton#primary:hover {{ background: {ACCENT_HOVER}; border-color: {ACCENT_HOVER}; }}
QPushButton#primary:pressed {{ background: {ACCENT_PRESS}; border-color: {ACCENT_PRESS}; }}
QPushButton#primary:disabled {{ background: {SURFACE}; border-color: {BORDER}; color: {FAINT}; font-weight: 600; }}

QPushButton#danger {{ color: {LOSS}; }}
QPushButton#danger:hover {{ background: {LOSS_TINT}; border-color: #432428; }}
QPushButton#danger:pressed {{ background: {SURFACE}; }}
QPushButton#danger:disabled {{ color: {FAINT}; background: {SURFACE}; border-color: {BORDER}; }}

QPushButton#link {{ background: transparent; border: none; padding: 0; color: {ACCENT}; text-align: left; }}
QPushButton#link:hover {{ color: {ACCENT_HOVER}; }}
QPushButton#link:pressed {{ color: {ACCENT_PRESS}; }}
QPushButton#link:disabled {{ background: transparent; border: none; color: {FAINT}; }}

QPushButton#tag {{
    background: transparent; border: 1px solid {BORDER_STRONG}; border-radius: 13px;
    padding: 0 12px; color: {TEXT_2};
}}
QPushButton#tag:hover {{ background: {SURFACE_2}; color: {TEXT}; border-color: #3b4350; }}
QPushButton#tag:pressed {{ background: {SURFACE}; }}
QPushButton#tag:checked {{ background: {ACCENT_TINT}; border-color: {ACCENT}; color: {TEXT}; }}
QPushButton#tag:checked:hover {{ border-color: {ACCENT_HOVER}; }}
QPushButton#tag[mistake="true"]:checked {{ background: {WARN_TINT}; border-color: {WARN}; }}

QPushButton#choice {{ color: {TEXT_2}; min-width: 72px; }}
QPushButton#choice:hover {{ color: {TEXT}; }}
QPushButton#choice:checked {{ background: {ACCENT_TINT}; border-color: {ACCENT}; color: {TEXT}; }}
QPushButton#choice:checked:hover {{ border-color: {ACCENT_HOVER}; }}
QPushButton#rate {{ color: {TEXT_2}; min-width: 40px; padding: 0 4px; }}
QPushButton#rate:hover {{ color: {TEXT}; }}
QPushButton#rate:checked {{ background: {ACCENT_TINT}; border-color: {ACCENT}; color: {TEXT}; }}
QPushButton#rate:checked:hover {{ border-color: {ACCENT_HOVER}; }}

QPushButton#flag {{ color: {TEXT_2}; }}
QPushButton#flag:checked {{ background: {WARN_TINT}; border-color: {WARN}; color: {TEXT}; }}
QPushButton#flag:checked:hover {{ border-color: #d9b46c; }}
QLabel#flagMark {{ color: {WARN}; font-weight: 600; }}
QLabel#chip[review="true"] {{ color: {WARN}; background: {WARN_TINT}; border-color: {WARN}; font-weight: 600; }}

QPushButton#win, QPushButton#loss {{ color: {MUTED}; min-width: 52px; }}
QPushButton#be {{ color: {MUTED}; padding: 0 10px; }}
QPushButton#be:hover {{ color: {TEXT}; }}
QPushButton#be:checked {{ background: {SURFACE_3}; border-color: {TEXT_2}; color: {TEXT}; font-weight: 600; }}
QPushButton#win:hover, QPushButton#loss:hover {{ color: {TEXT}; }}
QPushButton#win:checked {{ background: {WIN_TINT}; border-color: {WIN}; color: {TEXT}; font-weight: 600; }}
QPushButton#loss:checked {{ background: {LOSS_TINT}; border-color: {LOSS}; color: {TEXT}; font-weight: 600; }}

QToolButton#star {{ background: transparent; border: none; color: {STAR_OFF}; font-size: {DISPLAY}pt; padding: 0 2px; }}
QToolButton#star[on="true"] {{ color: {STAR}; }}

QToolButton#imgTab {{
    background: {SURFACE_2}; border: 1px solid {BORDER}; border-radius: {RADIUS_CONTROL}px;
    padding: 4px 10px; color: {TEXT_2}; font-size: {CAPTION}pt; font-weight: 600;
}}
QToolButton#imgTab:hover {{ border-color: {BORDER_STRONG}; color: {TEXT}; }}
QToolButton#imgTab:checked {{ background: {ACCENT_TINT}; border-color: {ACCENT}; color: {TEXT}; }}

QLineEdit[overridden="true"] {{ border-color: {WARN}; background: {WARN_TINT}; }}
QLineEdit[autofilled="true"] {{ border-color: {ACCENT}; background: {ACCENT_TINT}; }}
QLineEdit[unread="true"] {{ border-color: {WARN}; }}
QLabel#overrideMark {{ color: {WARN}; font-size: {CAPTION}pt; font-weight: 600; }}
QLabel#fieldFlag {{ color: {TEXT_2}; font-size: {CAPTION}pt; font-weight: 600; }}
QLabel#orderNum[tone="pos"] {{ color: {WIN}; }}
QLabel#orderNum[tone="neg"] {{ color: {LOSS}; }}
QLabel#reportNote {{
    color: {WARN}; background: {WARN_TINT}; border: 1px solid #3b3220;
    border-radius: {RADIUS_CONTROL}px; padding: 6px 10px;
}}
QLabel#focus {{ font-size: {TITLE}pt; font-weight: 600; }}

/* ---- images ---- */
QFrame#imageBox {{ background: {SURFACE_2}; border: 1px dashed {BORDER_STRONG}; border-radius: {RADIUS_CONTROL}px; }}
QFrame#imageBox:hover {{ border-color: {MUTED}; }}
QFrame#imageBox[filled="true"] {{ border-style: solid; border-color: {BORDER}; background: #0b0d11; }}
QFrame#thumb {{ background: #0b0d11; border: 1px solid {BORDER}; border-radius: {RADIUS_CONTROL}px; }}
QFrame#viewer {{ background: #08090c; border: none; }}

/* ---- tabs ---- */
QTabWidget::pane {{ border: none; border-top: 1px solid {BORDER}; }}
QTabWidget::tab-bar {{ left: {PAGE_MARGIN - 2}px; }}
QTabBar {{ background: transparent; }}
QTabBar::tab {{
    background: transparent; color: {MUTED}; border: none; border-bottom: 2px solid transparent;
    padding: 8px 2px; margin-right: 20px;
}}
QTabBar::tab:hover {{ color: {TEXT_2}; }}
QTabBar::tab:selected {{ color: {TEXT}; border-bottom-color: {ACCENT}; }}
QTabBar#mainTabBar::tab {{ font-weight: 600; padding: 12px 2px 10px 2px; margin-right: {XL}px; }}
QTabBar#years::tab {{ font-size: {TITLE}pt; font-weight: 600; padding: 4px 2px 6px 2px; }}
QTabBar#months::tab {{
    border: none; border-radius: {RADIUS_CONTROL}px; padding: 5px 12px; margin-right: 2px;
}}
QTabBar#months::tab:hover {{ background: {SURFACE}; color: {TEXT_2}; }}
QTabBar#months::tab:selected {{ background: {SURFACE_3}; color: {TEXT}; }}
QTabBar#subTabs::tab {{
    border: none; border-radius: {RADIUS_CONTROL}px; padding: 6px 16px; margin-right: 2px; font-weight: 600;
}}
QTabBar#subTabs::tab:hover {{ background: {SURFACE}; color: {TEXT_2}; }}
QTabBar#subTabs::tab:selected {{ background: {SURFACE_3}; color: {TEXT}; }}

/* ---- calendar ---- */
QLabel#dayNum {{ color: {TEXT_2}; font-weight: 600; }}
QLabel#dayNum[muted="true"] {{ color: {FAINT}; font-weight: 400; }}
QLabel#dayNum[today="true"] {{ color: {ACCENT}; }}
QLabel#dayPnl {{ font-size: {TITLE}pt; font-weight: 600; }}
QLabel#dayPnl[tone="pos"] {{ color: {WIN}; }}
QLabel#dayPnl[tone="neg"] {{ color: {LOSS}; }}
QToolButton#dayToggle {{
    background: transparent; border: none; border-radius: 4px; color: {MUTED}; padding: 0 6px; font-size: {TITLE}pt;
}}
QPushButton#nav {{ font-size: 15pt; padding: 0 0 3px 0; color: {TEXT_2}; }}  /* glyph arrows read as icons */
QPushButton#nav:hover {{ color: {TEXT}; }}
QToolButton#dayToggle:hover {{ background: {SURFACE_3}; color: {TEXT}; }}
QFrame#popRow {{ background: transparent; border-radius: {RADIUS_CONTROL}px; }}
QFrame#popRow:hover {{ background: {SURFACE_2}; }}

/* ---- lists & tables ---- */
QListWidget {{ background: transparent; border: none; padding: 0; }}
QListWidget::item {{ border-radius: {RADIUS_CONTROL}px; margin: 1px 0; }}
QListWidget::item:hover {{ background: {SURFACE_2}; }}
QListWidget#plainList::item {{ padding: 7px 10px; }}
QListWidget::item:selected {{ background: {SURFACE_3}; }}

QTreeWidget {{ background: {SURFACE}; border: 1px solid {BORDER}; border-radius: {RADIUS_CARD}px; padding: 4px; }}
QTableWidget {{ background: transparent; border: none; alternate-background-color: #171b22; gridline-color: transparent; }}
QTreeWidget::item, QTableWidget::item {{ padding: 0 8px; border: none; }}
QTreeWidget::item {{ min-height: 30px; border-radius: 4px; }}
QTreeWidget::item:hover, QTableWidget::item:hover {{ background: {SURFACE_2}; }}
QTreeWidget::item:selected, QTableWidget::item:selected {{ background: {SURFACE_3}; color: {TEXT}; }}
QHeaderView {{ background: transparent; }}
QHeaderView::section {{
    background: transparent; color: {MUTED}; font-size: {CAPTION}pt; font-weight: 600;
    border: none; border-bottom: 1px solid {BORDER}; padding: 8px;
}}
QHeaderView::section:hover {{ color: {TEXT_2}; }}

/* ---- chrome ---- */
QScrollArea {{ border: none; background: transparent; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: #262c36; border-radius: 3px; min-height: 32px; margin: 0 1px; }}
QScrollBar::handle:horizontal {{ background: #262c36; border-radius: 3px; min-width: 32px; margin: 1px 0; }}
QScrollBar::handle:hover {{ background: #353c48; }}
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{
    width: 0; height: 0; background: none;
}}
QSplitter::handle {{ background: transparent; }}

QMenuBar {{ background: {BG}; padding: 4px {PAGE_MARGIN - 10}px 0 {PAGE_MARGIN - 10}px; }}
QMenuBar::item {{ background: transparent; color: {TEXT_2}; padding: 4px 10px; border-radius: 4px; }}
QMenuBar::item:selected {{ background: {SURFACE_2}; color: {TEXT}; }}
QMenu {{ background: {SURFACE_2}; border: 1px solid {BORDER_STRONG}; padding: 4px; }}
QMenu::item {{ padding: 6px 28px 6px 12px; border-radius: 4px; color: {TEXT_2}; }}
QMenu::item:selected {{ background: {SURFACE_3}; color: {TEXT}; }}
QMenu::separator {{ height: 1px; background: {BORDER}; margin: 4px 8px; }}
QStatusBar {{ color: {MUTED}; }}

QCalendarWidget QWidget#qt_calendar_navigationbar {{ background: {SURFACE_2}; }}
QCalendarWidget QToolButton {{
    background: transparent; border: none; color: {TEXT}; padding: 4px 8px; border-radius: 4px; font-weight: 600;
}}
QCalendarWidget QToolButton:hover {{ background: {SURFACE_3}; }}
QCalendarWidget QAbstractItemView {{
    background: {SURFACE}; color: {TEXT}; selection-background-color: {ACCENT}; selection-color: white;
}}
"""


class _PolishFilter(QObject):
    """Applies the shared control heights, cursors and combo delegates app-wide."""

    def eventFilter(self, obj, event):
        # The mouse wheel scrolls the page; it only changes a dropdown or date box you've clicked into.
        # (Otherwise scrolling past e.g. the Time of day filter silently changed it.)
        if event.type() == QEvent.Wheel and isinstance(obj, (QComboBox, QAbstractSpinBox)) and not obj.hasFocus():
            area = obj.parentWidget()
            while area is not None and not isinstance(area, QAbstractScrollArea):
                area = area.parentWidget()
            if area is not None:
                QCoreApplication.sendEvent(area.verticalScrollBar(), event)
            return True
        if event.type() == QEvent.Polish:
            if isinstance(obj, (QComboBox, QAbstractSpinBox)):
                obj.setFocusPolicy(Qt.StrongFocus)  # not WheelFocus, so a passing scroll doesn't grab it
            if isinstance(obj, QAbstractButton):
                obj.setCursor(Qt.PointingHandCursor)
                if isinstance(obj, QPushButton) and obj.objectName() != "link":
                    obj.setFixedHeight(TAG_H if obj.objectName() == "tag" else CONTROL_H)
            elif isinstance(obj, QComboBox):
                obj.setFixedHeight(CONTROL_H)
                obj.setCursor(Qt.PointingHandCursor)
                if not obj.property("_tj_delegate"):
                    obj.setItemDelegate(QStyledItemDelegate(obj))
                    obj.setProperty("_tj_delegate", True)
            elif isinstance(obj, QDateEdit):
                obj.setFixedHeight(CONTROL_H)
            elif isinstance(obj, QLineEdit) and not isinstance(obj.parent(), (QAbstractSpinBox, QComboBox)):
                obj.setFixedHeight(CONTROL_H)
            elif isinstance(obj, QTabBar):
                obj.setCursor(Qt.PointingHandCursor)
        return False


def apply_theme(app):
    app.setStyle("Fusion")
    pal = QPalette()
    for role, colour in [
        (QPalette.Window, BG), (QPalette.WindowText, TEXT), (QPalette.Base, SURFACE_2),
        (QPalette.AlternateBase, SURFACE), (QPalette.Text, TEXT), (QPalette.Button, SURFACE_2),
        (QPalette.ButtonText, TEXT), (QPalette.Highlight, ACCENT), (QPalette.HighlightedText, "#ffffff"),
        (QPalette.ToolTipBase, SURFACE_3), (QPalette.ToolTipText, TEXT), (QPalette.PlaceholderText, FAINT),
        (QPalette.Link, ACCENT), (QPalette.Mid, BORDER), (QPalette.Dark, BG), (QPalette.Shadow, "#000000"),
    ]:
        pal.setColor(role, QColor(colour))
    for role in (QPalette.Text, QPalette.ButtonText, QPalette.WindowText):
        pal.setColor(QPalette.Disabled, role, QColor(FAINT))
    app.setPalette(pal)
    app.setStyleSheet(build_qss(_make_assets()))
    app._tj_polish = _PolishFilter(app)
    app.installEventFilter(app._tj_polish)


def make_icon() -> QIcon:
    icon = QIcon()
    for size in (16, 32, 48, 64, 128, 256):
        pix = QPixmap(size, size)
        pix.fill(Qt.transparent)
        p = QPainter(pix)
        p.setRenderHint(QPainter.Antialiasing)
        s = size / 64
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(ACCENT))
        p.drawRoundedRect(QRectF(2 * s, 2 * s, 60 * s, 60 * s), 14 * s, 14 * s)
        path = QPainterPath(QPointF(12 * s, 44 * s))
        for x, y in [(24, 32), (33, 38), (51, 18)]:
            path.lineTo(QPointF(x * s, y * s))
        p.setPen(QPen(QColor("white"), max(1.5, 6 * s), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.setBrush(Qt.NoBrush)
        p.drawPath(path)
        p.end()
        icon.addPixmap(pix)
    return icon
