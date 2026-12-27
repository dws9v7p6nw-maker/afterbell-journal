"""Import from an Orders screenshot: TradingView's trading panel (Orders, Order history or Activity log) read from a
picture, on this PC only (the free Tesseract OCR program, no internet, no AI), into the message fill_review.py reads.
The journal then shows the trade review: nothing is saved until you press Apply there.

How it reads a picture:
  1. One pass over the whole picture finds the table's header row (a "Symbol" and a "Side" column, or an Activity log's
     "Time" and "Text") and the lines of text under it. Each column runs from halfway between its header and the one
     before to halfway to the next one, so the watchlist or chart beside the panel is never read.
  2. Each column is then read again on its own, every cell cleaned first (whatever is brighter than its own
     background is the text, so a symbol on a coloured chip or a red "Sell" reads as well as grey text) and enlarged.
  3. Every cell is checked against what that column can hold (a price, a quantity, Buy / Sell, a status, a time, an
     order number). A reading that fails, or that Tesseract wasn't sure of, is marked to be checked. A row with a mark
     still on it is sent as "couldn't be read", so no new trade is created from its contract until you have looked.

Paper trading's Orders table has no fill time ("Placing time" is when the order was placed): add a picture of the
Activity log too and the fill times are taken from it, by order number.
"""
from __future__ import annotations

import csv
import difflib
import io
import os
import re
import subprocess
import tempfile
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage

import home_zone
from contracts import journal_root, symbol_contract, symbol_root
from price_reader import TESSERACT_MISSING, LazyNumpy, NumpyMissing, find_tesseract, load_numpy, to_array

np = LazyNumpy(globals())   # numpy is loaded the first time a screenshot is read, not when the app opens (price_reader.py)

# ---- what the columns are ------------------------------------------------------------------------------------------
COLUMNS: dict[str, list[re.Pattern]] = {k: [re.compile(p, re.I) for p in v] for k, v in {
    "symbol": [r"^symbol$", r"^instrument$", r"^contract$", r"^ticker$"],
    "side": [r"^side$", r"^buy\s*/\s*sell$", r"^b\s*/\s*s$", r"^action$", r"^direction$"],
    "filledQty": [r"^fill(ed)?\s*qty$", r"^qty\s*filled$", r"^fill(ed)?\s*quantity$"],
    "qty": [r"^qty$", r"^quantity$", r"^size$", r"^amount$", r"^contracts$"],
    "price": [r"^avg\.?\s*fill\s*price$", r"^average\s*fill\s*price$", r"^fill\s*price$", r"^avg\.?\s*price$",
              r"^execution\s*price$", r"^price$"],
    # When the order FILLED. "Placing time" is when it was placed, so it is never used for a fill (see "placed").
    "time": [r"^fill(ed)?\s*time$", r"^execution\s*time$", r"^closing\s*time$", r"^close\s*time$",
             r"^update(d)?\s*time$", r"^time$", r"^date\s*/?\s*time$", r"^date$"],
    "status": [r"^status$"],
    # When the order was PLACED: only for an order that never filled (unfilled_plan), never for a fill.
    "placed": [r"^placing\s*time$", r"^placed(\s*time)?$", r"^creat(ed|ion)\s*time$"],
    "orderId": [r"^order\s*[i1l]d$", r"^id$", r"^execution\s*[i1l]d$", r"^fill\s*[i1l]d$"],   # "ID" can read as "1D"
    "type": [r"^type$", r"^order\s*type$"],
    "limitPrice": [r"^limit\s*price$", r"^limit$"],
    "stopPrice": [r"^stop\s*price$", r"^stop$", r"^trigger\s*price$"],
    "takeProfit": [r"^take\s*profit$", r"^tp$"],
    "stopLoss": [r"^stop\s*loss$", r"^sl$"],
}.items()}
FILLED = re.compile(r"fill", re.I)
PARTIAL = re.compile(r"partial", re.I)
NOT_FILLED = re.compile(r"cancel|reject|working|pending|inactive|expired", re.I)
ENDED = re.compile(r"cancel|reject|expired", re.I)
ORDER_FIELDS = ("symbol", "side", "type", "qty", "filledQty", "limitPrice", "stopPrice", "takeProfit", "stopLoss",
                "price", "status", "time", "orderId")
ORDER_PRICE_COLUMNS = ("type", "limitPrice", "stopPrice", "takeProfit", "stopLoss")
FILL_NEEDS = ("symbol", "side", "price", "time")
NUMBERS = {"qty", "filledQty", "price", "limitPrice", "stopPrice", "takeProfit", "stopLoss"}
PRICES = NUMBERS - {"qty", "filledQty"}
EVENT_ORDER = re.compile(r"^(?:modified\s+)?order\s+(\d{5,})\b", re.I)
EVENT_FILLED = re.compile(r"\bhas\s+been\s+executed\b", re.I)
ADDED_TIME = "Update Time"

SIDES = {"buy": "Buy", "sell": "Sell", "long": "Long", "short": "Short"}
STATUSES = ("Filled", "Partially filled", "Cancelled", "Canceled", "Rejected", "Working", "Pending", "Inactive",
            "Expired", "Placed", "Accepted")
TYPES = ("Limit", "Market", "Stop", "Stop Loss", "Take Profit", "Stop Limit", "Trailing Stop")

CHECK = "check it against the picture"
RUN_TOGETHER = f"the exchange and the symbol run together: {CHECK}"
NO_TABLE = ("No Orders table was found in this picture. Take the screenshot with TradingView's trading panel open on "
            "Orders (or Order history, or Activity log), its column names showing at the top of the table.")
# Only TradingView in English can be read: its column names, Buy / Sell and the statuses are matched as English words.
NOT_ENGLISH = ("No Orders table was found in this picture: its column names look like they are in another language. "
               "Screenshot import reads TradingView in English only. Switch TradingView to English (its main menu, "
               "Language), take the screenshot again, and switch back afterwards if you like.")
COMMA_DECIMAL = ("uses a comma for its decimals (TradingView in another language): switch TradingView to English and "
                 "take the screenshot again, or type the number with a full stop")
SURE = 80       # Tesseract's word confidence (0–100) below which a reading is marked to be checked
SYMBOL_SURE = 70   # ...for a symbol, read inside its chip: right readings came out at 77–91, wrong ones below 60
INK = 70   # how much brighter than its background a cell's brightest bit must be to hold text: the grey lines between
#            rows (#2E2E2E) and a selected row (#222222) are far below it, TradingView's dimmest text (#767676) far above
MIN_INK_PX = 6   # ...and at least this many pixels of it (a "1" at the smallest size has about 20)
CELL_TEXT_PX = 40   # cells are enlarged until their text is about this tall before they are read


@dataclass
class Word:
    text: str
    conf: float
    x0: int
    y0: int
    x1: int
    y1: int

    @property
    def cy(self) -> float:
        return (self.y0 + self.y1) / 2

    @property
    def cx(self) -> float:
        return (self.x0 + self.x1) / 2


@dataclass
class Cell:
    text: str = ""
    doubt: str = ""     # why it may be misread ("" = it reads as what its column holds)
    checked: bool = False   # you said it is right (or typed it yourself)
    other: str = ""     # a second reading, at another size, that came out differently (see _fits_the_orders)

    @property
    def open_doubt(self) -> str:
        return "" if self.checked else self.doubt


@dataclass
class Picture:
    """One screenshot, read. `rows` are the table's rows top to bottom, one Cell per header."""
    label: str
    image: QImage | None = None
    headers: list[str] = field(default_factory=list)
    rows: list[list[Cell]] = field(default_factory=list)
    bands: list[tuple[int, int]] = field(default_factory=list)   # each row's top and bottom in the picture
    span: tuple[int, int] = (0, 0)                               # the table's left and right in the picture
    edges: list[int] = field(default_factory=list)               # where each column starts (and the last one ends)
    header_band: tuple[int, int] = (0, 0)                        # the header row's top and bottom
    view: str = ""          # the Orders tab's view, when the picture shows it ("All", "Filled"...)
    error: str = ""

    @property
    def activity(self) -> bool:
        return is_activity_log(self.headers)

    @property
    def columns(self) -> dict[str, int]:
        return map_columns(self.headers)

    def doubts(self) -> int:
        return sum(1 for row in self.rows for c in row if c.open_doubt)

    def what(self) -> str:
        if self.error:
            return "not read"
        if self.activity:
            return "Activity log"
        return "Orders" if "status" in self.columns else "Order table"


# ---- 1. the words on the picture ---------------------------------------------------------------------------------
def _luminance(img: QImage) -> np.ndarray:
    a = to_array(img).astype(np.float32)
    return a[..., 0] * 0.299 + a[..., 1] * 0.587 + a[..., 2] * 0.114


def _gray_image(g: np.ndarray) -> QImage:
    g = np.ascontiguousarray(np.clip(g, 0, 255).astype(np.uint8))
    return QImage(g.data, g.shape[1], g.shape[0], g.shape[1], QImage.Format_Grayscale8).copy()


def _tesseract_words(tesseract: str, img: QImage, workdir: str, psm: int, allow: str = "") -> list[Word]:
    path = os.path.join(workdir, f"read{psm}.png")
    img.save(path)
    args = [tesseract, path, "stdout", "--psm", str(psm), "-c", "preserve_interword_spaces=1"]
    if allow:
        args += ["-c", f"tessedit_char_whitelist={allow}"]
    run = subprocess.run(args + ["tsv"], capture_output=True, text=True, encoding="utf-8", errors="replace",
                         timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    words = []
    for r in csv.DictReader(io.StringIO(run.stdout), delimiter="\t", quoting=csv.QUOTE_NONE):
        text = (r.get("text") or "").strip()
        if r.get("level") != "5" or not text:
            continue
        x, y, w, h = (int(r[k]) for k in ("left", "top", "width", "height"))
        words.append(Word(text, float(r.get("conf") or 0), x, y, x + w, y + h))
    return words


def _lines(words: list[Word]) -> list[list[Word]]:
    """Words on the same line of text, top to bottom, each line left to right."""
    if not words:
        return []
    tall = float(np.median([w.y1 - w.y0 for w in words]))
    lines: list[list[Word]] = []
    for w in sorted(words, key=lambda w: w.cy):
        if lines and abs(w.cy - np.mean([v.cy for v in lines[-1]])) <= tall * 0.6:
            lines[-1].append(w)
        else:
            lines.append([w])
    return [sorted(line, key=lambda w: w.x0) for line in lines]


def _groups(line: list[Word]) -> list[list[Word]]:
    """A header line's words, put together into column names: words closer than a letter's height are one name."""
    tall = float(np.median([w.y1 - w.y0 for w in line]))
    groups: list[list[Word]] = []
    for w in line:
        if groups and w.x0 - groups[-1][-1].x1 < tall * 0.9:
            groups[-1].append(w)
        else:
            groups.append([w])
    return groups


def header_text(text: str) -> str:
    """A header's text without a sort arrow or the like at the end (an arrow can read as a "4")."""
    text = re.sub(r"[^\w).%]+$", "", " ".join(text.split())).strip()
    return re.sub(r"(?<=[A-Za-z])\s+[4]$", "", text)


# Other column names TradingView's panel shows: what lies past the last known one is not the table (the watchlist).
OTHER_HEADERS = re.compile(r"^(instruction|placing time|level id|expiry( time)?|leverage|margin|text|net pnl|return|"
                           r"commission|remaining( qty)?|duration|account|notes?|currency|value|realized( p&?l)?|"
                           r"p&l|pnl|profit|fees?|created|closed|opened|date and time|size|price|entry|exit|"
                           r"trade id|position id|parent id|cancel(l)?ed( time)?|filled time)$", re.I)


def map_columns(headers: list[str]) -> dict[str, int]:
    """Which header is which kind of column (the first pattern that matches wins)."""
    out = {}
    for kind, patterns in COLUMNS.items():
        for rx in patterns:
            i = next((i for i, h in enumerate(headers) if rx.search(h)), -1)
            if i >= 0:
                out[kind] = i
                break
    return out


def is_activity_log(headers: list[str]) -> bool:
    return any(re.fullmatch(r"time", h, re.I) for h in headers) and any(re.fullmatch(r"text", h, re.I) for h in headers)


def _known(text: str) -> bool:
    return bool(map_columns([text])) or bool(OTHER_HEADERS.match(text))


def _joined_fragments(groups: list[list[Word]]) -> list[list[Word]]:
    """A header word read only in part ("Remaining" as "Rer") has a short box, so the gap to the next word of the same
    name ("Qty") looks like a gap between two columns, and the table would get a column too many. A name that isn't one
    TradingView uses joins the next one when the gap between them is much smaller than the gaps between columns."""
    if len(groups) < 4:
        return groups
    gaps = [b[0].x0 - a[-1].x1 for a, b in zip(groups, groups[1:])]
    usual = float(np.median(gaps))
    out = [groups[0]]
    for gap, group in zip(gaps, groups[1:]):
        left = header_text(" ".join(w.text for w in out[-1]))
        if gap < usual * 0.6 and not _known(left) and re.search(r"[A-Za-z]{2,}", left):
            out[-1] = out[-1] + group
        else:
            out.append(group)
    return out


def _header_groups(line: list[Word]) -> list[list[Word]]:
    """A header line's column names, up to the last one TradingView's tables have (or the column-picker icon): what
    is further right on the same line belongs to something else, such as the watchlist."""
    groups = _joined_fragments(
        [g for g in _groups(line) if re.search(r"[A-Za-z]{2,}|^[0O]{3}$", " ".join(w.text for w in g))])
    texts = [header_text(" ".join(w.text for w in g)) for g in groups]
    icon = next((i for i, t in enumerate(texts) if re.fullmatch(r"[0O]{3}", t)), len(texts))
    last = max((i for i, t in enumerate(texts[:icon]) if _known(t)), default=-1)
    return groups[:last + 1]


def _header_line(lines: list[list[Word]]) -> int:
    """The index of the table's header line, -1 when there is none."""
    for i, line in enumerate(lines):
        texts = [header_text(" ".join(w.text for w in g)) for g in _header_groups(line)]
        cols = map_columns(texts)
        if "symbol" in cols and "side" in cols:
            return i
        if len(texts) == 2 and is_activity_log(texts):
            return i
    return -1


# The Orders panel's column names in the other languages TradingView has that Tesseract's English can read (letters
# with accents folded: "Côté" -> "cote"). Only English is read, so these only say why no table was found. Words that
# are English column names as well ("Symbol", "Status") aren't here.
FOREIGN_HEADERS = frozenset((
    # German
    "seite", "typ", "menge", "ausgefuhrte", "ausgefuhrt", "limitpreis", "stopppreis", "stoppreis", "preis",
    "ausfuhrungspreis", "durchschnittspreis", "zeit", "platzierungszeit", "aktualisierungszeit", "auftrags-id",
    "auftrag", "hebel", "gewinnmitnahme", "verlustbegrenzung",
    # Spanish, Portuguese, Italian
    "simbolo", "lado", "lato", "tipo", "cantidad", "quantidade", "quantita", "precio", "preco", "prezzo", "estado",
    "stato", "hora", "orden", "ordem", "ordine", "apalancamiento", "alavancagem", "leva", "ejecutada", "executada",
    "eseguita",
    # French
    "symbole", "cote", "sens", "quantite", "prix", "statut", "heure", "ordre", "levier", "executee",
    # Turkish, Polish, Indonesian, Dutch
    "sembol", "taraf", "miktar", "fiyat", "durum", "zaman", "emir", "strona", "ilosc", "cena", "czas", "zlecenie",
    "simbol", "sisi", "tipe", "jumlah", "harga", "waktu", "zijde", "aantal", "prijs", "tijd",
))


def _folded(text: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFKD", text.lower()) if not unicodedata.combining(ch))


def looks_foreign(lines: list[list[Word]]) -> bool:
    """Whether a line of the picture is a table's column names in another language than English: three of the words
    TradingView uses for them in other languages on one line ("Symbol Seite Typ Menge ...")."""
    for line in lines:
        words = {_folded(t).strip(".:,;()") for t in " ".join(w.text for w in line).split()}
        if len(words & FOREIGN_HEADERS) >= 3:
            return True
    return False


def _header_again(tesseract: str, g: np.ndarray, lines: list[list[Word]], workdir: str) -> int:
    """A line that starts with "Symbol" but didn't read as a header ("Sid", "Typ", "L tP": the column names are small
    beside a full-screen chart) is read again on its own, three times larger. The line is replaced by that reading
    when it is a header; returns its index, or -1."""
    scale = 3.0
    for i, line in enumerate(lines):
        if not line or not re.fullmatch(r"symbo[l1i]", line[0].text, re.I) or len(line) < 4:
            continue
        top, bottom = min(w.y0 for w in line), max(w.y1 for w in line)
        pad = max(6, (bottom - top) // 2)
        y0, y1 = max(0, top - pad), min(g.shape[0], bottom + pad)
        strip = np.ascontiguousarray(255 - g[y0:y1, :]).astype(np.uint8)
        page = _gray_image(strip).scaled(int(strip.shape[1] * scale), int(strip.shape[0] * scale),
                                         Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        again = sorted((Word(w.text, w.conf, int(w.x0 / scale), int(w.y0 / scale) + y0, int(w.x1 / scale),
                             int(w.y1 / scale) + y0) for w in _tesseract_words(tesseract, page, workdir, 11)),
                       key=lambda w: w.x0)
        if again and _header_line([again]) == 0:
            lines[i] = again
            return i
    return -1


def _orders_view(lines: list[list[Word]], header: int) -> str:
    """The Orders tab's view when the tab bar is in the picture ("Orders All 13" -> "All")."""
    for line in lines[max(0, header - 4):header]:
        words = [w.text for w in line]
        for i, w in enumerate(words[:-1]):
            if w.lower() == "orders" and re.fullmatch(r"[A-Za-z]+", words[i + 1]) and words[i + 1].lower() not in (
                    "history", "order"):
                return words[i + 1]
    return ""


def _selected_tab_view(tesseract: str, g: np.ndarray, header: list[Word], tall: float, workdir: str) -> str:
    """The selected tab is dark text on a light chip, which the first pass (light text on dark) misses: the strip
    above the header is read again the other way round, for "Orders All 13"."""
    top = int(min(w.y0 for w in header))
    strip = g[max(0, top - int(tall * 6)):top, :]
    if strip.size == 0:
        return ""
    img = _gray_image(strip)
    img = img.scaled(img.width() * 2, img.height() * 2, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    lines = _lines(_tesseract_words(tesseract, img, workdir, 11))
    return _orders_view(lines, len(lines)) or _light_chip_view(tesseract, strip, tall, workdir)


def _light_chip_view(tesseract: str, strip: np.ndarray, tall: float, workdir: str) -> str:
    """Each light chip in the tab strip read on its own (on some screens the whole strip reads past it)."""
    bright = strip > 150
    cols = bright.sum(axis=0)
    if not cols.max():
        return ""
    on = cols >= cols.max() * 0.5
    x = 0
    while x < len(on):
        if not on[x]:
            x += 1
            continue
        x0 = x
        while x < len(on) and on[x]:
            x += 1
        if x - x0 < tall * 2:      # too narrow for a tab's name
            continue
        rows = np.where(bright[:, x0:x].mean(axis=1) > 0.5)[0]
        if not len(rows):
            continue
        chip = strip[rows.min():rows.max() + 1, x0:x]
        img = _gray_image(chip)
        img = img.scaled(img.width() * 3, img.height() * 3, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        view = _orders_view([_tesseract_words(tesseract, img, workdir, 7)], 1)
        if view:
            return view
    return ""


# ---- 2. each column, read again ----------------------------------------------------------------------------------
def _clean_cell(g: np.ndarray, scale: float) -> np.ndarray | None:
    """A cell's luminance -> black text on white, enlarged. None when the cell is empty. What is brighter than the
    middle between the cell's darkest and brightest is text: white on a blue chip and red on black both read."""
    if g.size == 0:
        return None
    # The background is what most of the cell is; the text is its brightest pixels. (Not a top percentile: a lone "1"
    # is fewer pixels than that, and its cell would look empty.) A few bright specks aren't text.
    lo, hi = float(np.percentile(g, 2)), float(g.max())
    if hi - lo < INK or np.count_nonzero(g > (lo + hi) / 2) < MIN_INK_PX:
        return None
    img = _gray_image(g).scaled(max(1, int(g.shape[1] * scale)), max(1, int(g.shape[0] * scale)),
                                Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    big = to_array(img.convertToFormat(QImage.Format_RGB888))[..., 0].astype(np.float32)
    ink = big > (lo + hi) / 2
    ys, xs = np.where(ink)
    if not len(ys):
        return None
    # Cut down to the text itself, with a margin: every cell then reads alike, however tall its row was found to be
    # (a lone "1" in a tall, mostly empty cell is easily missed).
    m = int(CELL_TEXT_PX * 0.3)
    ink = ink[max(0, ys.min() - m):ys.max() + 1 + m, max(0, xs.min() - m):xs.max() + 1 + m]
    return np.where(ink, 0, 255).astype(np.uint8)


def _allowed(kind: str) -> str:
    if kind in NUMBERS:
        return "0123456789.,"
    if kind == "orderId":
        return "0123456789"
    return ""


def _chip(rgb: np.ndarray) -> tuple[int, int, int, int] | None:
    """Where the chip a symbol is written on is in its cell: (left, right, top, bottom), or None when it has none.
    The chip is the widest solid run of columns that isn't the panel's own background (the coin icon is narrower)."""
    h, w, _ = rgb.shape
    if h < 6 or w < 30:
        return None
    border = np.concatenate([rgb[:, :2].reshape(-1, 3), rgb[:, -2:].reshape(-1, 3)])
    colours, counts = np.unique(border, axis=0, return_counts=True)
    # The panel's colour: the commonest edge colour, as an average of the panel and a dark grey chip that reaches the
    # cell's edges hides the chip; failing that (a chip as wide as the cell is no chip) the edges' average.
    for panel in (colours[counts.argmax()], np.median(border, axis=0)):
        box = _chip_on(rgb, panel)
        if box is not None and box[1] - box[0] < w * 0.9:
            return box
    return None


def _chip_on(rgb: np.ndarray, panel) -> tuple[int, int, int, int] | None:
    other = np.abs(rgb.astype(np.int16) - panel).max(axis=2) > 25
    runs, start = [], None
    for x, solid in enumerate(list(other.mean(axis=0) > 0.45) + [False]):
        if solid and start is None:
            start = x
        elif not solid and start is not None:
            runs.append((start, x))
            start = None
    if not runs:
        return None
    x0, x1 = max(runs, key=lambda r: r[1] - r[0])
    ys = np.where(other[:, x0:x1].mean(axis=1) > 0.6)[0]
    if x1 - x0 < 20 or len(ys) < 5:
        return None
    return x0, x1, int(ys[0]), int(ys[-1]) + 1


def _symbol_cells(rgb: np.ndarray, g: np.ndarray, x0: int, x1: int, bands, tall: float) -> list[np.ndarray | None]:
    """The Symbol column's cells, each cut down to the inside of its chip (no coin icon, no chip edges): read like
    that, Tesseract is sure of a right reading and unsure of a wrong one, which it isn't with the icon beside it."""
    scale = max(1.0, CELL_TEXT_PX / max(tall, 1))
    out = []
    for y0, y1 in bands:
        pad = int((y1 - y0) * 0.6)
        top = max(0, y0 - pad)
        box = _chip(rgb[top:y1 + pad, x0:x1])
        if box is None:
            out.append(_clean_cell(g[max(0, y0 - int(tall * 0.35)):y1 + int(tall * 0.35), x0:x1], scale))
            continue
        a, b, c, d = box
        out.append(_clean_cell(g[top + c + 1:top + d - 1, x0 + a + 2:x0 + b - 2], scale))
    return out


def _read_column(tesseract: str, g: np.ndarray, x0: int, x1: int, bands: list[tuple[int, int]], tall: float,
                 kind: str, workdir: str, cells: list[np.ndarray | None] | None = None) -> list[list[Word] | None]:
    """The words of one column's cells: all cells stacked into one picture, read in one go. None for a cell that has
    something in it but nothing could be read from it."""
    scale = max(1.0, CELL_TEXT_PX / max(tall, 1))
    pad, gap = int(tall * 0.35), int(CELL_TEXT_PX * 1.2)
    if cells is None:
        cells = [_clean_cell(g[max(0, y0 - pad):y1 + pad, x0:x1], scale) for y0, y1 in bands]
    width = max((c.shape[1] for c in cells if c is not None), default=0)
    out: list[list[Word] | None] = [[] for _ in bands]
    if not width:
        return out
    stack, where = [], []
    y = gap
    for i, c in enumerate(cells):
        if c is None:
            continue
        block = np.full((c.shape[0], width + 2 * gap), 255, np.uint8)
        block[:, gap:gap + c.shape[1]] = c
        stack += [np.full((gap, width + 2 * gap), 255, np.uint8), block]
        where.append((i, y, y + c.shape[0]))
        y += c.shape[0] + gap
    stack.append(np.full((gap, width + 2 * gap), 255, np.uint8))
    words = _tesseract_words(tesseract, _gray_image(np.vstack(stack)), workdir, 6, _allowed(kind))
    for i, top, bottom in where:
        mine = sorted((w for w in words if top <= w.cy <= bottom), key=lambda w: w.x0)
        if not mine:   # one character on its own (a quantity of 1) can go unseen in a stack: that cell alone
            alone = np.full((cells[i].shape[0] + 2 * gap, cells[i].shape[1] + 2 * gap), 255, np.uint8)
            alone[gap:-gap, gap:-gap] = cells[i]
            mine = next((found for psm in (7, 8, 10)
                         if (found := _tesseract_words(tesseract, _gray_image(alone), workdir, psm, _allowed(kind)))),
                        [])
        out[i] = mine or None
    return out


# ---- 3. each reading, checked against what its column holds --------------------------------------------------------
_DIGIT_LOOKALIKES = str.maketrans({"O": "0", "o": "0", "D": "0", "l": "1", "I": "1", "|": "1", "i": "1", "S": "5",
                                   "B": "8", "Z": "2"})
_LETTER_LOOKALIKES = str.maketrans({"1": "l", "0": "o", "5": "s", "8": "B"})
_THOUSANDS_AS_STOPS = re.compile(r"\d{1,3}(\.\d{3})+\.\d+")    # "4.210.5": a thousands comma read as a full stop
_NUMBER =re.compile(r"^(\d{1,3}(,\d{3})+|\d+)(\.\d+)?$")
_COMMA_LAST = re.compile(r"^-?\d[\d.]*,\d+$")   # digits (and full stops), then one comma, then digits
_THOUSANDS_ONLY = re.compile(r"^-?\d{1,3}(,\d{3})+(\.\d+)?$")   # where a comma may be: "26,609.75"


def comma_decimal(text: str) -> bool:
    """A number written with a comma for its decimals, as TradingView does in some languages: "29.875,25" (a full stop
    before the comma) or "4100,25" (one or two digits after it). "25,600" reads as twenty-five thousand six hundred,
    and "26,60975" as a misread (its full stop lost), not as this."""
    t = str(text or "").replace(" ", "").replace("\xa0", "")
    if not _COMMA_LAST.fullmatch(t):
        return False
    head, _, tail = t.rpartition(",")
    return "." in head or len(tail) <= 2


def _closest(text: str, choices, cutoff=0.7) -> str | None:
    found = difflib.get_close_matches(text.lower(), [c.lower() for c in choices], 1, cutoff)
    return next(c for c in choices if c.lower() == found[0]) if found else None


def check_cell(kind: str, words: list[Word] | None, today: date) -> Cell:
    """The words read in a cell of a `kind` column -> the Cell, tidied where the mistake is certain, else marked.
    `words` is None when the cell has something in it that couldn't be read at all."""
    if words is None:
        return Cell("", f"something is there but couldn't be read: {CHECK}")
    text = " ".join(" ".join(w.text for w in words).split())
    unsure = min((w.conf for w in words), default=100.0) < SURE
    if not text:
        return Cell("")
    if kind in NUMBERS:
        t = text.replace(" ", "").translate(_DIGIT_LOOKALIKES).rstrip(".,")
        if _THOUSANDS_AS_STOPS.fullmatch(t):   # the only way to read it as a number, but still to be checked
            head, _, tail = t.rpartition(".")
            t, unsure = head.replace(".", ",") + "." + tail, True
        if comma_decimal(t):   # never read as another number: 29.875,25 is not 29.87525
            return Cell(text, COMMA_DECIMAL)
        if not _NUMBER.match(t):
            return Cell(text, f"doesn't read as a number: {CHECK}")
        return Cell(t, f"read with low confidence: {CHECK}" if unsure else "")
    if kind == "orderId":
        t = text.replace(" ", "").translate(_DIGIT_LOOKALIKES)
        if not re.fullmatch(r"\d{4,}", t):
            return Cell(text, f"doesn't read as an order number: {CHECK}")
        return Cell(t, f"read with low confidence: {CHECK}" if unsure else "")
    as_letters = text.translate(_LETTER_LOOKALIKES)   # "Se11" -> "Sell"
    if kind == "side":
        word = _closest(as_letters, list(SIDES.values()))
        return Cell(word, "") if word else Cell(text, f"isn't Buy or Sell: {CHECK}")
    if kind == "status":
        word = _closest(as_letters, STATUSES)
        return Cell(word, "") if word else Cell(text, f"isn't a status TradingView shows: {CHECK}")
    if kind == "type":
        return Cell(_closest(as_letters, TYPES, 0.75) or text, "")
    if kind == "symbol":
        tokens = re.findall(r"[A-Za-z0-9_!.:\-]{2,}", text)
        t = max((tok for tok in tokens if re.search(r"[A-Za-z]", tok)), key=len, default="")
        if not t:
            return Cell(text, f"doesn't read as a symbol: {CHECK}")
        # Only the symbol's own word counts (a stray letter from the coin icon doesn't), read inside its chip.
        unsure = min((w.conf for w in words if t in w.text or w.text in t and len(w.text) > 1),
                     default=0) < SYMBOL_SURE
        t = t.upper()      # TradingView's symbols are in capitals: a small "c" is a misread "C"
        t = re.sub(r":[-.,;:_]+(?=[A-Z0-9])", ":", t)   # "CME_MINI:-MNQZ2026": no symbol starts with a mark
        if ":" not in t:   # an exchange's colon read as a dash or a dot: "PEPPERSTONE-BTCUSD"
            t = re.sub(r"^([A-Z][A-Z_]{2,})[-;.,]([A-Z0-9])", r"\1:\2", t)
        if ":" not in t and "_" in t:   # "CME_MINEESH2027": an exchange name (they have the _) with its colon lost
            return Cell(t, RUN_TOGETHER)
        return Cell(t, f"read with low confidence: {CHECK}" if unsure else "")
    if kind == "placed":   # only for orders that never filled (unfilled_plan): never marked, so it never holds a row up
        return Cell(re.sub(r"\s*:\s*", ":", text), "")
    if kind == "time":
        from fill_review import parse_time_text
        if parse_time_text(text, today, False) is None:
            return Cell(text, f"doesn't read as a date and time: {CHECK}")
        return Cell(text, f"read with low confidence: {CHECK}" if unsure else "")
    return Cell(text, "")


def _suggest_symbols(pic: Picture):
    """A symbol whose colon was lost ("CME_MINISESH2027") is shown as another row of the picture spells it
    ("CME_MINI:ESH2027"), when exactly one does. It stays marked: the person still has to look."""
    col = pic.columns.get("symbol")
    if col is None:
        return
    spelled = {row[col].text for row in pic.rows if ":" in row[col].text}   # (marked or not: this one stays marked)
    for row in pic.rows:
        cell = row[col]
        if cell.doubt != RUN_TOGETHER:
            continue
        like = [s for s in spelled if s.replace(":", "") == cell.text
                or len(s) == len(cell.text) and s.split(":")[0] == cell.text[:s.index(":")]
                and s.split(":", 1)[1] == cell.text[s.index(":") + 1:]]
        if len(like) == 1:
            cell.text = like[0]
            cell.doubt = f"the exchange and the symbol ran together; shown as the other rows spell it: {CHECK}"


def _cross_check(pic: Picture):
    """What the rows have to agree with: a filled order shows a fill price; a stop order shows its stop price."""
    cols = pic.columns
    for row in pic.rows:
        def cell(kind):
            return row[cols[kind]] if kind in cols else None
        status, price, kind = cell("status"), cell("price"), cell("type")
        if status and price and FILLED.search(status.text) and not PARTIAL.search(status.text) and not price.text \
                and not price.doubt:
            price.doubt = f"the order is Filled but no fill price was read: {CHECK}"
        stop = cell("stopPrice")
        if kind and stop and re.fullmatch(r"stop( loss)?", kind.text, re.I) and not stop.text and not stop.doubt:
            stop.doubt = f"a stop order shows a stop price, but none was read: {CHECK}"
        for q in (cell("qty"), cell("filledQty")):
            if q and q.text and not q.doubt and parse_float(q.text) == 0 and q is cell("qty"):
                q.doubt = f"a quantity of 0: {CHECK}"


EXIT_TYPES = re.compile(r"^(take profit|stop loss)$", re.I)


def never_filled(pic: Picture) -> bool:
    """An Orders picture in which no order filled (all cancelled, or still working): there's no trade in it, only the
    one that was planned (unfilled_plan)."""
    cols = pic.columns
    return (not pic.error and not pic.activity and "status" in cols and bool(pic.rows)
            and not any(FILLED.search(row[cols["status"]].text) for row in pic.rows))


def unfilled_plan(pictures: list[Picture]) -> dict | None:
    """The trade the orders were for, when none of them filled: the latest entry order (one that isn't a take profit or
    a stop loss) and the take profit and stop loss placed with it (on the other side, numbered just after it). None when
    there's no entry order. The prices are what the orders asked for; nothing was bought or sold."""
    best = None
    for pic in pictures:
        if not never_filled(pic) or not {"side", "type"} <= pic.columns.keys():
            continue
        cols = pic.columns

        def text(row, kind):
            return row[cols[kind]].text if kind in cols else ""

        def number(row):
            digits = re.sub(r"\D", "", text(row, "orderId"))
            return int(digits) if digits else -1

        for row in pic.rows:
            kind, side = text(row, "type"), text(row, "side")
            if side not in ("Buy", "Sell") or EXIT_TYPES.match(kind) or not text(row, "symbol"):
                continue
            if best is None or number(row) > best[2]:
                best = (pic, row, number(row))
    if best is None:
        return None
    pic, entry, oid = best
    cols = pic.columns

    def text(row, kind):
        return row[cols[kind]].text if kind in cols else ""

    def price(t):
        return parse_float(t) if t else None

    stop_type = re.search(r"stop", text(entry, "type"), re.I)
    plan = {"symbol": text(entry, "symbol"), "side": text(entry, "side"), "type": text(entry, "type"),
            "qty": parse_float(text(entry, "qty")) if text(entry, "qty") else None,
            "entry": price(text(entry, "stopPrice") if stop_type else text(entry, "limitPrice"))
            or price(text(entry, "limitPrice")) or price(text(entry, "stopPrice")),
            "stop": price(text(entry, "stopLoss")), "target": price(text(entry, "takeProfit")),
            "placed": text(entry, "placed"), "status": text(entry, "status")}
    for row in pic.rows:
        n = re.sub(r"\D", "", text(row, "orderId"))
        if not EXIT_TYPES.match(text(row, "type")) or text(row, "side") in ("", plan["side"])                 or not (n and oid >= 0 and 0 < int(n) - oid <= 3):
            continue
        if text(row, "type").lower() == "take profit":
            plan["target"] = price(text(row, "limitPrice")) or plan["target"]
        else:
            plan["stop"] = price(text(row, "stopPrice")) or plan["stop"]
    counts: dict[str, int] = {}
    for p in pictures:
        if never_filled(p):
            for row in p.rows:
                status = p.rows and row[p.columns["status"]].text or "status not read"
                counts[status] = counts.get(status, 0) + 1
    plan["statuses"] = ", ".join(f"{n} {s}" for s, n in sorted(counts.items(), key=lambda kv: -kv[1]))
    return plan


def unfilled_note(plan: dict) -> str:
    """The line the trade's notes get: what was ordered, and that it never filled."""
    def money(v):
        return f"{v:,.2f}" if v is not None else ""
    parts = [f"{plan['side']} {plan['type'] or 'order'}".strip() + (f" at {money(plan['entry'])}" if plan["entry"] else "")]
    if plan["stop"] is not None:
        parts.append(f"stop loss {money(plan['stop'])}")
    if plan["target"] is not None:
        parts.append(f"take profit {money(plan['target'])}")
    when = f", placed {plan['placed']}" if plan.get("placed") else ""
    return (f"Order never filled ({plan['statuses']}): " + ", ".join(parts) + when
            + ". Nothing was bought or sold; the prices are what the orders asked for.")


def unfilled_values(plan: dict, zone: str, symbols: list[str]) -> dict:
    """What orders that never filled put in the trade form: your own symbol for their market (of `symbols`; else the
    market's root), the contract they name, what they asked for, a note that nothing filled, and when they were placed,
    moved from the picture's `zone` to your home zone (no date or time when that wasn't read)."""
    from fill_review import parse_time_text
    today = home_zone.today()
    root = symbol_root(plan["symbol"], today.year)
    contract = symbol_contract(plan["symbol"], root, today.year)
    values = {"symbol": next((s for s in symbols if journal_root(s) == root), root),
              "contract": contract if contract != root else "",
              "entry": plan["entry"], "stop": plan["stop"], "target": plan["target"], "contracts": plan["qty"],
              "note": unfilled_note(plan)}
    read = parse_time_text(plan.get("placed") or "", today, False)
    if read is not None:
        at = read[0]
        if at.tzinfo is None:
            at = at.replace(tzinfo=ZoneInfo(zone))
        at = at.astimezone(home_zone.info())
        values["date"], values["time"] = at.date(), at.strftime("%H:%M")
    return values


def _fits_the_orders(pic: Picture):
    """Prices the orders around them rule out. A limit order never fills worse than its limit (a Buy at or below it, a
    Sell at or above). A bracket's take profit and stop loss sit on either side of its entry (the order just before
    them, on the other side): a Buy take profit below a Sell entry, its stop loss above. A price read two ways (see
    _read_again) keeps the one reading that fits and needs no checking. A single reading is only marked when it breaks
    the first rule: a stop may have been moved past the entry on purpose."""
    cols = pic.columns
    if not {"side", "type"} <= cols.keys():
        return

    def get(row, kind):
        return row[cols[kind]] if kind in cols else None

    def value(cell):
        return parse_float(cell.text) if cell is not None and cell.text and not cell.other else None

    def number(cell):
        digits = re.sub(r"\D", "", cell.text) if cell is not None else ""
        return int(digits) if digits else None

    rules: dict[int, list] = {}   # id(cell) -> [(fits(price), hard, why)]
    cells: dict[int, Cell] = {}

    def rule(cell, fits, hard, why):
        if cell is not None and cell.text:
            rules.setdefault(id(cell), []).append((fits, hard, why))
            cells[id(cell)] = cell

    for row in pic.rows:
        side, kind, status = get(row, "side").text, get(row, "type").text, get(row, "status")
        limit, fill = get(row, "limitPrice"), get(row, "price")
        if re.fullmatch(r"limit|take profit", kind, re.I) and status and FILLED.search(status.text) and side in SIDES.values():
            buy = side == "Buy"
            if (at := value(limit)) is not None:
                rule(fill, lambda p, at=at, buy=buy: p <= at if buy else p >= at, True,
                     f"a {side} limit order can't fill {'above' if buy else 'below'} its limit")
            if (paid := value(fill)) is not None:
                rule(limit, lambda p, paid=paid, buy=buy: paid <= p if buy else paid >= p, True,
                     f"a {side} limit order can't fill {'above' if buy else 'below'} its limit")
        if EXIT_TYPES.match(kind) and side in ("Buy", "Sell") and (oid := number(get(row, "orderId"))) is not None:
            entries = [e for e in pic.rows if get(e, "side").text not in ("", side) and not EXIT_TYPES.match(get(e, "type").text)
                       and (n := number(get(e, "orderId"))) is not None and 0 < oid - n <= 3]
            if len(entries) != 1:
                continue
            entry = entries[0]
            at = value(get(entry, "price")) or value(get(entry, "limitPrice")) or value(get(entry, "stopPrice"))
            if at is None:
                continue
            own = limit if kind.lower() == "take profit" else get(row, "stopPrice")
            above = (kind.lower() == "take profit") == (side == "Sell")   # a long's take profit, a short's stop loss
            rule(own, lambda p, at=at, above=above: p > at if above else p < at, False,
                 f"a {side} {kind.lower()} sits {'above' if above else 'below'} its entry ({get(entry, 'side').text} at "
                 f"{at:,.2f})")

    for key, said in rules.items():
        cell = cells[key]
        if cell.checked:
            continue
        readings = [t for t in dict.fromkeys((cell.text, cell.other)) if t]
        fitting = [t for t in readings if (p := parse_float(t)) is not None and all(fits(p) for fits, _, _ in said)]
        if cell.other:
            if len(fitting) == 1:
                cell.text, cell.other, cell.doubt = fitting[0], "", ""
        elif not cell.doubt and (broken := [why for fits, hard, why in said
                                            if hard and not ((p := parse_float(cell.text)) is not None and fits(p))]):
            cell.doubt = f"{broken[0]}: {CHECK}"


def parse_float(text: str) -> float | None:
    """'4,210.5' -> 4210.5. A comma anywhere but between thousands ('29.875,25', '26,60975') is None, never a wrong
    number."""
    if "," in str(text) and not _THOUSANDS_ONLY.fullmatch(str(text).strip()):
        return None
    try:
        return float(str(text).replace(",", ""))
    except ValueError:
        return None


# ---- the whole picture ---------------------------------------------------------------------------------------------
def read_picture(img: QImage, label: str, today: date | None = None) -> Picture:
    """A screenshot -> the table in it, every cell checked. `error` says why nothing could be read."""
    pic = Picture(label, img)
    tesseract = find_tesseract()
    if not tesseract:
        pic.error = TESSERACT_MISSING
        return pic
    if img.isNull():
        pic.error = "This file isn't a picture that can be opened."
        return pic
    try:
        load_numpy()
    except NumpyMissing as e:   # Windows wouldn't let numpy open: only reading screenshots needs it
        pic.error = str(e)
        return pic
    today = today or home_zone.today()   # the journal's own day, as everywhere else (a cell without a date is today's)
    g = _luminance(img)
    first_scale = 2.0 if img.height() < 1800 else 1.0
    with tempfile.TemporaryDirectory(prefix="tj-orders-shot-") as workdir:
        page = _gray_image(255 - g).scaled(int(img.width() * first_scale), int(img.height() * first_scale),
                                          Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        words = [Word(w.text, w.conf, int(w.x0 / first_scale), int(w.y0 / first_scale), int(w.x1 / first_scale),
                      int(w.y1 / first_scale)) for w in _tesseract_words(tesseract, page, workdir, 11)]
        lines = _lines(words)
        at = _header_line(lines)
        if at < 0:
            at = _header_again(tesseract, g, lines, workdir)
        if at < 0:
            pic.error = NOT_ENGLISH if looks_foreign(lines) else NO_TABLE
            return pic
        groups = _header_groups(lines[at])
        pic.headers = [header_text(" ".join(w.text for w in grp)) for grp in groups]
        tall = float(np.median([w.y1 - w.y0 for w in lines[at]]))
        pic.view = _orders_view(lines, at) or _selected_tab_view(tesseract, g, lines[at], tall, workdir)
        left = max(0, int(groups[0][0].x0 - tall * 2))
        right = groups[-1][-1].x1 + tall * 4
        edges = [left] + [int((a[-1].x1 + b[0].x0) / 2) for a, b in zip(groups, groups[1:])]
        header_bottom = max(w.y1 for w in lines[at])
        # The last column goes as far right as its text does (an Activity log's Text is long), word by word: a gap
        # wider than three letters' height is the end of the panel.
        for line in lines[at + 1:]:
            reach = None
            for w in (w for w in line if w.x0 >= edges[-1]):
                if reach is not None and w.x0 - reach > tall * 3:
                    break
                if reach is None and w.x0 - groups[-1][-1].x1 > tall * 4:
                    break
                reach = max(reach or 0, w.x1)
            right = max(right, (reach or 0) + tall)
        right = min(img.width(), int(right))
        edges.append(right)
        pic.span, pic.edges = (left, right), edges
        pic.header_band = (min(w.y0 for w in lines[at]), header_bottom)
        # The table's rows: the lines under the header that have text in two columns or more.
        for line in lines[at + 1:]:
            inside = [w for w in line if left <= w.cx <= right and w.conf > 30 and w.y0 > header_bottom
                      and w.y1 - w.y0 <= tall * 1.6]   # not an icon read as a letter: it would make the row too tall
            columns = {next(i for i in range(len(groups)) if w.cx <= edges[i + 1]) for w in inside}
            if len(columns) >= 2:
                pic.bands.append((min(w.y0 for w in inside), max(w.y1 for w in inside)))
        kinds = {i: k for k, i in map_columns(pic.headers).items()}
        if pic.activity:
            kinds.update({i: "time" if re.fullmatch(r"time", h, re.I) else "text" for i, h in enumerate(pic.headers)})
        rgb = to_array(img)
        readings = [_read_column(tesseract, g, edges[i], edges[i + 1], pic.bands, tall, kinds[i], workdir,
                                 _symbol_cells(rgb, g, edges[i], edges[i + 1], pic.bands, tall)
                                 if kinds[i] == "symbol" else None)
                    if i in kinds else [[] for _ in pic.bands] for i in range(len(pic.headers))]
    pic.rows = [[check_cell(kinds.get(i, ""), readings[i][r], today) if i in kinds else Cell("")
                 for i in range(len(pic.headers))] for r in range(len(pic.bands))]
    with tempfile.TemporaryDirectory(prefix="tj-orders-shot-") as workdir:
        _read_again(tesseract, g, pic, kinds, tall, today, workdir)
    _suggest_symbols(pic)
    _cross_check(pic)
    _fits_the_orders(pic)
    return pic


def _read_again(tesseract: str, g: np.ndarray, pic: Picture, kinds: dict[int, str], tall: float, today: date,
                workdir: str):
    """Every price, and any number or order number read with low confidence, is read once more: that cell on its
    own, larger. When the two readings are exactly the same it stands. When they differ (a 5 and a 9 are the usual
    pair, at either size, so a third reading wouldn't settle it), both are kept and the cell is marked: the orders
    around it may still tell which one is right (_fits_the_orders). (Long prices such as 27,453.25 are often right but
    low in confidence, and Tesseract can be sure of a wrong digit: 26,554.00 read as 26,954.00 with no doubt. A sure
    quantity or order number isn't read again: a lone "0" or a 12-digit number enlarged reads worse, not better.)"""
    gap = int(CELL_TEXT_PX * 1.2)

    def alone(r: int, i: int, kind: str, size: float) -> Cell | None:
        y0, y1 = pic.bands[r]
        pad = int(tall * 0.35)
        cell = _clean_cell(g[max(0, y0 - pad):y1 + pad, pic.edges[i]:pic.edges[i + 1]],
                           max(1.0, CELL_TEXT_PX * size / max(tall, 1)))
        if cell is None:
            return None
        framed = np.full((cell.shape[0] + 2 * gap, cell.shape[1] + 2 * gap), 255, np.uint8)
        framed[gap:-gap, gap:-gap] = cell
        return check_cell(kind, _tesseract_words(tesseract, _gray_image(framed), workdir, 7, _allowed(kind)), today)

    for r, row in enumerate(pic.rows):
        for i, cell in enumerate(row):
            kind = kinds.get(i)
            unsure = cell.doubt.startswith("read with low confidence")
            if kind not in NUMBERS and kind != "orderId" or not cell.text or cell.doubt and not unsure                     or not unsure and kind not in PRICES:
                continue
            again = alone(r, i, kind, 1.5)
            if again is None:
                continue
            if again.text == cell.text:
                cell.doubt = ""
                continue
            if again.text and parse_float(again.text) is not None:
                cell.other = again.text   # which of the two is right: see _fits_the_orders
            if not unsure:
                cell.doubt = f"read differently at another size: {CHECK}"

def cross_check_pictures(pictures: list[Picture]):
    """The same order in two pictures must read the same: where it doesn't, both readings are marked."""
    seen: dict[str, tuple[Picture, list[Cell]]] = {}
    for pic in pictures:
        cols = pic.columns
        if pic.activity or "orderId" not in cols:
            continue
        for row in pic.rows:
            oid = row[cols["orderId"]].text
            if not oid:
                continue
            if oid in seen:
                other_pic, other = seen[oid]
                other_cols = other_pic.columns
                for kind in ("side", "qty", "filledQty", "price", "status", "time", "stopPrice", "limitPrice"):
                    if kind in cols and kind in other_cols:
                        a, b = row[cols[kind]], other[other_cols[kind]]
                        if a.text and b.text and a.text != b.text and not (a.checked and b.checked):
                            why = f"order {oid} reads differently in another picture: {CHECK}"
                            a.doubt, b.doubt = a.doubt or why, b.doubt or why
            else:
                seen[oid] = (pic, row)


# ---- 4. the message fill_review.parse_payload reads ------------------------------------------------------------------
def activity_events(headers: list[str], rows: list[list[str]]) -> dict[str, dict[str, str]]:
    """The Activity log's rows -> {order number: {"filled": when it filled or "", "last": its last event}}."""
    at = next((i for i, h in enumerate(headers) if re.fullmatch(r"time", h.strip(), re.I)), -1)
    said = next((i for i, h in enumerate(headers) if re.fullmatch(r"text", h.strip(), re.I)), -1)
    events: dict[str, dict[str, str]] = {}
    if at < 0 or said < 0:
        return events
    for cells in rows:
        time, text = " ".join(cells[at].split()), " ".join(cells[said].split())
        m = EVENT_ORDER.match(text)
        if not time or not m:
            continue
        e = events.setdefault(m.group(1), {"filled": "", "last": ""})
        if EVENT_FILLED.search(text) and time > e["filled"]:
            e["filled"] = time
        if time > e["last"]:
            e["last"] = time
    return events


def with_event_times(headers: list[str], rows: list[list[str]], events) -> tuple[list[str], list[list[str]]]:
    """An Orders table with no time column gets one from the Activity log, by order number."""
    cols = map_columns(headers)
    if not events or "time" in cols or "orderId" not in cols:
        return headers, rows
    timed = []
    for cells in rows:
        e = events.get(cells[cols["orderId"]].strip())
        timed.append(cells + [(e["filled"] or e["last"]) if e else ""])
    return headers + [ADDED_TIME], timed


def read_table(label: str, headers: list[str], rows: list[list[str]], doubts: list[str]) -> dict:
    """One table's fills, orders and skipped rows. `doubts`: per row,
    why it can't be relied on ("" = it can): such a row is skipped, with its reason and symbol."""
    cols = map_columns(headers)
    table = {"label": label, "headers": headers, "columns": cols, "rows": len(rows), "used": False, "why": "",
             "fills": [], "orders": [], "skipped": [], "empty": 0, "cellCounts": {str(len(headers)): len(rows)}}
    if "symbol" in cols and "side" in cols and any(k in cols for k in ORDER_PRICE_COLUMNS):
        for r, cells in enumerate(rows):
            if doubts[r]:
                continue
            order = {"table": label, "row": r, **{k: cells[cols[k]] for k in ORDER_FIELDS if k in cols}}
            if order.get("symbol") and order.get("side"):
                table["orders"].append(order)
    qty_col = cols.get("filledQty", cols.get("qty"))
    missing = [k for k in FILL_NEEDS if k not in cols] + (["quantity"] if qty_col is None else [])
    if missing:
        table["why"] = "no " + ", ".join(missing) + " column"
        return table
    table["used"] = True
    for r, cells in enumerate(rows):
        if not any(cells):
            table["empty"] += 1
            continue
        symbol = cells[cols["symbol"]]
        if doubts[r]:
            table["skipped"].append({"row": r, "code": "unread", "why": doubts[r], **({"symbol": symbol} if symbol
                                                                                     else {})})
            continue
        status = cells[cols["status"]] if "status" in cols else ""
        if status and NOT_FILLED.search(status) and not PARTIAL.search(status):
            filled = parse_float(cells[cols["filledQty"]]) if "filledQty" in cols else None
            if filled == 0 or (filled is None and (re.fullmatch(r"price", headers[cols["price"]], re.I)
                                                    or not re.search(r"[1-9]", cells[cols["price"]]))):
                continue
            if filled is None:
                table["skipped"].append({"row": r, "code": "unknown-qty", "symbol": symbol,
                                         "why": f"{symbol} {cells[cols['side']]} is \"{status}\" but shows a fill "
                                                "price, and there is no Filled Qty column to say how much of it filled"})
                continue
        elif status:
            if not FILLED.search(status):
                continue
            if PARTIAL.search(status) and "filledQty" not in cols:
                table["skipped"].append({"row": r, "code": "unknown-qty" if ENDED.search(status) else "partial",
                                         "symbol": symbol, "why": f"{symbol} {cells[cols['side']]} is \"{status}\" and "
                                         "the table has no Filled Qty column, so how much of it filled can't be read"})
                continue
        fill = {"symbol": symbol, "side": cells[cols["side"]], "qty": cells[qty_col], "price": cells[cols["price"]],
                "time": cells[cols["time"]], "status": status, "table": label, "row": r}
        if "orderId" in cols:
            fill["orderId"] = cells[cols["orderId"]]
        if not fill["symbol"] and not fill["price"]:
            table["empty"] += 1
            continue
        if not status and (not re.search(r"\d", fill["price"]) or
                           ("filledQty" in cols and (not re.search(r"\d", fill["qty"]) or parse_float(fill["qty"]) == 0))):
            continue
        table["fills"].append(fill)
    return table


def merge(tables: list[dict]) -> tuple[list[dict], list[dict]]:
    """The fills and orders of every table, each sent once (the same order shown in two pictures is one order)."""
    seen: dict[str, set[str]] = {}
    fills = []
    for t in tables:
        if not t["used"]:
            continue
        for f in t["fills"]:
            key = "|".join(str(f.get(k, "")) for k in ("symbol", "side", "qty", "price", "time", "orderId"))
            where = seen.setdefault(key, set())
            if f.get("orderId") and where and t["label"] not in where:
                continue
            where.add(t["label"])
            fills.append(f)
    keys, orders = set(), []
    for t in tables:
        for o in t["orders"]:
            key = "|".join(str(o.get(k, "")) for k in ("orderId", "symbol", "side", "type", "status", "time",
                                                       "limitPrice", "stopPrice"))
            if o.get("orderId") and key in keys:
                continue
            keys.add(key)
            orders.append(o)
    return fills, orders


def payload(pictures: list[Picture], zone: str, now: datetime | None = None) -> dict:
    """The pictures -> the message fill_review.parse_payload reads."""
    now = now or datetime.now(timezone.utc)
    logs = [p for p in pictures if p.activity and not p.error]
    events: dict[str, dict[str, str]] = {}
    for p in logs:
        for oid, e in activity_events(p.headers, [[c.text for c in row] for row in p.rows]).items():
            mine = events.setdefault(oid, {"filled": "", "last": ""})
            mine["filled"], mine["last"] = max(mine["filled"], e["filled"]), max(mine["last"], e["last"])
    tables = []
    for p in pictures:
        if p.error or p.activity:
            continue
        rows = [[c.text for c in row] for row in p.rows]
        doubts = ["; ".join(f"{p.headers[i]} “{c.text}” {c.open_doubt}" for i, c in enumerate(row) if c.open_doubt)
                  for row in p.rows]
        headers, rows = with_event_times(p.headers, rows, events)
        tables.append(read_table(p.label, headers, rows, doubts))
    fills, orders = merge(tables)
    views = {p.view for p in pictures if p.view}
    return {
        "source": "screenshot",
        "fills": fills,
        "orders": orders,
        "tables": [{"table": t["label"], "headers": t["headers"], "columns": t["columns"], "rows": t["rows"],
                    "used": t["used"], "note": t["why"], "fills": len(t["fills"]), "orders": len(t["orders"]),
                    "empty": t["empty"], "cellCounts": t["cellCounts"], "skipped": t["skipped"]} for t in tables],
        "settled": True,
        "ordersFilter": next(iter(views)) if len(views) == 1 else ("" if not views else
                                                                     next(v for v in views if v.lower() != "all")),
        "timeZone": {"kind": "iana", "name": zone},
        "locale": "",
        "readAt": now.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
    }


def needs_activity_log(pictures: list[Picture]) -> bool:
    """An Orders picture with no fill time and no Activity log to take the times from (paper trading)."""
    has_log = any(p.activity and not p.error for p in pictures)
    return not has_log and any(not p.error and not p.activity and "time" not in p.columns for p in pictures)
