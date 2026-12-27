"""Design lab · A · Terminal
Bloomberg-grade precision: graphite black, engineered DIN type, one amber signal, square edges, dense ruled data.

Design tokens only; style_lab.py turns them into the stylesheet, icons and painters (install() at the bottom).
"""
LOOK_ID = "lab_a"

# ---- spacing & geometry (a tight 4-based scale: dense, like a trading screen) ---------------------------------
XS, S, M, L, XL = 4, 6, 10, 14, 20
PAGE_MARGIN = XL
RADIUS_CONTROL = 2
RADIUS_CARD = 2
RADIUS_TAG = 2
CONTROL_H = 30
TAG_H = 24
BUTTON_PAD = 14
CONTENT_MAX = 2400          # on very wide screens the work area stops growing and stays centred

# ---- type: Bahnschrift (DIN 1451), light for big numbers, semi-condensed tracked capitals for labels ---------------
FONT = "Bahnschrift"
FONT_NUM = "Bahnschrift"
FONT_DISPLAY = "Bahnschrift Light"
FONT_H2 = "Bahnschrift"
FONT_LABEL = "Bahnschrift SemiBold SemiCondensed"
FONT_STAT = "Bahnschrift Light"
FONT_TAB = "Bahnschrift SemiBold SemiCondensed"
FONT_DAY = "Bahnschrift"
CAPTION, BODY, TITLE, DISPLAY = 8.5, 9.5, 11.5, 20   # pt
LABEL, HEADER_SIZE, BUTTON_SIZE, TAB_SIZE = 8, 8, 8, 9
STAT, DAY_SIZE = 22, 12
W_DISPLAY, W_H2, W_LABEL, W_STRONG, W_NUM = 300, 600, 600, 600, 600
W_STAT, W_BUTTON, W_TAB, W_DAY = 300, 600, 600, 600
UPPER_LABELS, UPPER_BUTTONS, UPPER_TABS = True, True, True
TRACK_LABEL, TRACK_BUTTON, TRACK_TAB, TRACK_HEADER, TRACK_DISPLAY = 1.3, 1.1, 1.6, 1.0, 0

# ---- colour: graphite, warm white, one amber signal ----------------------------------------------------------
BG = "#0a0b0d"
SURFACE = "#111316"         # panels
SURFACE_2 = "#171a1e"       # keys and raised controls
SURFACE_3 = "#1f2328"       # chosen / hover
PRESS = "#0e1013"
BORDER = "#23272d"
BORDER_STRONG = "#323840"
TEXT = "#ece9e2"
TEXT_2 = "#b9b5ab"
MUTED = "#8a867c"
FAINT = "#5e5b55"
ACCENT = "#e3a64c"          # amber: the one signal colour (chosen, focus, primary action, stars)
ACCENT_HOVER = "#f0b862"
ACCENT_PRESS = "#c98f3a"
ACCENT_TINT = "#261c0d"
INV_TEXT = "#0a0b0d"
WIN = "#3fc486"
WIN_TINT = "#0c2119"
WIN_EDGE = "#1c4434"
LOSS = "#f0625a"
LOSS_TINT = "#2a1110"
LOSS_EDGE = "#57241f"
WARN = "#e8873c"            # flags and mistakes: orange, so they never read as "chosen"
WARN_TINT = "#2a190c"
WARN_EDGE = "#5a3416"
STAR = ACCENT
STAR_OFF = "#2b2f35"
LABEL_COLOUR = MUTED

# ---- components ------------------------------------------------------------------------------------------------
CHOICE_STYLE = "underline"  # chosen = a lit key: amber bar along its bottom edge
FIELD_STYLE = "well"        # inputs are recessed wells, darker than the panel they sit on
PNL_STYLE = "text"          # P/L as coloured figures (no tag)
MONTH_STYLE = "line"
CARD_STYLE = "panel"        # flat machined panels: fill, 1 px edge, square corners, no shadow

FIELD_BG = BG
FIELD_BORDER = BORDER
FOCUS = ACCENT
READONLY_BG = "#14171b"
SELECTION_BG = "#4a3613"
MENU_BG = SURFACE_2
TOOLTIP_BG = SURFACE_3
TOOLTIP_TEXT = TEXT
TOOLTIP_BORDER = BORDER_STRONG
CHIP_BG = "transparent"
CHIP_BORDER = BORDER_STRONG
CHECK_BG = ACCENT
CHECK_MARK = INV_TEXT
BUTTON_BG = SURFACE_2
BUTTON_BORDER = "#2a2f36"
BUTTON_TEXT = TEXT_2
BUTTON_HOVER = SURFACE_3
BUTTON_HOVER_BORDER = "#414852"
DISABLED_BG = "transparent"
PRIMARY_BG = ACCENT
PRIMARY_TEXT = INV_TEXT
PRIMARY_HOVER = ACCENT_HOVER
PRIMARY_PRESS = ACCENT_PRESS
LINK = TEXT_2
LINK_HOVER = TEXT
LINK_DECORATION = "underline"
IMAGE_BG = "#07080a"
IMAGE_EDGE = BORDER
VIEWER_BG = "#050506"
TAB_LINE = ACCENT
TAB_LINE_W = 2
TODAY = ACCENT
ROW_RULE = "#1a1d22"
ROW_HOVER = "#121519"
ROW_SELECTED = SURFACE_2
LIST_MARK = ACCENT
LIST_MARK_W = 2
TABLE_BG = SURFACE
TABLE_EDGE = BORDER
SCROLL_HANDLE = "#262a30"
SCROLL_HOVER = "#353a42"
ICON_STROKE = 0.095

# ---- surfaces & shadow ---------------------------------------------------------------------------------------
CARD_FILL = SURFACE
CARD_EDGE = BORDER
CARD_EDGE_HOVER = "#3d434c"
CARD_SHADOW = ()                          # panels sit flat
POPUP_SHADOW = (70, 46, 28, 14, 6)        # only things floating over the page cast a shadow

# ---- motion ----------------------------------------------------------------------------------------------------
HOVER_MS = 90

# ---- chart -----------------------------------------------------------------------------------------------------
CHART = dict(line_w=1.5, fill="gradient", fill_alpha=46, grid="dot", zero="solid", axis="right", end_dot=True,
             upper_dates=True)
CHART_GRID = "#1e2227"
CHART_ZERO = "#3a3f46"
CHART_LABEL = MUTED

# ---- calendar ------------------------------------------------------------------------------------------------
CAL_PROFIT_DAY = (SURFACE, BORDER, CARD_EDGE_HOVER)   # a plain panel...
CAL_LOSS_DAY = (SURFACE, BORDER, CARD_EDGE_HOVER)
CAL_BAR = True                                        # ...with a green / red signal bar along its top edge
CAL_OUTSIDE = (BG, "#15181c", "#15181c")              # other months' days recede into the background

from style_lab import install  # noqa: E402

install(globals())
