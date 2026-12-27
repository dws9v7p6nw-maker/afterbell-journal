"""Design lab · B · Maison
Quiet luxury: warm ink black, ivory serif headlines, brass hairlines and generous space — nothing boxed.

Design tokens only; style_lab.py turns them into the stylesheet, icons and painters (install() at the bottom).
"""
LOOK_ID = "lab_b"

# ---- spacing & geometry (a generous scale: room to breathe) ------------------------------------------------------
XS, S, M, L, XL = 4, 8, 14, 20, 32
PAGE_MARGIN = XL
RADIUS_CONTROL = 2
RADIUS_CARD = 0
RADIUS_TAG = 2
CONTROL_H = 36
TAG_H = 30
BUTTON_PAD = 18
CONTENT_MAX = 1960          # a centred column on wide screens, like a well-set page

# ---- type: Sitka serif for headlines and figures, Segoe UI for the controls, tracked small capitals for labels ---
FONT = "Segoe UI"
FONT_NUM = "Sitka Text Semibold"
FONT_DISPLAY = "Sitka Display"
FONT_H2 = "Sitka Subheading"
FONT_LABEL = "Segoe UI Variable Small Semibold"
FONT_STAT = "Sitka Display"
FONT_TAB = "Segoe UI Variable Small Semibold"
FONT_DAY = "Sitka Text Semibold"
CAPTION, BODY, TITLE, DISPLAY = 8.5, 10, 12.5, 21   # pt
LABEL, HEADER_SIZE, BUTTON_SIZE, TAB_SIZE = 7.5, 7.5, 7.5, 8.5
STAT, DAY_SIZE = 24, 12.5
W_DISPLAY, W_H2, W_LABEL, W_STRONG, W_NUM = 400, 400, 600, 600, 600
W_STAT, W_BUTTON, W_TAB, W_DAY = 400, 600, 600, 600
UPPER_LABELS, UPPER_BUTTONS, UPPER_TABS = True, True, True
TRACK_LABEL, TRACK_BUTTON, TRACK_TAB, TRACK_HEADER, TRACK_DISPLAY = 1.6, 1.5, 2.0, 1.2, 0

# ---- colour: warm ink, ivory, brass ----------------------------------------------------------------------------
BG = "#0e0d0b"
SURFACE = "#15130f"
SURFACE_2 = "#1b1915"
SURFACE_3 = "#26231d"
PRESS = "#181612"
BORDER = "#2b2822"          # the hairlines
BORDER_STRONG = "#3d392f"
TEXT = "#eee8db"            # ivory
TEXT_2 = "#c9c1b0"
MUTED = "#968e7d"
FAINT = "#6b6558"
ACCENT = "#c6a66b"          # brass: chosen things, focus, the primary action, stars
ACCENT_HOVER = "#d5b87f"
ACCENT_PRESS = "#ae915a"
ACCENT_TINT = "#241e13"
INV_TEXT = "#0e0d0b"
WIN = "#7cc49b"
WIN_TINT = "#13201a"
WIN_EDGE = "#24402f"
LOSS = "#e2806f"
LOSS_TINT = "#2a1512"
LOSS_EDGE = "#4e2a23"
WARN = "#d99a52"
WARN_TINT = "#251b0f"
WARN_EDGE = "#4a3519"
STAR = ACCENT
STAR_OFF = "#2f2b24"
LABEL_COLOUR = "#9a8f78"    # labels: a muted taupe with a little brass in it

# ---- components ------------------------------------------------------------------------------------------------
CHOICE_STYLE = "outline"    # chosen = a brass edge over a faint brass tint
FIELD_STYLE = "underline"   # tailored forms: one line under each answer; long text keeps a quiet box
PNL_STYLE = "tag"           # P/L as soft tinted tags with serif figures (as on the phone)
MONTH_STYLE = "line"
CARD_STYLE = "rule"         # no boxes: a hairline above each section

FIELD_BG = "#121110"
FIELD_BORDER = BORDER
FOCUS = ACCENT
READONLY_BG = "transparent"
SELECTION_BG = "#3a3122"
MENU_BG = "#1a1814"
TOOLTIP_BG = "#1f1d18"
TOOLTIP_TEXT = TEXT
TOOLTIP_BORDER = BORDER_STRONG
CHIP_BG = "transparent"
CHIP_BORDER = BORDER_STRONG
CHECK_BG = ACCENT
CHECK_MARK = INV_TEXT
BUTTON_BG = "transparent"
BUTTON_BORDER = BORDER_STRONG
BUTTON_TEXT = TEXT_2
BUTTON_HOVER = SURFACE_2
BUTTON_HOVER_BORDER = "#5a5444"
DISABLED_BG = "transparent"
PRIMARY_BG = ACCENT
PRIMARY_TEXT = INV_TEXT
PRIMARY_HOVER = ACCENT_HOVER
PRIMARY_PRESS = ACCENT_PRESS
LINK = TEXT_2
LINK_HOVER = TEXT
LINK_DECORATION = "underline"
IMAGE_BG = "#0a0908"
IMAGE_EDGE = BORDER
VIEWER_BG = "#070605"
TAB_LINE = ACCENT
TAB_LINE_W = 1
TODAY = ACCENT
ROW_RULE = "#221f1a"
ROW_HOVER = "#15130f"
ROW_SELECTED = "#1d1a15"
LIST_MARK = ACCENT
LIST_MARK_W = 2
TABLE_BG = "transparent"
TABLE_EDGE = BORDER
SCROLL_HANDLE = "#2a2721"
SCROLL_HOVER = "#3a362e"
ICON_STROKE = 0.085

# ---- surfaces & shadow ---------------------------------------------------------------------------------------
CARD_FILL = SURFACE
CARD_EDGE = BORDER
CARD_EDGE_HOVER = BORDER_STRONG
CARD_SHADOW = ()
POPUP_SHADOW = (70, 46, 28, 14, 6)

# ---- motion ----------------------------------------------------------------------------------------------------
HOVER_MS = 140

# ---- chart -----------------------------------------------------------------------------------------------------
CHART = dict(line_w=1.5, fill=None, grid=None, zero="dot", axis="right", end_dot=True, upper_dates=False)
CHART_GRID = BORDER
CHART_ZERO = "#6b5d3e"
CHART_LABEL = MUTED

# ---- calendar ------------------------------------------------------------------------------------------------
CAL_PROFIT_DAY = ("#131c16", "#131c16", "#2a4433")   # the softest green / red wash, an edge on hover
CAL_LOSS_DAY = ("#1e1311", "#1e1311", "#4a2620")
CAL_BAR = False
CAL_OUTSIDE = (None, None, None)                      # other months: just the hairline, faded numbers

from style_lab import install  # noqa: E402

install(globals())
