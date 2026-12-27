"""Shared machinery for the design-lab looks (style_lab_a.py, style_lab_b.py, style_lab_c.py).

A lab look is a design-token sheet: plain constants for colour, type, spacing, radius, shadow and motion, plus a
few component "recipes" (how cards, chosen buttons, fields and P/L are drawn). It ends with install(globals()),
which adds everything a screen expects from style.py (apply_theme, asset, make_icon, app_font, caps support) and
the lab painters (cards, the equity curve, stars). Nothing here changes what the journal does: only how it looks.
"""
from __future__ import annotations

import re
import tempfile
from datetime import date
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QEvent, QObject, QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import (
    QColor, QFont, QFontMetricsF, QIcon, QLinearGradient, QPainter, QPainterPath, QPalette, QPen, QPixmap,
)
from PySide6.QtWidgets import (
    QAbstractButton, QAbstractScrollArea, QAbstractSpinBox, QComboBox, QDateEdit, QHeaderView, QLabel, QLineEdit,
    QProxyStyle, QPushButton, QStyle, QStyledItemDelegate, QStyleFactory, QTabBar,
)

# ---- label case -------------------------------------------------------------------------------------------------

_UNIT = re.compile(r"\d+(\.\d+)?[a-zA-Z]{1,3}")  # 15m, 4h, 1H, 0.5R


def lab_caps(text: str) -> str:
    """Capitals for labels, except units and mixed-case names: "15m CHoCH" stays readable (not "15M CHOCH")."""
    def up(m):
        word = m.group()
        core = word.strip("()[]{},.:;·")
        if _UNIT.fullmatch(core):
            return word
        if any(c.isupper() for c in core[1:]) and any(c.islower() for c in core):
            return word  # CHoCH and other names with their own capitals
        return word.upper()
    return re.sub(r"\S+", up, text)


# ---- the stylesheet -------------------------------------------------------------------------------------------


def _choice_rules(t, sel: str) -> str:
    """Normal / hover / pressed / chosen for the look's selectable buttons (CHOICE_STYLE)."""
    checked_sel = sel.replace(",", ":checked,") + ":checked"
    hover_sel = sel.replace(",", ":hover,") + ":hover"
    press_sel = sel.replace(",", ":pressed,") + ":pressed"
    st = t["CHOICE_STYLE"]
    if st == "underline":  # a keycap: the chosen one gets the signal colour as a bar along its bottom edge
        return f"""
{sel} {{ background: {t['SURFACE_2']}; border: 1px solid {t['BORDER']}; border-bottom: 2px solid {t['BORDER']};
    color: {t['TEXT_2']}; font-weight: 400; }}
{hover_sel} {{ border-color: {t['BORDER_STRONG']}; border-bottom-color: {t['BORDER_STRONG']}; color: {t['TEXT']}; }}
{press_sel} {{ background: {t['PRESS']}; }}
{checked_sel} {{ background: {t['SURFACE_3']}; border-color: {t['BORDER_STRONG']}; border-bottom-color: {t['ACCENT']};
    color: {t['TEXT']}; }}
"""
    if st == "outline":  # tailored: a fine edge, the chosen one outlined in the accent over a faint tint
        return f"""
{sel} {{ background: transparent; border: 1px solid {t['BORDER']}; color: {t['TEXT_2']}; font-weight: 400; }}
{hover_sel} {{ border-color: {t['BORDER_STRONG']}; color: {t['TEXT']}; }}
{press_sel} {{ background: {t['PRESS']}; }}
{checked_sel} {{ background: {t['ACCENT_TINT']}; border-color: {t['ACCENT']}; color: {t['TEXT']}; }}
"""
    # invert: the chosen one is solid ink with paper text
    return f"""
{sel} {{ background: {t['FIELD_BG']}; border: 1px solid {t['BORDER']}; color: {t['TEXT_2']}; font-weight: 400; }}
{hover_sel} {{ background: {t['SURFACE_3']}; border-color: {t['BORDER_STRONG']}; color: {t['TEXT']}; }}
{press_sel} {{ background: {t['PRESS']}; }}
{checked_sel} {{ background: {t['ACCENT']}; border-color: {t['ACCENT']}; color: {t['INV_TEXT']}; }}
"""


def _result_rules(t) -> str:
    """Win / Loss / Breakeven buttons on the trade form: chosen = the result's own colour."""
    st = t["CHOICE_STYLE"]
    base = f"""
QPushButton#win, QPushButton#loss, QPushButton#be {{ color: {t['MUTED']}; min-width: 52px; font-size: {t['BODY']}pt;
    font-weight: 400; }}
QPushButton#win:checked, QPushButton#loss:checked, QPushButton#be:checked {{ font-weight: {t['W_STRONG']}; }}
QPushButton#be {{ padding: 0 8px; min-width: 66px; }}
QPushButton#win:hover, QPushButton#loss:hover, QPushButton#be:hover {{ color: {t['TEXT']}; }}
QPushButton#be:checked {{ background: {t['SURFACE_3']}; border-color: {t['BORDER_STRONG']}; color: {t['TEXT']}; }}
"""
    if st == "underline":
        return base + f"""
QPushButton#win:checked {{ background: {t['WIN_TINT']}; border-color: {t['WIN_EDGE']}; border-bottom-color: {t['WIN']};
    color: {t['WIN']}; }}
QPushButton#loss:checked {{ background: {t['LOSS_TINT']}; border-color: {t['LOSS_EDGE']}; border-bottom-color: {t['LOSS']};
    color: {t['LOSS']}; }}
QPushButton#be:checked {{ border-bottom-color: {t['TEXT_2']}; }}
"""
    return base + f"""
QPushButton#win:checked {{ background: {t['WIN_TINT']}; border-color: {t['WIN_EDGE']}; color: {t['WIN']}; }}
QPushButton#loss:checked {{ background: {t['LOSS_TINT']}; border-color: {t['LOSS_EDGE']}; color: {t['LOSS']}; }}
"""


def _field_rules(t, a) -> str:
    st, rc = t["FIELD_STYLE"], t["RADIUS_CONTROL"]
    fields = "QLineEdit, QPlainTextEdit, QComboBox, QDateEdit"
    if st == "underline":  # tailored forms: a single line under each answer, a quiet box only for long text
        box = f"""
{fields} {{ background: transparent; border: none; border-bottom: 1px solid {t['BORDER_STRONG']}; border-radius: 0;
    padding: 0 2px; selection-background-color: {t['SELECTION_BG']}; selection-color: {t['TEXT']}; }}
QPlainTextEdit {{ background: {t['FIELD_BG']}; border: 1px solid {t['BORDER']}; border-radius: {rc}px; padding: 10px 12px; }}
QLineEdit:hover, QComboBox:hover, QDateEdit:hover {{ border-bottom-color: {t['MUTED']}; }}
QPlainTextEdit:hover {{ border-color: {t['BORDER_STRONG']}; }}
QLineEdit:focus, QComboBox:focus, QDateEdit:focus, QComboBox:on {{ border-bottom-color: {t['ACCENT']}; }}
QPlainTextEdit:focus {{ border-color: {t['ACCENT']}; }}
QLineEdit[readOnly="true"] {{ background: transparent; border-bottom: 1px dotted {t['BORDER_STRONG']}; color: {t['TEXT']};
    font-weight: {t['W_STRONG']}; }}
QLineEdit[readOnly="true"]:hover {{ border-bottom-color: {t['BORDER_STRONG']}; }}
QLineEdit[overridden="true"] {{ border-bottom: 1px solid {t['WARN']}; background: {t['WARN_TINT']}; }}
QLineEdit[autofilled="true"] {{ border-bottom: 1px solid {t['MUTED']}; background: {t['SURFACE_2']}; }}
QLineEdit[unread="true"] {{ border-bottom: 1px solid {t['WARN']}; }}
"""
    else:
        hover = t["BORDER_STRONG"] if st == "well" else t["MUTED"]
        box = f"""
{fields} {{ background: {t['FIELD_BG']}; border: 1px solid {t['FIELD_BORDER']}; border-radius: {rc}px;
    padding: 0 10px; selection-background-color: {t['SELECTION_BG']}; selection-color: {t['TEXT']}; }}
QPlainTextEdit {{ padding: 8px 10px; }}
QLineEdit:hover, QPlainTextEdit:hover, QComboBox:hover, QDateEdit:hover {{ border-color: {hover}; }}
QLineEdit:focus, QPlainTextEdit:focus, QComboBox:focus, QDateEdit:focus, QComboBox:on {{ border-color: {t['FOCUS']}; }}
QLineEdit[readOnly="true"] {{ background: {t['READONLY_BG']}; border-color: {t['BORDER']}; color: {t['TEXT']};
    font-weight: {t['W_STRONG']}; }}
QLineEdit[readOnly="true"]:hover {{ border-color: {t['BORDER']}; }}
QLineEdit[overridden="true"] {{ border-color: {t['WARN']}; background: {t['WARN_TINT']}; }}
QLineEdit[autofilled="true"] {{ border-color: {t['MUTED']}; background: {t['SURFACE_3']}; }}
QLineEdit[unread="true"] {{ border-color: {t['WARN']}; }}
"""
    return box + f"""
QLineEdit:disabled, QComboBox:disabled {{ color: {t['FAINT']}; }}
QAbstractSpinBox QLineEdit, QComboBox QLineEdit {{ background: transparent; border: none; padding: 0; margin: 0; }}
QComboBox {{ padding-right: 28px; }}
QComboBox::drop-down, QDateEdit::drop-down {{
    subcontrol-origin: padding; subcontrol-position: center right; width: 28px; border: none; background: transparent;
}}
QComboBox::down-arrow, QDateEdit::down-arrow {{ image: url("{a['chevron']}"); width: 12px; height: 12px; }}
QComboBox QAbstractItemView {{
    background: {t['MENU_BG']}; border: 1px solid {t['BORDER_STRONG']}; padding: 4px;
    selection-background-color: {t['SURFACE_3']}; selection-color: {t['TEXT']};
}}
QComboBox QAbstractItemView::item {{ min-height: 30px; padding: 0 8px; border-radius: {max(rc - 1, 0)}px; }}
QComboBox QAbstractItemView::item:hover {{ background: {t['SURFACE_3']}; }}
"""


def _pnl_rules(t) -> str:
    rt = t["RADIUS_TAG"]
    if t["PNL_STYLE"] == "tag":
        return f"""
QLabel#pnlPos, QLabel#pnlNeg, QLabel#pnlOpen {{ font-weight: {t['W_NUM']}; border-radius: {rt}px;
    padding: 2px 7px; max-height: {round(t['BODY'] * 2.6)}px; }}
QLabel#pnlPos {{ color: {t['WIN']}; background: {t['WIN_TINT']}; }}
QLabel#pnlNeg {{ color: {t['LOSS']}; background: {t['LOSS_TINT']}; }}
QLabel#pnlPos, QLabel#pnlNeg {{ font-family: "{t['FONT_NUM']}"; }}
QLabel#pnlOpen {{ color: {t['TEXT_2']}; background: {t['SURFACE_2']}; }}
"""
    return f"""
QLabel#pnlPos, QLabel#pnlNeg {{ font-family: "{t['FONT_NUM']}"; font-weight: {t['W_NUM']}; }}
QLabel#pnlPos {{ color: {t['WIN']}; }}
QLabel#pnlNeg {{ color: {t['LOSS']}; }}
QLabel#pnlOpen {{ color: {t['TEXT_2']}; font-weight: {t['W_NUM']}; }}
"""


def _month_rules(t) -> str:
    rc = t["RADIUS_CONTROL"]
    if t["MONTH_STYLE"] == "pill":
        return f"""
QTabBar#months::tab, QTabBar#subTabs::tab {{ border: none; border-radius: {rc}px; padding: 5px 12px; margin-right: 2px; }}
QTabBar#subTabs::tab {{ padding: 6px 16px; font-weight: {t['W_STRONG']}; }}
QTabBar#months::tab:hover, QTabBar#subTabs::tab:hover {{ background: {t['SURFACE_3']}; color: {t['TEXT_2']}; }}
QTabBar#months::tab:selected, QTabBar#subTabs::tab:selected {{ background: {t['ACCENT']}; color: {t['INV_TEXT']}; }}
"""
    line = t["TAB_LINE"]
    return f"""
QTabBar#months::tab, QTabBar#subTabs::tab {{ border: none; border-bottom: {t['TAB_LINE_W']}px solid transparent;
    border-radius: 0; padding: 6px 2px; margin-right: {t['L'] + 2}px; }}
QTabBar#months::tab:hover, QTabBar#subTabs::tab:hover {{ color: {t['TEXT_2']}; }}
QTabBar#months::tab:selected, QTabBar#subTabs::tab:selected {{ color: {t['TEXT']}; border-bottom-color: {line}; }}
"""


def build_qss(t: dict, a: dict) -> str:
    F, FN, FD, FL = t["FONT"], t["FONT_NUM"], t["FONT_DISPLAY"], t["FONT_LABEL"]
    rc, rt = t["RADIUS_CONTROL"], t["RADIUS_TAG"]
    tag_sel = "QPushButton#tag"
    choice = _choice_rules(t, "QPushButton#choice, QPushButton#rate, QPushButton#tag")
    return f"""
* {{ font-family: "{F}"; font-size: {t['BODY']}pt; color: {t['TEXT']}; outline: 0; }}
QMainWindow, QDialog, QWidget#page {{ background: {t['BG']}; }}
QToolTip {{ background: {t['TOOLTIP_BG']}; color: {t['TOOLTIP_TEXT']}; border: 1px solid {t['TOOLTIP_BORDER']};
    padding: 5px 9px; }}

/* ---- text ---- */
QLabel {{ background: transparent; }}
QLabel#h1 {{ font-family: "{FD}"; font-size: {t['DISPLAY']}pt; font-weight: {t['W_DISPLAY']}; }}
QLabel#h2 {{ font-family: "{t['FONT_H2']}"; font-size: {t['TITLE']}pt; font-weight: {t['W_H2']}; }}
QLabel#muted {{ color: {t['MUTED']}; }}
QLabel#caption {{ color: {t['MUTED']}; font-size: {t['CAPTION']}pt; }}
QLabel#section, QLabel#fieldLabel {{ font-family: "{FL}"; color: {t['LABEL_COLOUR']}; font-size: {t['LABEL']}pt;
    font-weight: {t['W_LABEL']}; }}
QLabel#rowTitle {{ font-weight: {t['W_STRONG']}; }}
QLabel#notes {{ color: {t['TEXT_2']}; }}
QLabel#stars {{ color: {t['STAR']}; }}
{_pnl_rules(t)}
QLabel#empty {{ color: {t['MUTED']}; padding: 48px; }}
QLabel#listEmpty {{ color: {t['MUTED']}; padding: 28px 16px; }}
QLabel#statValue {{ font-family: "{t['FONT_STAT']}"; font-size: {t['STAT']}pt; font-weight: {t['W_STAT']}; }}
QLabel#statValue[tone="pos"] {{ color: {t['WIN']}; }}
QLabel#statValue[tone="neg"] {{ color: {t['LOSS']}; }}

QLabel#chip, QLabel#pillWin, QLabel#pillLoss {{
    font-size: {t['CAPTION']}pt; border-radius: {rt}px; padding: 2px 8px; border: 1px solid {t['CHIP_BORDER']};
    background: {t['CHIP_BG']}; color: {t['TEXT_2']};
}}
QLabel#chip[mistake="true"] {{ color: {t['WARN']}; background: {t['WARN_TINT']}; border-color: {t['WARN_EDGE']}; }}
QLabel#chip[other="true"] {{ border-style: dashed; border-color: {t['BORDER_STRONG']}; }}
QLabel#chip[strategy="true"] {{ color: {t['TEXT']}; background: {t['SURFACE_3']}; border-color: {t['BORDER_STRONG']};
    font-weight: {t['W_STRONG']}; }}
QLabel#pillWin {{ color: {t['WIN']}; background: {t['WIN_TINT']}; border-color: {t['WIN_EDGE']}; font-weight: {t['W_STRONG']}; }}
QLabel#pillLoss {{ color: {t['LOSS']}; background: {t['LOSS_TINT']}; border-color: {t['LOSS_EDGE']};
    font-weight: {t['W_STRONG']}; }}

/* ---- inputs ---- */
{_field_rules(t, a)}
QCheckBox {{ spacing: 8px; color: {t['TEXT_2']}; }}
QCheckBox:hover {{ color: {t['TEXT']}; }}
QCheckBox::indicator {{
    width: 15px; height: 15px; border-radius: {min(rc, 4)}px; border: 1px solid {t['BORDER_STRONG']};
    background: {t['FIELD_BG']};
}}
QCheckBox::indicator:hover {{ border-color: {t['MUTED']}; }}
QCheckBox::indicator:checked {{ background: {t['CHECK_BG']}; border-color: {t['CHECK_BG']}; image: url("{a['check']}"); }}
QCheckBox:disabled {{ color: {t['FAINT']}; }}
QCheckBox::indicator:disabled, QCheckBox::indicator:checked:disabled {{
    background: {t['SURFACE']}; border-color: {t['BORDER']}; image: none;
}}
QCheckBox#inline {{ font-size: {t['CAPTION']}pt; color: {t['MUTED']}; spacing: 6px; }}
QCheckBox#inline:hover {{ color: {t['TEXT_2']}; }}
QCheckBox#inline::indicator {{ width: 12px; height: 12px; border-radius: {min(rc, 3)}px; }}

/* ---- buttons ---- */
QPushButton {{
    background: {t['BUTTON_BG']}; border: 1px solid {t['BUTTON_BORDER']}; border-radius: {rc}px;
    padding: 0 {t['BUTTON_PAD']}px; color: {t['BUTTON_TEXT']}; font-weight: {t['W_BUTTON']}; font-size: {t['BUTTON_SIZE']}pt;
}}
QPushButton:hover {{ background: {t['BUTTON_HOVER']}; border-color: {t['BUTTON_HOVER_BORDER']}; color: {t['TEXT']}; }}
QPushButton:pressed {{ background: {t['PRESS']}; border-color: {t['BUTTON_HOVER_BORDER']}; color: {t['TEXT_2']}; }}
QPushButton:disabled {{ background: {t['DISABLED_BG']}; border-color: {t['BORDER']}; color: {t['FAINT']}; }}

QPushButton#primary {{ background: {t['PRIMARY_BG']}; border-color: {t['PRIMARY_BG']}; color: {t['PRIMARY_TEXT']}; }}
QPushButton#primary:hover {{ background: {t['PRIMARY_HOVER']}; border-color: {t['PRIMARY_HOVER']}; }}
QPushButton#primary:pressed {{ background: {t['PRIMARY_PRESS']}; border-color: {t['PRIMARY_PRESS']}; }}
QPushButton#primary:disabled {{ background: {t['DISABLED_BG']}; border-color: {t['BORDER']}; color: {t['FAINT']}; }}

QPushButton#danger {{ color: {t['LOSS']}; }}
QPushButton#danger:hover {{ background: {t['LOSS_TINT']}; border-color: {t['LOSS_EDGE']}; color: {t['LOSS']}; }}
QPushButton#danger:pressed {{ background: {t['PRESS']}; }}
QPushButton#danger:disabled {{ color: {t['FAINT']}; background: {t['DISABLED_BG']}; border-color: {t['BORDER']}; }}

QPushButton#link {{
    background: transparent; border: none; padding: 0; color: {t['LINK']}; text-align: left; font-weight: 400;
    font-size: {t['BODY']}pt; text-decoration: {t['LINK_DECORATION']};
}}
QPushButton#link:hover {{ color: {t['LINK_HOVER']}; text-decoration: underline; }}
QPushButton#link:pressed {{ color: {t['MUTED']}; }}
QPushButton#link:disabled {{ background: transparent; border: none; color: {t['FAINT']}; text-decoration: none; }}

{choice}
{tag_sel} {{ padding: 0 12px; font-size: {t['BODY']}pt; border-radius: {rt}px; }}
QPushButton#choice {{ min-width: 72px; font-size: {t['BODY']}pt; }}
QPushButton#rate {{ min-width: 40px; padding: 0 4px; font-size: {t['BODY']}pt; }}
{tag_sel}[mistake="true"]:checked {{ background: {t['WARN_TINT']}; border-color: {t['WARN']}; color: {t['WARN']}; }}

QPushButton#flag {{ color: {t['TEXT_2']}; }}
QPushButton#flag:checked {{ background: {t['WARN_TINT']}; border-color: {t['WARN_EDGE']}; color: {t['WARN']}; }}
QPushButton#flag:checked:hover {{ border-color: {t['WARN']}; }}
QLabel#flagMark {{ color: {t['WARN']}; font-weight: {t['W_STRONG']}; }}
QLabel#chip[review="true"] {{ color: {t['WARN']}; background: {t['WARN_TINT']}; border-color: {t['WARN_EDGE']};
    font-weight: {t['W_STRONG']}; }}

{_result_rules(t)}
QToolButton#star {{ background: transparent; border: none; color: {t['STAR_OFF']}; font-size: {t['DISPLAY']}pt; padding: 0 2px; }}
QToolButton#star[on="true"] {{ color: {t['STAR']}; }}

QToolButton#imgTab {{
    background: {t['BUTTON_BG']}; border: 1px solid {t['BORDER']}; border-radius: {rc}px;
    padding: 4px 10px; color: {t['TEXT_2']}; font-size: {t['CAPTION']}pt; font-weight: {t['W_STRONG']};
}}
QToolButton#imgTab:hover {{ border-color: {t['BORDER_STRONG']}; color: {t['TEXT']}; }}
QToolButton#imgTab:checked {{ background: {t['SURFACE_3']}; border-color: {t['ACCENT']}; color: {t['TEXT']}; }}

QLabel#overrideMark {{ color: {t['WARN']}; font-size: {t['CAPTION']}pt; font-weight: {t['W_STRONG']}; }}
QLabel#fieldFlag {{ color: {t['TEXT_2']}; font-size: {t['CAPTION']}pt; font-weight: {t['W_STRONG']}; }}
QLabel#orderNum[tone="pos"] {{ color: {t['WIN']}; }}
QLabel#orderNum[tone="neg"] {{ color: {t['LOSS']}; }}
QLabel#reportNote {{
    color: {t['WARN']}; background: {t['WARN_TINT']}; border: 1px solid {t['WARN_EDGE']};
    border-radius: {rc}px; padding: 6px 10px;
}}
QLabel#focus {{ font-family: "{t['FONT_H2']}"; font-size: {t['TITLE']}pt; font-weight: {t['W_H2']}; }}

/* ---- images ---- */
QFrame#imageBox {{ background: {t['IMAGE_BG']}; border: 1px dashed {t['BORDER_STRONG']}; border-radius: {rc}px; }}
QFrame#imageBox:hover {{ border-color: {t['MUTED']}; }}
QFrame#imageBox[filled="true"] {{ border-style: solid; border-color: {t['IMAGE_EDGE']}; background: {t['IMAGE_BG']}; }}
QFrame#thumb {{ background: {t['IMAGE_BG']}; border: 1px solid {t['IMAGE_EDGE']}; border-radius: {rc}px; }}
QFrame#viewer {{ background: {t['VIEWER_BG']}; border: none; }}

/* ---- tabs ---- */
QTabWidget::pane {{ border: none; border-top: 1px solid {t['BORDER']}; }}
QTabWidget::tab-bar {{ left: {t['PAGE_MARGIN'] - 2}px; }}
QTabBar {{ background: transparent; }}
QTabBar::tab {{
    background: transparent; color: {t['MUTED']}; border: none; border-bottom: {t['TAB_LINE_W']}px solid transparent;
    padding: 8px 2px; margin-right: 20px;
}}
QTabBar::tab:hover {{ color: {t['TEXT_2']}; }}
QTabBar::tab:selected {{ color: {t['TEXT']}; border-bottom-color: {t['TAB_LINE']}; }}
QTabBar#mainTabBar::tab {{ font-family: "{t['FONT_TAB']}"; font-size: {t['TAB_SIZE']}pt; font-weight: {t['W_TAB']};
    padding: 13px 2px 11px 2px; margin-right: {t['XL'] + 4}px; }}
QTabBar#years::tab {{ font-family: "{t['FONT_H2']}"; font-size: {t['TITLE'] + 1}pt; font-weight: {t['W_H2']};
    padding: 4px 2px 6px 2px; }}
{_month_rules(t)}

/* ---- calendar ---- */
QLabel#dayNum {{ color: {t['TEXT_2']}; font-family: "{t['FONT_NUM']}"; font-weight: {t['W_STRONG']}; }}
QLabel#dayNum[muted="true"] {{ color: {t['FAINT']}; font-weight: 400; }}
QLabel#dayNum[today="true"] {{ color: {t['TODAY']}; text-decoration: underline; }}
QLabel#dayPnl {{ font-family: "{t['FONT_DAY']}"; font-size: {t['DAY_SIZE']}pt; font-weight: {t['W_DAY']}; }}
QLabel#dayPnl[tone="pos"] {{ color: {t['WIN']}; }}
QLabel#dayPnl[tone="neg"] {{ color: {t['LOSS']}; }}
QToolButton#dayToggle {{
    background: transparent; border: none; border-radius: {rc}px; color: {t['MUTED']}; padding: 0 6px;
}}
QToolButton#dayToggle:hover {{ background: {t['SURFACE_3']}; color: {t['TEXT']}; }}
QPushButton#nav {{ padding: 0; }}
QFrame#popRow {{ background: transparent; border-radius: {rc}px; }}
QFrame#popRow:hover {{ background: {t['SURFACE_3']}; }}

/* ---- lists & tables ---- */
QListWidget {{ background: transparent; border: none; padding: 0; }}
QListWidget::item {{ border: none; border-bottom: 1px solid {t['ROW_RULE']}; border-radius: 0; margin: 0; }}
QListWidget::item:hover {{ background: {t['ROW_HOVER']}; }}
QListWidget#plainList::item {{ padding: 7px 10px; }}
QListWidget::item:selected {{ background: {t['ROW_SELECTED']}; border-left: {t['LIST_MARK_W']}px solid {t['LIST_MARK']}; }}

QTreeWidget {{
    background: {t['TABLE_BG']}; border: 1px solid {t['TABLE_EDGE']}; border-radius: {t['RADIUS_CARD']}px; padding: 4px;
}}
QTableWidget {{ background: transparent; border: none; alternate-background-color: transparent;
    gridline-color: transparent; }}
QTreeWidget::item, QTableWidget::item {{ padding: 0 8px; border: none; border-bottom: 1px solid {t['ROW_RULE']}; }}
QTreeWidget::item {{ min-height: 30px; border-radius: 0; }}
QTreeWidget::item:hover, QTableWidget::item:hover {{ background: {t['ROW_HOVER']}; }}
QTreeWidget::item:selected, QTableWidget::item:selected {{ background: {t['ROW_SELECTED']}; color: {t['TEXT']}; }}
QHeaderView {{ background: transparent; }}
QHeaderView::section {{
    background: transparent; color: {t['MUTED']}; font-family: "{FL}"; font-size: {t['HEADER_SIZE']}pt;
    font-weight: {t['W_LABEL']}; border: none; border-bottom: 1px solid {t['BORDER_STRONG']}; padding: 8px;
}}
QHeaderView::section:hover {{ color: {t['TEXT_2']}; }}

/* ---- chrome ---- */
QScrollArea {{ border: none; background: transparent; }}
QScrollBar:vertical {{ background: transparent; width: 9px; margin: 2px; }}
QScrollBar:horizontal {{ background: transparent; height: 9px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {t['SCROLL_HANDLE']}; border-radius: {min(rc, 3)}px; min-height: 32px; margin: 0 1px; }}
QScrollBar::handle:horizontal {{ background: {t['SCROLL_HANDLE']}; border-radius: {min(rc, 3)}px; min-width: 32px; margin: 1px 0; }}
QScrollBar::handle:hover {{ background: {t['SCROLL_HOVER']}; }}
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{
    width: 0; height: 0; background: none;
}}
QSplitter::handle {{ background: transparent; }}

QMenuBar {{ background: {t['BG']}; padding: 4px {t['PAGE_MARGIN'] - 10}px 0 {t['PAGE_MARGIN'] - 10}px;
    font-size: {t['CAPTION'] + 0.5}pt; }}
QMenuBar::item {{ background: transparent; color: {t['MUTED']}; padding: 4px 10px; border-radius: {rc}px; }}
QMenuBar::item:selected {{ background: {t['SURFACE_2']}; color: {t['TEXT']}; }}
QMenu {{ background: {t['MENU_BG']}; border: 1px solid {t['BORDER_STRONG']}; padding: 4px; }}
QMenu::item {{ padding: 6px 28px 6px 12px; border-radius: {max(rc - 1, 0)}px; color: {t['TEXT_2']}; }}
QMenu::item:selected {{ background: {t['SURFACE_3']}; color: {t['TEXT']}; }}
QMenu::separator {{ height: 1px; background: {t['BORDER']}; margin: 4px 8px; }}
QStatusBar {{ color: {t['MUTED']}; font-size: {t['CAPTION']}pt; }}

QCalendarWidget QWidget#qt_calendar_navigationbar {{ background: {t['MENU_BG']}; }}
QCalendarWidget QToolButton {{
    background: transparent; border: none; color: {t['TEXT']}; padding: 4px 8px; border-radius: {rc}px;
    font-weight: {t['W_STRONG']};
}}
QCalendarWidget QToolButton:hover {{ background: {t['SURFACE_3']}; }}
QCalendarWidget QAbstractItemView {{
    background: {t['MENU_BG']}; color: {t['TEXT']}; selection-background-color: {t['ACCENT']};
    selection-color: {t['INV_TEXT']};
}}
"""


# ---- icons ------------------------------------------------------------------------------------------------------


def _draw_asset(path: Path, size: int, draw):
    pix = QPixmap(size, size)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing)
    draw(p, size)
    p.end()
    pix.save(str(path), "PNG")


def _make_assets(t: dict, folder: Path) -> dict[str, str]:
    stroke = t["ICON_STROKE"]

    def pen(colour, s, k=1.0):
        return QPen(QColor(colour), s * stroke * k, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)

    def poly(points):
        def draw(p, s, colour, k=1.0):
            p.setPen(pen(colour, s, k))
            path = QPainterPath(QPointF(s * points[0][0], s * points[0][1]))
            for x, y in points[1:]:
                path.lineTo(QPointF(s * x, s * y))
            p.drawPath(path)
        return draw

    chevron = poly([(0.28, 0.40), (0.5, 0.60), (0.72, 0.40)])
    chevron_up = poly([(0.28, 0.60), (0.5, 0.40), (0.72, 0.60)])
    left = poly([(0.58, 0.28), (0.40, 0.5), (0.58, 0.72)])
    right = poly([(0.42, 0.28), (0.60, 0.5), (0.42, 0.72)])
    check = poly([(0.25, 0.52), (0.43, 0.69), (0.76, 0.33)])

    def plus(p, s, colour):
        p.setPen(pen(colour, s))
        p.drawLine(QPointF(s * 0.5, s * 0.3), QPointF(s * 0.5, s * 0.7))
        p.drawLine(QPointF(s * 0.3, s * 0.5), QPointF(s * 0.7, s * 0.5))

    def flag(p, s, colour):
        p.setPen(pen(colour, s, 0.8))
        p.drawLine(QPointF(s * 0.32, s * 0.2), QPointF(s * 0.32, s * 0.82))
        path = QPainterPath(QPointF(s * 0.32, s * 0.22))
        path.lineTo(QPointF(s * 0.74, s * 0.22))
        path.lineTo(QPointF(s * 0.62, s * 0.36))
        path.lineTo(QPointF(s * 0.74, s * 0.50))
        path.lineTo(QPointF(s * 0.32, s * 0.50))
        p.setBrush(QColor(colour))
        p.drawPath(path)

    jobs = {
        "chevron": lambda p, s: chevron(p, s, t["MUTED"]),
        "chevron_up": lambda p, s: chevron_up(p, s, t["TEXT_2"]),
        "check": lambda p, s: check(p, s, t["CHECK_MARK"], 1.25),
        "left": lambda p, s: left(p, s, t["TEXT_2"]),
        "right": lambda p, s: right(p, s, t["TEXT_2"]),
        "plus": lambda p, s: plus(p, s, t["TEXT_2"]),
        "flag": lambda p, s: flag(p, s, t["WARN"]),
    }
    out = {}
    for name, fn in jobs.items():
        f = folder / f"{name}.png"
        _draw_asset(f, 32, fn)
        out[name] = f.as_posix()
    return out


# ---- typography & widget polish --------------------------------------------------------------------------------


class _NoMnemonicStyle(QProxyStyle):
    """Fusion, without the always-on underlined menu letters (Alt shortcuts still work)."""

    def styleHint(self, hint, option=None, widget=None, returnData=None):
        if hint == QStyle.SH_UnderlineShortcut:
            return 0
        return super().styleHint(hint, option, widget, returnData)


def _apply_spec(f: QFont, spec) -> QFont:
    """The look's typographic touches that a stylesheet can't express: capitals, tracking, lining figures."""
    upper, spacing, tnum = spec
    if upper:
        f.setCapitalization(QFont.AllUppercase)
    if spacing:
        f.setLetterSpacing(QFont.AbsoluteSpacing, spacing)
    f.setHintingPreference(QFont.PreferVerticalHinting)  # even letter gaps (whole-pixel hinting makes "STO P")
    if tnum:
        try:
            f.setFeature(QFont.Tag("tnum"), 1)
            f.setFeature(QFont.Tag("lnum"), 1)
        except Exception:
            pass
    return f


def _ensure_font(w, spec):
    """Re-applied whenever the widget's font changes: a stylesheet refresh (e.g. a label switching between
    "auto" and "overridden") rebuilds the font from scratch and would otherwise drop the tracking."""
    f = w.font()
    g = _apply_spec(QFont(f), spec)
    if g != f:
        w.setFont(g)


COMMAND_BUTTONS = {"", "primary", "danger", "flag"}  # buttons that are actions (not your data, like a tag or symbol)
NUMBER_LABELS = {"h1", "statValue", "pnlPos", "pnlNeg", "dayPnl", "dayNum", "stars", "orderNum"}


class _LabPolish(QObject):
    """Shared control heights, cursors and combo delegates, plus the look's label typography and icon glyphs."""

    def __init__(self, t: dict, assets: dict, parent=None):
        super().__init__(parent)
        self.t, self.a = t, assets

    def _spec(self, obj, name):
        t = self.t
        if isinstance(obj, QPushButton):
            if name in COMMAND_BUTTONS and t["UPPER_BUTTONS"]:
                return (True, t["TRACK_BUTTON"], False)
        elif isinstance(obj, QTabBar):
            if name == "mainTabBar":
                return (t["UPPER_TABS"], t["TRACK_TAB"], False)
            if name in ("months", "subTabs"):
                return (t["UPPER_TABS"], t["TRACK_TAB"] * 0.6, True)
        elif isinstance(obj, QHeaderView):
            return (False, t["TRACK_HEADER"], False)
        elif isinstance(obj, QLabel):
            if name in ("section", "fieldLabel") or name == "overrideMark" and not obj.wordWrap():   # (not sentences)
                return (False, t["TRACK_LABEL"], False)
            if name in NUMBER_LABELS:  # lining, tabular figures, so amounts line up and never dip below the line
                return (False, t["TRACK_DISPLAY"] if name in ("h1", "statValue") else 0, True)
        return None

    def eventFilter(self, obj, event):
        t = self.t
        et = event.type()
        if et == QEvent.FontChange:
            spec = obj.property("_lab_font") if isinstance(obj, (QLabel, QPushButton, QTabBar, QHeaderView)) else None
            if spec:
                _ensure_font(obj, spec)
            return False
        if et == QEvent.Wheel and isinstance(obj, (QComboBox, QAbstractSpinBox)) and not obj.hasFocus():
            area = obj.parentWidget()
            while area is not None and not isinstance(area, QAbstractScrollArea):
                area = area.parentWidget()
            if area is not None:
                QCoreApplication.sendEvent(area.verticalScrollBar(), event)
            return True
        if et != QEvent.Polish:
            return False
        name = obj.objectName()
        if isinstance(obj, (QComboBox, QAbstractSpinBox)):
            obj.setFocusPolicy(Qt.StrongFocus)
        if isinstance(obj, QAbstractButton):
            obj.setCursor(Qt.PointingHandCursor)
            if isinstance(obj, QPushButton):
                if name != "link":
                    obj.setFixedHeight(t["TAG_H"] if name == "tag" else t["CONTROL_H"])
                text = obj.text()
                if text in ("‹", "›", "+") and not obj.property("_lab_glyph"):
                    obj.setProperty("_lab_glyph", True)
                    obj.setText("")
                    obj.setIcon(QIcon(self.a[{"‹": "left", "›": "right", "+": "plus"}[text]]))
        elif isinstance(obj, QComboBox):
            obj.setFixedHeight(t["CONTROL_H"])
            obj.setCursor(Qt.PointingHandCursor)
            if not obj.property("_tj_delegate"):
                obj.setItemDelegate(QStyledItemDelegate(obj))
                obj.setProperty("_tj_delegate", True)
        elif isinstance(obj, QDateEdit):
            obj.setFixedHeight(t["CONTROL_H"])
        elif isinstance(obj, QLineEdit) and not isinstance(obj.parent(), (QAbstractSpinBox, QComboBox)):
            obj.setFixedHeight(t["CONTROL_H"])
        elif isinstance(obj, QTabBar):
            obj.setCursor(Qt.PointingHandCursor)
        if isinstance(obj, QLabel) and name == "flagMark" and obj.text() == "⚑" and not obj.property("_lab_glyph"):
            obj.setProperty("_lab_glyph", True)
            obj.setText("")
            obj.setPixmap(QIcon(self.a["flag"]).pixmap(13, 13))
        if obj.property("_lab_font") is None:
            spec = self._spec(obj, name)
            if spec:
                obj.setProperty("_lab_font", list(spec))
                _ensure_font(obj, spec)
        return False


class _FollowWidth(QObject):
    """Keeps a list's rows as wide as the list. Qt lays rows out once and never narrows them, so after the
    list got narrower (e.g. a wide trade opened beside it) the right end of each row, the P/L, was cut off."""

    def __init__(self, view):
        super().__init__(view)
        self._view, self._width = view, -1
        view.viewport().installEventFilter(self)

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Resize and obj.width() != self._width:
            self._width = obj.width()
            QTimer.singleShot(0, self._view.doItemsLayout)
        return False


def follow_width(view):
    view._lab_follow_width = _FollowWidth(view)


# ---- painters ---------------------------------------------------------------------------------------------------


def _mix(a: QColor, b: QColor, k: float) -> QColor:
    out = QColor(a)
    out.setRgbF(*(x + (y - x) * k for x, y in zip(a.getRgbF()[:3], b.getRgbF()[:3])))
    return out


def _paint_card(t: dict, card):
    """Every Card (sections, stat tiles, gallery cards, calendar days) in the look's CARD_STYLE:
    panel  a flat machined panel: fill, 1 px edge, square corners, no shadow; hover lifts the edge
    rule   no box: a hairline above the section, the whole area shades softly on hover
    sheet  a paper sheet: near-white fill, fine edge, a very soft shadow that deepens a touch on hover"""
    l, top, r, b = card.SHADOW
    vis = QRectF(card.rect()).adjusted(l, top, -r, -b)
    p = QPainter(card)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    lift = card._hover
    fill, border, border_hover = card._fill, card._border, card._border_hover
    plain = fill is None or (fill == t["SURFACE"] and border == t["BORDER"])
    style, radius = t["CARD_STYLE"], t["RADIUS_CARD"]
    bar = getattr(card, "_bar", None)

    if style == "rule" and plain and not card._shadow:
        if lift:
            shade = QColor(t["PRESS"])
            shade.setAlphaF(lift)
            p.setBrush(shade)
            p.drawRect(vis)
        p.fillRect(QRectF(vis.left(), vis.top(), vis.width(), 1), QColor(t["BORDER"]))
        if bar:
            p.fillRect(QRectF(vis.left(), vis.top(), vis.width(), 2), QColor(bar))
        p.end()
        return

    if plain:
        fill, border, border_hover = t["CARD_FILL"], t["CARD_EDGE"], t["CARD_EDGE_HOVER"]
    shadow = t["POPUP_SHADOW"] if card._shadow else (t["CARD_SHADOW"] if style == "sheet" else ())
    for i, alpha in enumerate(shadow, 1):
        p.setBrush(QColor(0, 0, 0, int(alpha * (1 + 0.6 * lift))))
        p.drawRoundedRect(vis.translated(0, i * 0.7).adjusted(-i * 0.3, 0, i * 0.3, 0), radius + i * 0.4, radius + i * 0.4)
    p.setBrush(QColor(fill))
    if border:
        p.setPen(QPen(_mix(QColor(border), QColor(border_hover or border), lift), 1))
    p.drawRoundedRect(vis.adjusted(0.5, 0.5, -0.5, -0.5), radius, radius)
    if bar:  # calendar days in the Terminal look: a signal bar along the top edge
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(bar))
        p.drawRect(QRectF(vis.left() + 1, vis.top() + 1, vis.width() - 2, 2))
    p.end()


def _nice_date(iso: str, upper: bool) -> str:
    try:
        d = date.fromisoformat(iso)
    except (TypeError, ValueError):
        return iso or ""
    s = f"{d.day} {d:%b %Y}"
    return s.upper() if upper else s


def _paint_equity(t: dict, w, values: list[float], dates: tuple[str, str], money):
    """The equity curve in the look's chart style (CHART). Same data and labels as before: start, peak, low, zero,
    first and last date and the trade count; only the drawing changes."""
    c = t["CHART"]
    p = QPainter(w)
    p.setRenderHint(QPainter.Antialiasing)
    font = QFont(t["FONT_NUM"])
    font.setPointSizeF(t["CAPTION"])
    try:
        font.setFeature(QFont.Tag("tnum"), 1)
        font.setFeature(QFont.Tag("lnum"), 1)
    except Exception:
        pass
    if c.get("upper_dates"):
        font.setLetterSpacing(QFont.AbsoluteSpacing, 0.6)
    p.setFont(font)
    fm = QFontMetricsF(font)
    if len(values) < 2:
        p.setPen(QColor(t["MUTED"]))
        p.drawText(w.rect(), Qt.AlignCenter, "No trades match — log some trades or loosen the filters")
        p.end()
        return
    lo, hi = min(values), max(values)
    if hi == lo:
        hi, lo = hi + 1, lo - 1
    label_w = max(fm.horizontalAdvance(money(v)) for v in (0.0, hi, lo)) + 14
    right_axis = c.get("axis") == "right"
    left = 8 if right_axis else label_w + 4
    right = label_w + 4 if right_axis else 8
    top, bottom = 12, 30
    cw, ch = w.width() - left - right, w.height() - top - bottom
    n = len(values) - 1

    def pt(i, v):
        return QPointF(left + cw * i / n, top + ch * (hi - v) / (hi - lo))

    grid = c.get("grid")
    levels = []
    for v in (0.0, hi, lo):
        y = pt(0, v).y()
        if all(abs(y - d) >= 18 for _, d in levels):
            levels.append((v, y))
    for v, y in levels:  # a fine rule at each labelled level
        if grid and v != 0.0:
            pen = QPen(QColor(t["CHART_GRID"]), 1, Qt.DotLine if grid == "dot" else Qt.SolidLine)
            p.setPen(pen)
            p.drawLine(QPointF(left, y), QPointF(left + cw, y))
    zero_y = pt(0, 0).y()
    p.setPen(QPen(QColor(t["CHART_ZERO"]), 1, Qt.DotLine if c.get("zero") == "dot" else Qt.SolidLine))
    p.drawLine(QPointF(left, zero_y), QPointF(left + cw, zero_y))

    line = QPainterPath(pt(0, values[0]))
    for i, v in enumerate(values[1:], 1):
        line.lineTo(pt(i, v))
    colour = QColor(t["WIN"] if values[-1] >= 0 else t["LOSS"])
    if c.get("fill"):
        area = QPainterPath(line)
        area.lineTo(QPointF(left + cw, zero_y))
        area.lineTo(QPointF(left, zero_y))
        area.closeSubpath()
        if c["fill"] == "gradient":
            top_y = min(pt(0, hi).y(), zero_y)
            grad = QLinearGradient(0, top_y, 0, max(pt(0, lo).y(), zero_y))
            strong, faint = QColor(colour), QColor(colour)
            strong.setAlpha(c.get("fill_alpha", 40))
            faint.setAlpha(4)
            grad.setColorAt(0, strong)
            grad.setColorAt(1, faint)
            p.fillPath(area, grad)
        else:
            shade = QColor(colour)
            shade.setAlpha(c.get("fill_alpha", 26))
            p.fillPath(area, shade)
    p.setPen(QPen(colour, c.get("line_w", 2), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    p.drawPath(line)
    if c.get("end_dot"):
        end = pt(n, values[-1])
        p.setPen(QPen(QColor(t["BG"]), 2))
        p.setBrush(colour)
        p.drawEllipse(end, 3.5, 3.5)

    p.setPen(QColor(t["CHART_LABEL"]))
    for v, y in levels:
        x = left + cw + 10 if right_axis else 0
        align = (Qt.AlignLeft if right_axis else Qt.AlignRight) | Qt.AlignVCenter
        p.drawText(QRectF(x, y - 9, label_w - 12, 18), align, money(v))
    upper = bool(c.get("upper_dates"))
    first, last = _nice_date(dates[0], upper), _nice_date(dates[1], upper)
    count = f"{n} TRADES" if upper else f"{n} trades"
    p.drawText(QRectF(left, w.height() - 20, cw, 16), Qt.AlignLeft | Qt.AlignVCenter, first)
    p.drawText(QRectF(left, w.height() - 20, cw, 16), Qt.AlignRight | Qt.AlignVCenter, f"{last}  ·  {count}")
    p.end()


# ---- install ----------------------------------------------------------------------------------------------------


def install(ns: dict):
    """Called at the end of a look file: adds the functions style.py's users expect, built from its tokens."""
    t = ns
    folder = Path(tempfile.gettempdir()) / f"afterbell-journal-ui-{t['LOOK_ID']}"  # never the live app's folder
    folder.mkdir(exist_ok=True)

    def asset(name: str) -> str:
        return (folder / f"{name}.png").as_posix()

    def app_font(size: float | None = None) -> QFont:
        f = QFont(t["FONT"])
        f.setPointSizeF(size or t["BODY"])
        f.setHintingPreference(QFont.PreferVerticalHinting)
        try:
            f.setFeature(QFont.Tag("tnum"), 1)
            f.setFeature(QFont.Tag("lnum"), 1)
        except Exception:
            pass
        return f

    def apply_theme(app):
        base = QStyleFactory.create("Fusion")
        app._tj_style = _NoMnemonicStyle(base)
        app.setStyle(app._tj_style)
        app.setFont(app_font())
        pal = QPalette()
        for role, colour in [
            (QPalette.Window, t["BG"]), (QPalette.WindowText, t["TEXT"]), (QPalette.Base, t["FIELD_BG"]),
            (QPalette.AlternateBase, t["BG"]), (QPalette.Text, t["TEXT"]), (QPalette.Button, t["BUTTON_BG"]),
            (QPalette.ButtonText, t["TEXT"]), (QPalette.Highlight, t["SELECTION_BG"]),
            (QPalette.HighlightedText, t["TEXT"]), (QPalette.ToolTipBase, t["TOOLTIP_BG"]),
            (QPalette.ToolTipText, t["TOOLTIP_TEXT"]), (QPalette.PlaceholderText, t["FAINT"]),
            (QPalette.Link, t["LINK"]), (QPalette.Mid, t["BORDER"]), (QPalette.Dark, t["BG"]),
            (QPalette.Shadow, "#000000"),
        ]:
            pal.setColor(role, QColor(colour))
        for role in (QPalette.Text, QPalette.ButtonText, QPalette.WindowText):
            pal.setColor(QPalette.Disabled, role, QColor(t["FAINT"]))
        app.setPalette(pal)
        assets = _make_assets(t, folder)
        app.setStyleSheet(build_qss(t, assets))
        app._tj_polish = _LabPolish(t, assets, app)
        app.installEventFilter(app._tj_polish)

    def make_icon() -> QIcon:  # the app icon keeps its colour in every look
        icon = QIcon()
        for size in (16, 32, 48, 64, 128, 256):
            pix = QPixmap(size, size)
            pix.fill(Qt.transparent)
            p = QPainter(pix)
            p.setRenderHint(QPainter.Antialiasing)
            s = size / 64
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#5b84d6"))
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

    def paint_card(card):
        _paint_card(t, card)

    def paint_equity(widget, values, dates):
        from config import money
        _paint_equity(t, widget, values, dates, money)

    def stars_text(q: float) -> str:
        """'★★★★☆' with a real half star (⯪) instead of '½'. "" for a trade that isn't rated."""
        if not q:
            return ""
        full = int(q)
        half = q - full >= 0.5
        return "★" * full + ("⯪" if half else "") + "☆" * (5 - full - half)

    def meta_html(parts: list[str], strong: str | None = None, tone: str | None = None) -> str:
        """A 'this · that · other' line where the result (e.g. 'Win $120.00 (+1.20R)') is the loudest part:
        in its P/L colour and figure weight. Everything else stays quiet. Same words as before, only emphasis."""
        import html
        colour = {"win": t["WIN"], "loss": t["LOSS"]}.get(tone, t["TEXT"])
        # a line too long for the window is only ever split between two parts
        whole = lambda text: html.escape(text).replace(" ", "&nbsp;")
        sep = f'<span style="color:{t["FAINT"]}">&nbsp;&nbsp;·&nbsp; </span>'
        out = []
        for part in parts:
            if strong and part == strong:
                head, _, rest = part.partition(" · ")
                s = (f'<span style="color:{colour}; font-family:\'{t["FONT_NUM"]}\'; font-weight:{t["W_NUM"]}">'
                     f'{whole(head)}</span>')
                if rest:
                    s += sep + sep.join(whole(x) for x in rest.split(" · "))
                out.append(s)
            else:
                out.append(whole(part))
        return sep.join(out)

    ns.update(
        asset=asset, app_font=app_font, apply_theme=apply_theme, make_icon=make_icon, lab_caps=lab_caps,
        paint_card=paint_card, paint_equity=paint_equity, stars_text=stars_text,
        meta_html=meta_html, follow_width=follow_width,
    )
