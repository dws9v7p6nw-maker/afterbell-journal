"""Design lab · C · Ledger
A private-bank statement: warm paper, black ink, Swiss type and fine rules — the daylight look.

Design tokens only; style_lab.py turns them into the stylesheet, icons and painters (install() at the bottom).
"""
LOOK_ID = "lab_c"

# ---- spacing & geometry --------------------------------------------------------------------------------------
XS, S, M, L, XL = 4, 8, 12, 16, 28
PAGE_MARGIN = XL
RADIUS_CONTROL = 4
RADIUS_CARD = 6
RADIUS_TAG = 4
CONTROL_H = 34
TAG_H = 28
BUTTON_PAD = 16
CONTENT_MAX = 2080

# ---- type: Segoe UI Variable (Display for headlines and figures), sentence case throughout --------------------
FONT = "Segoe UI"
FONT_NUM = "Segoe UI"
FONT_DISPLAY = "Segoe UI Variable Display Semibold"
FONT_H2 = "Segoe UI Variable Display Semibold"
FONT_LABEL = "Segoe UI Variable Small Semibold"
FONT_STAT = "Segoe UI Variable Display"
FONT_TAB = "Segoe UI Variable Text Semibold"
FONT_DAY = "Segoe UI Variable Display Semibold"
CAPTION, BODY, TITLE, DISPLAY = 8.5, 10, 12, 20   # pt
LABEL, HEADER_SIZE, BUTTON_SIZE, TAB_SIZE = 8, 8.5, 9.5, 10
STAT, DAY_SIZE = 24, 12.5
W_DISPLAY, W_H2, W_LABEL, W_STRONG, W_NUM = 600, 600, 600, 600, 600
W_STAT, W_BUTTON, W_TAB, W_DAY = 400, 600, 600, 600
UPPER_LABELS, UPPER_BUTTONS, UPPER_TABS = False, False, False
TRACK_LABEL, TRACK_BUTTON, TRACK_TAB, TRACK_HEADER, TRACK_DISPLAY = 0.2, 0, 0.1, 0.2, -0.3

# ---- colour: warm paper, black ink ---------------------------------------------------------------------------
BG = "#f2efe8"              # paper
SURFACE = "#fbfaf7"         # sheets
SURFACE_2 = "#ffffff"
SURFACE_3 = "#eae6dd"
PRESS = "#e3ded3"
BORDER = "#ddd7cb"          # fine rules
BORDER_STRONG = "#c5bdae"
TEXT = "#16161a"            # ink
TEXT_2 = "#3d3c38"
MUTED = "#6f6a62"
FAINT = "#a39d93"
ACCENT = "#16161a"          # chosen things are solid ink
ACCENT_HOVER = "#2c2c31"
ACCENT_PRESS = "#000000"
ACCENT_TINT = "#e6e1d6"
INV_TEXT = "#fbfaf7"
WIN = "#17784a"
WIN_TINT = "#e3f0e7"
WIN_EDGE = "#b9d8c4"
LOSS = "#b23229"
LOSS_TINT = "#f7e4e1"
LOSS_EDGE = "#e5bdb7"
WARN = "#8f6200"
WARN_TINT = "#f5ecd6"
WARN_EDGE = "#e2cf9f"
STAR = "#2b2a27"            # ink stars
STAR_OFF = "#d9d3c7"
LABEL_COLOUR = MUTED

# ---- components ------------------------------------------------------------------------------------------------
CHOICE_STYLE = "invert"     # chosen = solid ink with paper text
FIELD_STYLE = "box"         # white fields, fine edge, ink focus
PNL_STYLE = "text"
MONTH_STYLE = "pill"        # months and sub-tabs: an ink segmented control
CARD_STYLE = "sheet"        # paper sheets with a fine edge and the softest shadow

FIELD_BG = "#ffffff"
FIELD_BORDER = "#d6cfc2"
FOCUS = ACCENT
READONLY_BG = "#f6f4ef"
SELECTION_BG = "#d9d2c2"
MENU_BG = "#ffffff"
TOOLTIP_BG = "#16161a"
TOOLTIP_TEXT = "#f2efe8"
TOOLTIP_BORDER = "#16161a"
CHIP_BG = "transparent"
CHIP_BORDER = BORDER_STRONG
CHECK_BG = ACCENT
CHECK_MARK = INV_TEXT
BUTTON_BG = "#ffffff"
BUTTON_BORDER = "#d3ccbf"
BUTTON_TEXT = TEXT
BUTTON_HOVER = "#f6f4ef"
BUTTON_HOVER_BORDER = "#b9b1a2"
DISABLED_BG = "transparent"
PRIMARY_BG = ACCENT
PRIMARY_TEXT = INV_TEXT
PRIMARY_HOVER = ACCENT_HOVER
PRIMARY_PRESS = ACCENT_PRESS
LINK = TEXT_2
LINK_HOVER = TEXT
LINK_DECORATION = "underline"
IMAGE_BG = "#e9e5dc"
IMAGE_EDGE = BORDER
VIEWER_BG = "#111113"       # the full-screen picture viewer stays dark: charts read best on black
TAB_LINE = ACCENT
TAB_LINE_W = 2
TODAY = ACCENT
ROW_RULE = "#e6e1d7"
ROW_HOVER = "#f6f3ed"
ROW_SELECTED = "#ece7dd"
LIST_MARK = ACCENT
LIST_MARK_W = 2
TABLE_BG = SURFACE
TABLE_EDGE = BORDER
SCROLL_HANDLE = "#d3ccbf"
SCROLL_HOVER = "#b9b1a2"
ICON_STROKE = 0.1

# ---- surfaces & shadow ---------------------------------------------------------------------------------------
CARD_FILL = SURFACE
CARD_EDGE = BORDER
CARD_EDGE_HOVER = BORDER_STRONG
CARD_SHADOW = (9, 5, 2)
POPUP_SHADOW = (30, 20, 11, 5, 2)

# ---- motion ----------------------------------------------------------------------------------------------------
HOVER_MS = 120

# ---- chart -----------------------------------------------------------------------------------------------------
CHART = dict(line_w=1.75, fill="flat", fill_alpha=24, grid="solid", zero="solid", axis="left", end_dot=True,
             upper_dates=False)
CHART_GRID = "#ece7de"
CHART_ZERO = "#bdb5a6"
CHART_LABEL = MUTED

# ---- calendar ------------------------------------------------------------------------------------------------
CAL_PROFIT_DAY = (WIN_TINT, WIN_EDGE, "#8fc1a1")
CAL_LOSS_DAY = (LOSS_TINT, LOSS_EDGE, "#d99a91")
CAL_BAR = False
CAL_OUTSIDE = ("#eeebe4", "#e6e1d7", "#e6e1d7")

from style_lab import install  # noqa: E402

install(globals())
