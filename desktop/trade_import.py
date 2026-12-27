"""CSV trade import: turns a broker's export file into journal trades. No UI here (import_view.py shows it).

  1. read_table        the file -> header + rows (BOM, comma / semicolon / tab, quoted cells, empty rows)
  2. detect_format     which export it is, by its header row (never by file name or column position)
  3. parse             rows -> fills (one buy or sell each), with every time converted to the journal's time
  4. build             fills -> trades: per account and contract, from flat to flat again
                       (contracts = the biggest position held, entry / exit = size-weighted averages)
  5. mark_duplicates   which of those are already in the journal
  6. save              the ticked ones, through Database.save_trade + add_trade_fills: the same path a trade
                       typed by hand or created by the fill review takes

Formats it reads without asking anything (headers confirmed against real export files, Dec 2026):
  Tradovate   Fills, Orders, Performance and Position History reports ("Download CSV" on the Reports screen)
  DeepCharts  Strategy Report > Export CSV   (Symbol;Quantity;Entry DT;Entry Price;Exit DT;Exit Price;ProfitLoss)
Anything else goes through the column mapping (Generic CSV), which is remembered per header row.

What a CSV can't know is left blank: strategy, notes, screenshots. The stop loss, take profit and risk are only
filled in when the file itself holds them: a Tradovate Orders report lists the stop and limit orders around each
trade (see order_match.py, which decides which order belongs to which trade and refuses the ones it can't tell).
The Orders report can also be picked together with the Fills report: then the trades come from the Fills report alone
and the Orders report is only read for stops and targets (sort_files, _orders_beside).
A trade that is in the journal already can get its missing stop loss, take profit and risk from an Orders report too
(exact_link, plan_update, apply_updates): only what is blank, and only when every order number agrees.
Imported trades get the "Imported" tag so they are easy to find and finish.
"""
from __future__ import annotations

import csv
import io
import json
import re
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import closing
import contracts
import home_zone
import order_match as om
import tracking
import trade_exits
from config import DATA_DIR, FILL_POINT_VALUES, fmt_num, money, risk_reward
from contracts import journal_root, same_market, symbol_contract, symbol_root
from fill_review import (
    ORDER_LONG_DIGITS, Linked, journal_links, journal_symbol, known_positions, last_seen_open, same_half, trade_words,
)
from order_match import apart_words, row_words
from positions import EPS, Position, average, walk
from sources import IMPORTED_NAME as TAG_NAME, IMPORTED_SETTING as TAG_SETTING, import_tag_id

SOURCES = {"tradovate": "Tradovate", "deepcharts": "DeepCharts", "generic": "Generic CSV"}

MAPPINGS_SETTING = "import_generic_mappings"   # {header signature: mapping}, so a file like last time needs no mapping
ACCOUNTS_SETTING = "import_accounts"           # {account name in the file: journal account id}
MAX_ROWS = 200_000

# Duplicates: a journal trade in the same market whose entry is this close to an imported one is "probably the same".
DUPLICATE_MINUTES = 15
DUPLICATE_PRICE = 0.002   # ...as long as the entry prices agree within 0.2 % (when both are known)
ORDER_SECONDS = 600       # the same order number only counts when the two fills are this close in time
ZONE_HOURS = 26           # the furthest apart two clocks can put the same moment (UTC-12 to UTC+14)
FEES_PER_CONTRACT = 5.0   # dollars: commissions and fees for one contract, in and out, stay under this


class CsvError(Exception):
    """The file can't be imported at all; the message is shown to the user as it is."""


# ---- 1. reading the file ---------------------------------------------------------------------------------

@dataclass
class Row:
    line: int                    # line number in the file, 1 = the header
    cells: dict[str, str]        # lower-cased header -> trimmed cell
    text: str                    # the row as it was, for "couldn't read this row"

    def get(self, *names: str) -> str:
        """The first of these columns that has something in it."""
        for n in names:
            v = self.cells.get(n.lower(), "")
            if v:
                return v
        return ""


@dataclass
class Problem:
    line: int
    reason: str
    text: str = ""
    account: str = ""            # when the row could still be placed: whose fill it was,
    symbol: str = ""             # of which contract,
    at: datetime | None = None   # and when (the trades of that contract around it can't be trusted)
    until: datetime | None = None   # a paired row (an entry and an exit): open from `at` until then


@dataclass
class Table:
    headers: list[str]
    rows: list[Row]
    delimiter: str = ","
    bom: bool = False
    problems: list[Problem] = field(default_factory=list)   # rows with the wrong number of columns
    name: str = ""
    modified: float | None = None   # the file's modified time (when it was downloaded), seconds since 1970

    @property
    def keys(self) -> set[str]:
        return {h.lower() for h in self.headers}

    @property
    def signature(self) -> str:
        return "|".join(h.lower() for h in self.headers)


def _decode(data: bytes) -> tuple[str, bool]:
    if data[:3] == b"\xef\xbb\xbf":
        return data[3:].decode("utf-8", "replace"), True
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16", "replace"), True
    try:
        return data.decode("utf-8"), False
    except UnicodeDecodeError:
        return data.decode("cp1252", "replace"), False


def _delimiter(lines: list[str]) -> str:
    """The separator the file uses: the one found most in any of its first lines (a quoted comma doesn't count)."""
    best, most = ",", 0
    for line in lines[:10]:
        bare = re.sub(r'"[^"]*"', "", line)
        for d in (",", ";", "\t", "|"):
            if bare.count(d) > most:
                best, most = d, bare.count(d)
    return best


def read_table(source, name: str = "") -> Table:
    """A CSV file (path, bytes or text) -> Table. Raises CsvError when there is nothing to read."""
    modified = None
    if isinstance(source, (str, Path)) and not (isinstance(source, str) and "\n" in source):
        path = Path(source)
        try:
            data = path.read_bytes()
            modified = path.stat().st_mtime
        except OSError as e:
            raise CsvError(f"Couldn’t open the file: {e.strerror or e}") from e
        name = name or path.name
    elif isinstance(source, bytes):
        data = source
    else:
        data = str(source).encode("utf-8")
    if data[:4] in (b"PK\x03\x04", b"%PDF") or data[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        raise CsvError("This isn’t a CSV file (it looks like an Excel workbook or a PDF). "
                       "Export it again as CSV and pick that file.")
    text, bom = _decode(data)
    text = text.replace("\x00", "").lstrip("\ufeff")
    first = [ln for ln in re.split(r"\r\n|\r|\n", text[:20000]) if ln.strip(" \t,;|")][:12]
    if not first:
        raise CsvError("The file is empty: there is nothing in it to import.")
    delimiter = None
    if m := re.fullmatch(r"sep=(.)", first[0].strip(" \r\n"), re.I):   # Excel's "sep=;" first line
        delimiter = m.group(1)
    delimiter = delimiter or _delimiter(first)
    # Only CR / LF end a line (str.splitlines would also cut at characters that can sit inside a cell).
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    found: list[tuple[int, list[str]]] = []
    try:
        for cells in reader:
            if any(c.strip() for c in cells):   # empty rows, and rows of only separators, are skipped
                found.append((reader.line_num, cells))
                if len(found) > MAX_ROWS + 12:
                    raise CsvError(f"The file has more than {MAX_ROWS:,} rows, which is more than this import handles.")
    except csv.Error as e:
        raise CsvError(f"The file can’t be read as CSV (line {reader.line_num}: {e}). "
                       "Export it again and pick that file.") from e
    if found and len(found[0][1]) <= 2 and found[0][1][0].strip().lower().startswith("sep="):
        found.pop(0)
    if not found:
        raise CsvError("The file is empty: there is nothing in it to import.")

    def width(cells: list[str]) -> int:
        n = len(cells)
        while n and not cells[n - 1].strip():
            n -= 1
        return n

    def names(cells: list[str]) -> bool:
        return not any(parse_number(c) is not None or parse_datetime(c) is not None for c in cells)

    # A title line or two above the real header ("Trade History Report"): the header is the first of the top lines
    # that is as wide as most rows. A line with a number or a date in it is a row of data, never the header.
    widths = [width(c) for _line, c in found[:200]]
    usual = max(set(widths), key=lambda w: (widths.count(w), w))
    start = next((i for i, w in enumerate(widths[:10]) if w == usual and w >= 2 and names(found[i][1])), 0)
    if widths[0] >= usual or widths.count(usual) < 2:
        start = 0
    header_line, header_cells = found[start]
    headers: list[str] = []
    for c in header_cells[:width(header_cells)]:
        h, n = c.strip().lstrip("\ufeff"), 2
        base = h
        while h.lower() in {x.lower() for x in headers}:   # the same name twice: "Price", "Price (2)"
            h = f"{base} ({n})"
            n += 1
        headers.append(h)
    if len(headers) < 2:
        raise CsvError("This doesn’t look like a CSV export: its first line has no columns "
                       "(no commas, semicolons or tabs).")
    rows: list[Row] = []
    problems: list[Problem] = []
    for line, cells in found[start + 1:]:
        while len(cells) > len(headers) and not cells[-1].strip():   # a trailing separator
            cells.pop()
        raw = delimiter.join(cells)
        # Many exporters leave out the empty cells at the end of a row ("..., 200" under a header that ends in Comment):
        # those are empty. A row with half the columns or fewer is something else (a total, a note, a broken line).
        if len(headers) / 2 < len(cells) < len(headers):
            cells = cells + [""] * (len(headers) - len(cells))
        if len(cells) != len(headers):
            problems.append(Problem(line, f"has {len(cells)} column{'s' * (len(cells) != 1)}, "
                                          f"the header has {len(headers)}", raw))
            continue
        rows.append(Row(line, {h.lower(): c.strip() for h, c in zip(headers, cells)}, raw))
    if not rows and not problems:
        raise CsvError("The file has a header row but no rows under it, so there are no trades to import.")
    return Table(headers, rows, delimiter, bom, problems, name, modified)


# ---- numbers and times -------------------------------------------------------------------------------------

def parse_number(text, decimal_comma: bool = False) -> float | None:
    """'29,875.25' / '$(400.00)' / '−12.5' / '25746,5' / '1.234,50' / '"$1,200.00"' -> float; None if it isn't a number.
    decimal_comma: the file writes decimals with a comma (then '1.234' is one thousand two hundred and thirty-four)."""
    if isinstance(text, (int, float)):
        return float(text)
    s = str(text or "").strip().replace("−", "-").replace("\xa0", "").replace(" ", "").replace("'", "")
    s = re.sub(r"[$€£¥]", "", s)
    s = re.sub(r"^(?:USD|AUD|EUR|GBP)|(?:USD|AUD|EUR|GBP)$", "", s, flags=re.I)
    if not s:
        return None
    negative = False
    if s.startswith("(") and s.endswith(")"):
        negative, s = True, s[1:-1]
    if s.endswith("-"):
        negative, s = True, s[:-1]
    if s[:1] in "+-":
        negative, s = negative or s[0] == "-", s[1:]
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")   # 1.234,50
        else:
            s = s.replace(",", "")                     # 1,234.50
    elif "," in s:
        if decimal_comma:
            if s.count(",") > 1:
                return None
            s = s.replace(",", ".")
        elif re.fullmatch(r"\d{1,3}(,\d{3})+", s):
            s = s.replace(",", "")                     # 29,875
        elif s.count(",") == 1:
            s = s.replace(",", ".")                    # 25746,5
        else:
            return None
    elif "." in s:
        if decimal_comma and re.fullmatch(r"\d{1,3}(\.\d{3})+", s):
            s = s.replace(".", "")                     # 1.234 in a comma-decimal file
        elif s.count(".") > 1:
            if not re.fullmatch(r"\d{1,3}(\.\d{3})+", s):
                return None
            s = s.replace(".", "")
    if not re.fullmatch(r"\d+(\.\d*)?|\.\d+", s):
        return None
    value = float(s)
    return -value if negative else value


def uses_decimal_comma(table: Table) -> bool:
    """True when the file's numbers use a comma for decimals (25746,5) and never a dot. Cells that could be either
    (1.250, 47,123: one thousand or a decimal?) settle nothing; only clear ones count."""
    comma = dot = 0
    for row in table.rows[:500]:
        for cell in row.cells.values():
            c = cell.replace(" ", "").replace("\xa0", "")
            if re.fullmatch(r"[-+(]?[$€£]?\d+(\.\d{3})*,(\d{1,2}|\d{4,})\)?", c):
                comma += 1
            elif re.fullmatch(r"[-+(]?[$€£]?\d+(,\d{3})*\.(\d{1,2}|\d{4,})\)?", c):
                dot += 1
    return comma > 0 and dot == 0


def parse_side(text) -> str | None:
    """Buy or sell, from the usual words. 'Close long' is a sell and 'cover' / 'close short' a buy; a cell that says
    both ('Buy/Sell') is not guessed."""
    t = re.sub(r"[\s_/-]+", " ", str(text or "")).strip().lower()
    if not t:
        return None
    closes = bool(re.search(r"\b(close|closing|exit|cover|covering)\b", t))
    if closes and re.search(r"\blong\b", t):
        return "sell"
    if closes and re.search(r"\bshort\b", t) or t in ("cover", "buy to cover", "btc"):
        return "buy"
    buy = t in ("b", "bot", "l") or bool(re.search(r"\b(buy|long|bought)\b", t))
    sell = t in ("s", "sld") or bool(re.search(r"\b(sell|short|sold)\b", t))
    if t in ("sell short", "short sell", "buy long"):
        return "sell" if "sell" in t else "buy"
    if buy == sell:
        return None
    return "buy" if buy else "sell"


@dataclass
class Stamp:
    at: datetime                 # as written (naive)
    offset: int | None = None    # minutes east of UTC when the text says so ("Z", "+11:00"), else None
    has_time: bool = True
    has_seconds: bool = True


_FIRST_YEAR, _LAST_YEAR = 1990, 2100   # 0001-01-01, 9999-12-31: a placeholder, not a trade date
_TIME = re.compile(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?(?:[.,](\d+))?\s*([AaPp])?\.?[Mm]?\.?\s*"
                   r"(Z|UTC|GMT|[+-]\d{1,2}(?::?\d{2})?)?$")
_YMD = re.compile(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?:[T,\s]+(.+))?$")
_DMY = re.compile(r"^(\d{1,2})[-/.](\d{1,2})[-/.](\d{4}|\d{2})(?:[T,\s]+(.+))?$")
_COMPACT = re.compile(r"^(\d{4})(\d{2})(\d{2})(?:[T\s-]?(\d{2}):?(\d{2})(?::?(\d{2}))?)?$")
_MDY_NAME = re.compile(r"^([A-Za-z]{3,9})\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})(?:[,\s]+(.+))?$")
_DMY_NAME = re.compile(r"^(\d{1,2})(?:st|nd|rd|th)?[\s-]+([A-Za-z]{3,9})\.?,?[\s-]+(\d{4}|\d{2})(?:[,\s]+(.+))?$")


def parse_clock(text: str) -> tuple[int, int, int, int | None, bool] | None:
    """'9:31:05 PM' / '17:35:22.186' / '14:03:49.642Z' -> (hour, minute, second, offset minutes or None, had seconds)."""
    m = _TIME.match(" ".join(str(text or "").split()))
    if not m:
        return None
    h, mi, s = int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)
    if m.group(5):
        if not 1 <= h <= 12:
            return None
        h = h % 12 + (12 if m.group(5).lower() == "p" else 0)
    if h > 23 or mi > 59 or s > 59:
        return None
    offset = None
    z = (m.group(6) or "").upper()
    if z in ("Z", "UTC", "GMT"):
        offset = 0
    elif z:
        zm = re.fullmatch(r"([+-])(\d{1,2})(?::?(\d{2}))?", z)
        hours, minutes = int(zm.group(2)), int(zm.group(3) or 0)
        if minutes > 59 or hours * 60 + minutes > 840:
            return None   # no such UTC offset: nowhere is further than 14 hours from UTC
        offset = (hours * 60 + minutes) * (1 if zm.group(1) == "+" else -1)
    return h, mi, s, offset, m.group(3) is not None


def parse_datetime(text, day_first: bool = True) -> Stamp | None:
    """A date, with or without a time, in any of the usual shapes. `day_first` only matters for 01/02/2026."""
    t = " ".join(str(text or "").replace(" ", " ").split())
    if not t:
        return None
    if re.fullmatch(r"\d{10}|\d{13}", t):   # seconds / milliseconds since 1970 (UTC)
        at = datetime(1970, 1, 1) + timedelta(seconds=int(t) // (1000 if len(t) == 13 else 1))
        return Stamp(at, 0) if _FIRST_YEAR <= at.year <= _LAST_YEAR else None
    day, rest = None, None
    try:
        if m := _YMD.match(t):
            day, rest = date(int(m.group(1)), int(m.group(2)), int(m.group(3))), m.group(4)
        elif m := _DMY.match(t):
            a, b, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
            if len(m.group(3)) == 2:   # only a year written with two digits: 0001 is the year 1
                year += 2000
                if year > date.today().year + 1:
                    return None   # 26/12/31 is year/month/day, not a day in 2031: no trade is that far ahead
            if a > 12 or (day_first and b <= 12):
                day = date(year, b, a)
            else:
                day = date(year, a, b)
            rest = m.group(4)
        elif m := _COMPACT.match(t):
            day = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            rest = f"{m.group(4)}:{m.group(5)}:{m.group(6) or '00'}" if m.group(4) else None
        elif m := _MDY_NAME.match(t):
            day, rest = date(int(m.group(3)), contracts.MONTHS[m.group(1)[:3].lower()], int(m.group(2))), m.group(4)
        elif m := _DMY_NAME.match(t):
            year = int(m.group(3)) + (2000 if len(m.group(3)) == 2 else 0)
            day, rest = date(year, contracts.MONTHS[m.group(2)[:3].lower()], int(m.group(1))), m.group(4)
        else:   # the time first: "17:35:22 06/01/2026"
            head, _, tail = t.partition(" ")
            if tail and parse_clock(head) and not parse_clock(tail):
                return parse_datetime(f"{tail} {head}", day_first)
            return None
    except (ValueError, KeyError):
        return None
    if not _FIRST_YEAR <= day.year <= _LAST_YEAR:
        return None
    if not rest:
        return Stamp(datetime.combine(day, datetime.min.time()), None, False, False)
    clock = parse_clock(rest)
    if not clock:
        return None
    h, mi, s, offset, seconds = clock
    return Stamp(datetime(day.year, day.month, day.day, h, mi, s), offset, True, seconds)


def _settling_dates(values) -> tuple[int | None, int | None]:
    """Where 01/02/2026-style dates show which way round they are: the place in `values` of the first one that can
    only be day first (25/04/2026), and of the first that can only be month first (04/25/2026)."""
    day_first = month_first = None
    for i, v in enumerate(values):
        m = _DMY.match(" ".join(str(v or "").split()))
        if not m:
            continue
        a, b = int(m.group(1)), int(m.group(2))
        if a > 12 >= b and day_first is None:
            day_first = i
        if b > 12 >= a and month_first is None:
            month_first = i
    return day_first, month_first


def detect_day_first(values) -> bool | None:
    """Whether 01/02/2026-style dates in a column are day first: True / False, or None when nothing settles it."""
    day_first, month_first = _settling_dates(values)
    if (day_first is None) == (month_first is None):
        return None
    return day_first is not None


# ---- time zones ----------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Zone:
    """The clock a file's times are written in."""
    name: str = ""          # an IANA zone ("Australia/Sydney"), or "" for a fixed offset
    minutes: int = 0        # the fixed offset east of UTC, when name is ""
    why: str = ""           # how the journal knows, shown on the preview
    assumed: bool = False   # nothing in the file says so: it is the journal's own zone, taken as a start

    def tzinfo(self):
        return _zone_info(self.name) if self.name else timezone(timedelta(minutes=self.minutes))

    @property
    def label(self) -> str:
        if self.name:
            return home_zone.label(self.name)
        return offset_label(self.minutes)

    @property
    def key(self) -> str:
        return self.name or f"offset:{self.minutes}"


UTC = Zone("UTC")


def offset_label(minutes: int) -> str:
    sign = "+" if minutes >= 0 else "−"
    return f"UTC{sign}{abs(minutes) // 60}:{abs(minutes) % 60:02d}" if minutes else "UTC"


def _zone_info(name: str) -> ZoneInfo:
    """The zone's rules, or a CsvError: a time is never converted on a guess (as UTC, or not at all)."""
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError) as e:
        label = home_zone.ZONE_NAMES.get(name, name)
        raise CsvError(f"The times in this file can’t be converted, so it can’t be imported: the time zone “{label}” "
                       "can’t be loaded (it is unknown, or this PC’s time-zone data is missing). The file itself is "
                       "fine. If you chose this zone in the “Times in the file” box, choose another one there; if "
                       "not, the journal’s time-zone data has to be repaired before any file can be imported.") from e


def pc_offset_minutes(moment: float | None = None) -> int:
    """This PC's UTC offset in minutes, as it was at `moment` (seconds since 1970; default now)."""
    at = datetime.fromtimestamp(moment) if moment is not None else datetime.now()
    offset = at.astimezone().utcoffset()
    return int(offset.total_seconds() // 60) if offset is not None else 0


def pc_keeps_local_time(moment: float | None = None) -> bool:
    """True when this PC's clock is the journal's own zone: the same UTC offset at `moment` and in the
    middle of that year's summer and winter (Brisbane agrees with Sydney half the year, but never changes its clocks)."""
    local = home_zone.info()
    at = datetime.fromtimestamp(moment, local) if moment is not None else datetime.now(local)
    moments = [at] + [datetime(at.year, month, 15, 12, tzinfo=local) for month in (1, 7)]
    return all(pc_offset_minutes(m.timestamp()) == m.utcoffset() // timedelta(minutes=1) for m in moments)


def to_local(stamp: Stamp, zone: Zone) -> datetime:
    """A time as written in the file -> the journal's wall-clock time, the way the journal stores every time.
    Raises CsvError when a zone's rules can't be loaded."""
    if not stamp.has_time:
        return stamp.at   # a date with no time: keep the date as written
    tz = timezone(timedelta(minutes=stamp.offset)) if stamp.offset is not None else zone.tzinfo()
    return stamp.at.replace(tzinfo=tz).astimezone(home_zone.info()).replace(tzinfo=None)


def zone_choices(detected: Zone) -> list[Zone]:
    """What the preview's "Times in the file" box offers: the detected one first."""
    out = [detected]
    for name in dict.fromkeys((home_zone.name(), *home_zone.ZONE_NAMES)):
        if name != detected.name:
            out.append(Zone(name))
    return out


# ---- 2. which export is it? ----------------------------------------------------------------------------------

FORMATS = {
    "tradovate_fills": ("tradovate", "Tradovate · Fills report"),
    "tradovate_orders": ("tradovate", "Tradovate · Orders report"),
    "tradovate_performance": ("tradovate", "Tradovate · Performance report"),
    "tradovate_positions": ("tradovate", "Tradovate · Position History report"),
    "deepcharts": ("deepcharts", "DeepCharts · Strategy Report export"),
    "generic": ("generic", "Generic CSV"),
}
DEEPCHARTS_HEADERS = {"symbol", "quantity", "entry dt", "entry price", "exit dt", "exit price", "profitloss"}


def detect_format(table: Table) -> str | None:
    """The export this header row belongs to, or None (then the columns have to be mapped by hand)."""
    k = table.keys
    if {"fill id", "_timestamp", "b/s", "contract"} <= k or {"_id", "_timestamp", "_action", "_price", "contract"} <= k:
        return "tradovate_fills"
    if {"b/s", "fill time", "contract"} <= k and k & {"order id", "orderid"} and k & {"avgprice", "avg fill price"}:
        return "tradovate_orders"
    if {"symbol", "buyfillid", "sellfillid", "qty", "buyprice", "sellprice", "boughttimestamp", "soldtimestamp"} <= k:
        return "tradovate_performance"
    if {"contract", "buy fill id", "sell fill id", "paired qty", "buy price", "sell price", "bought timestamp",
            "sold timestamp"} <= k:
        return "tradovate_positions"
    if DEEPCHARTS_HEADERS <= k:
        return "deepcharts"
    return None


def not_trades_reason(table: Table) -> str:
    """A known export that holds no trades (so mapping its columns would be pointless), else ''."""
    if {"cash change type", "delta", "transaction id"} <= table.keys:
        return ("This is Tradovate's Cash History report: it lists fees, deposits and balances, not trades. "
                "Download the Fills report instead (Orders, Performance and Position History also work).")
    return ""


# ---- symbols ---------------------------------------------------------------------------------------------------

_EXCHANGES = r"(?:CME|CBOT|COMEX|NYMEX|GLOBEX|CME_MINI|COMEX_MINI|CBOT_MINI|NYM|CMX|CBT|ICE|EUREX)"


def clean_symbol(text: str) -> str:
    """A contract as other platforms write it -> the plain form: '/MNQZ26', '@MNQZ6', 'MNQZ6.CME', 'F.US.MGCZ26',
    'MNQ 12-26', 'MNQ DEC26', 'CME_MINI:MNQZ2026' -> 'MNQZ26' etc. Anything else comes back upper-cased, untouched."""
    t = str(text or "").strip().upper()
    t = t.split(":")[-1]
    t = re.sub(r"^[/@]", "", t)
    t = re.sub(r"^F\.US\.", "", t)
    t = re.sub(rf"[._]{_EXCHANGES}$", "", t)
    t = re.sub(r"_FUT(_.*)?$", "", t)
    if m := re.fullmatch(r"([A-Z0-9]{1,6})\s+(\d{1,2})[-/](\d{2}|\d{4})", t):   # MNQ 12-26
        if 1 <= int(m.group(2)) <= 12:
            return f"{m.group(1)}{contracts.MONTH_CODES[int(m.group(2)) - 1]}{m.group(3)}"
    if m := re.fullmatch(r"([A-Z0-9]{1,6})\s+([A-Z]{3})[A-Z]*\s*[-']?(\d{2}|\d{4})", t):   # MNQ DEC26, MNQ DEC 2026
        if m.group(2).lower() in contracts.MONTHS:
            return f"{m.group(1)}{contracts.MONTH_CODES[contracts.MONTHS[m.group(2).lower()] - 1]}{m.group(3)}"
    return t.replace(" ", "")


def split_contract(symbol: str, year: int) -> tuple[str, str]:
    """(root, contract): ('MNQ', 'MNQZ6') for a futures contract, (symbol, '') for anything else.
    'HK50', 'EU50' or 'SQ3' look like root + month code + year but aren't (contracts.believed)."""
    s = clean_symbol(symbol)
    if contracts.parse(s, year):
        found = contracts.believed(s, year)
        return (found[0], s) if found else (s, "")
    return symbol_root(s, year), ""


# ---- 3. rows -> fills ------------------------------------------------------------------------------------------

@dataclass
class Fill:
    """One buy or sell. Has what Database.add_trade_fills needs (key, symbol, side, qty, price, at, order_id)."""
    symbol: str                  # the contract as the file writes it: "MGCZ6", or just "MNQ"
    root: str                    # "MGC"
    side: str                    # "buy" / "sell"
    qty: float
    price: float
    at: datetime                 # the journal's wall-clock time (naive)
    key: str = ""                # unique per fill and the same on every import, so nothing is imported twice
    order_id: str = ""
    account: str = ""            # the account name in the file ("" when it has none)
    line: int = 0
    seq: float = 0.0             # breaks ties between fills in the same second (fill id, else file order)
    has_time: bool = True
    # Of an order that closed one trade and opened the next: whether this fill did the opening (None: any other order)
    opens: bool | None = field(default=None, compare=False)

    @property
    def signed_qty(self) -> float:
        return self.qty if self.side == "buy" else -self.qty


@dataclass
class Pair:
    """One row of a paired report (a buy matched with a sell): only used for the P/L the file itself states."""
    account: str
    symbol: str
    qty: float
    pnl: float | None
    keys: tuple                  # the keys of the two fills this row was turned into: how its P/L finds its trade
    line: int = 0
    unsure: bool = False         # long or short was read from the sign of a loss alone (see _doubt_directions)


@dataclass
class Parsed:
    format: str
    fills: list[Fill] = field(default_factory=list)
    pairs: list[Pair] = field(default_factory=list)
    problems: list[Problem] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)     # things about the whole file worth saying
    zone: Zone = UTC
    zone_fixed: bool = False     # the file states its own zone (nothing to choose)
    rows: int = 0
    skipped: int = 0             # rows that are fine but aren't executions (cancelled orders, inactive fills)
    pnl_note: str = ""
    orders: list[om.OrderRecord] = field(default_factory=list)   # the stop / limit orders the file lists
    order_source: om.OrderSource = om.OrderSource("none")        # where stops and targets come from, or why not
    order_notes: list[str] = field(default_factory=list)         # routine: what the file's orders were read as
    order_details: str = ""                                      # what's behind those, for the mouse to find
    order_warnings: list[str] = field(default_factory=list)      # why orders (or all of them) weren't used
    order_fills: list[Fill] = field(default_factory=list)        # what a separate Orders file says filled and this file
                                                                 # doesn't hold: the trades beside its own (see protect)
    order_gaps: dict[str, str] = field(default_factory=dict)     # order number of a fill -> why a separate Orders
                                                                 # file can't cover the trade it belongs to
    stop_columns: tuple[str, ...] = ()                           # Generic CSV: the column chosen as Stop loss...
    target_columns: tuple[str, ...] = ()                         # ...and those chosen as Take profit, 2, 3 and 4

    @property
    def source(self) -> str:
        return FORMATS[self.format][0]

    @property
    def label(self) -> str:
        return FORMATS[self.format][1]


def _clean(text: str) -> str:
    """Tradovate's ' Buy' / ' Filled' / ' Stop Limit' -> 'buy' / 'filled' / 'stoplimit'."""
    return re.sub(r"\s+", "", str(text or "")).lower()


def _mangled_id(text: str) -> bool:
    """6.00000E+11: a spreadsheet re-saved the file and rounded the id."""
    return bool(re.fullmatch(r"\d+(\.\d+)?E\+?\d+", str(text or "").strip(), re.I))


_RESAVED = ("This file was opened and saved again in a spreadsheet, which rounds the order numbers and drops the "
            "seconds. Check the trades below against what you remember, or download the file again and import it "
            "untouched.")
_RESAVED_PAIRS = ("This file was opened and saved again in a spreadsheet, which rounded its fill numbers "
                  "(they now read like 6.00000E+11). Without them the trades can’t be rebuilt reliably: longs and "
                  "shorts get mixed up. Download the report again from Tradovate and import it without opening it "
                  "first.")


class _Fills:
    """Collects fills; two rows that are parts of the same fill (same id) become one fill."""

    def __init__(self):
        self.by_key: dict[str, Fill] = {}
        self.order: list[Fill] = []

    def add(self, f: Fill, merge: bool = False) -> bool:
        old = self.by_key.get(f.key)
        if old is not None:
            if merge:
                old.qty += f.qty
            return merge
        self.by_key[f.key] = f
        self.order.append(f)
        return True


def _seq(fill_id: str, fallback: float) -> float:
    return float(fill_id) if fill_id.isdigit() else fallback


def _tradovate_zone(table: Table, zone: Zone | None, pc_offset: int | None) -> Zone:
    """The clock of the PC that downloaded an Orders, Performance or Position History report. A PC on the journal's
    own zone gets that zone by name, so a row from the other side of a daylight-saving change is read with the
    offset of its own day. Any other PC, and a `pc_offset` handed in (which is that many minutes and nothing
    more), is one fixed offset for the whole file: all that is known of its clock."""
    if zone is not None:
        return zone
    wrote = "Tradovate writes these times on the clock of the PC that downloads the file"
    if pc_offset is None and pc_keeps_local_time(table.modified):
        return Zone(home_zone.name(), why=f"{wrote}, and this PC is on {home_zone.label()}"
                                        " (daylight saving included)")
    minutes = pc_offset if pc_offset is not None else pc_offset_minutes(table.modified)
    return Zone("", minutes, f"{wrote}, as it was that day")


def _file_order(stamps: list):
    """Rows that share a time are taken in file order; when the file lists the newest first, in reverse.
    Returns a function: row index -> its place in time order."""
    known = [x for x in stamps if x is not None]
    n = len(stamps)
    if len(known) >= 2 and known[0] > known[-1]:
        return lambda i: n - 1 - i
    return lambda i: i


def _rank_pairs(fills: _Fills, spans: list[tuple]):
    """Gives the fills of paired rows (entry + exit of one row) their order within the same instant. `spans` holds
    (entry time, exit time, place in the file, the row's two fill keys) per row. Rows are ranked by those times, so
    when one row exits in the very second another enters, the exit of the row that started earlier comes first:
    two trades back to back, however the file happens to be sorted, and not one trade of twice the size."""
    seqs: dict[str, float] = {}
    for rank, (_opened, _closed, _place, keys) in enumerate(sorted(spans)):
        for n, key in enumerate(keys):
            seqs.setdefault(key, rank * 2 + n)
    for f in fills.order:
        f.seq = seqs[f.key]


def _row_span(zone: Zone, opened: Stamp | None, closed: Stamp | None) -> tuple[datetime | None, datetime | None]:
    """From when until when a paired row that couldn't be used was open, for its Problem. Nothing unless both of
    its times could be read: one end alone doesn't say how far the row reached, so every trade of its contract may
    have been a part of it."""
    if opened is None or closed is None:
        return None, None
    a, b = to_local(opened, zone), to_local(closed, zone)
    return min(a, b), max(a, b)


def _gross(root: str, qty: float, entry: float, exit_: float) -> float | None:
    """Dollars the price move of a paired row is worth before fees; None when the contract's value isn't known."""
    value = FILL_POINT_VALUES.get(root)
    return None if value is None else abs(exit_ - entry) * abs(qty) * value


def _pnl_says_other_way(pnl: float | None, root: str, qty: float, entry: float, exit_: float, long: bool) -> bool:
    """A stated P/L with the wrong sign for this direction, and too big for commissions and fees to explain: at
    least half of what the price move is worth, and, for a loss on a move that made money, more than fees can take
    (a one-tick winner is a loss after a dollar of commission). An unknown contract's fees can't be judged, so
    never then."""
    gross = _gross(root, qty, entry, exit_)
    if not pnl or not gross or (pnl > 0) == ((exit_ > entry) == long):
        return False
    if pnl < 0 and gross - pnl <= FEES_PER_CONTRACT * abs(qty):
        return False   # a winner whose fees came to more than the move, as in _won
    return abs(pnl) >= gross / 2


def _won(pnl: float, root: str, qty: float, entry: float, exit_: float) -> tuple[bool | None, str]:
    """Whether a row that doesn't say long or short made money on its price move, read from its P/L (then a price
    that rose means a long): yes, no, or None with the reason it can't be told. A profit always says yes: fees only
    take away. A loss as big as the price move says no, unless the move is so small that fees alone could have
    turned a winner into that loss. A contract with no known dollar value has only the sign of its P/L: its loss
    can't be told from a winner eaten by fees, so the caller leaves that trade for you to check (Pair.unsure)."""
    gross = _gross(root, qty, entry, exit_)
    if pnl > 0 or gross is None:
        return pnl > 0, ""
    lost = -pnl >= gross - 0.005                           # a loser loses the price move at least
    eaten = gross - pnl <= FEES_PER_CONTRACT * abs(qty)    # a winner whose fees came to more than the move
    if lost and eaten:
        return None, ("the price move is so small that commissions and fees alone could have turned a winner into "
                      "this loss")
    if not lost and not eaten:
        return None, "the loss is smaller than the price move, and no fees are big enough to explain that"
    return eaten, ""


def _parse_tradovate_fills(table: Table, zone: Zone | None, pc_offset: int | None) -> Parsed:
    out = Parsed("tradovate_fills", zone=UTC, zone_fixed=True)
    out.zone = Zone("UTC", why="the file gives every fill’s time in UTC")
    fallback = _tradovate_zone(table, None, pc_offset)
    fills = _Fills()
    seen: dict[str, int] = {}
    for i, row in enumerate(table.rows):
        active = _clean(row.get("_active"))
        if active and active not in ("true", "1"):
            out.skipped += 1
            continue
        fill_id = row.get("fill id", "_id")
        side = parse_side(_clean(row.get("b/s"))) or {"0": "buy", "1": "sell"}.get(row.get("_action"))
        qty = parse_number(row.get("quantity", "_qty"))
        price = parse_number(row.get("_price", "price"))
        contract = clean_symbol(row.get("contract"))
        account = row.get("account")
        stamp, clock = parse_datetime(row.get("_timestamp")), UTC   # _timestamp is UTC even if the Z was lost
        if stamp is None:
            stamp, clock = parse_datetime(row.get("timestamp"), day_first=False), fallback
        why = ("the side isn’t Buy or Sell" if side is None else "no quantity" if not qty or qty <= 0 else
               "no price" if price is None else "the price isn’t above zero" if price <= 0 else
               "no contract" if not contract else
               f"can’t read the time “{row.get('_timestamp', 'timestamp')}”" if stamp is None else "")
        if why:
            out.problems.append(Problem(row.line, why, row.text, account, contract,
                                        to_local(stamp, clock) if stamp is not None else None))
            continue
        order_id = row.get("order id", "_orderid")
        if (_mangled_id(fill_id) or _mangled_id(order_id)) and _RESAVED not in out.notes:
            out.notes.append(_RESAVED)
        at = to_local(stamp, clock)
        if fill_id.isdigit():
            key = f"csv:tradovate:fill:{fill_id}"
            if key in fills.by_key:
                out.skipped += 1   # the same fill listed twice
                continue
        else:   # no usable number: two identical fills in the same second are still two fills
            base = f"csv:tradovate:{contract}|{side}|{fmt_num(qty)}|{fmt_num(price)}|{stamp.at.isoformat()}"
            seen[base] = seen.get(base, 0) + 1
            key = f"{base}#{seen[base]}"
        root, _ = split_contract(contract, at.year)
        fills.add(Fill(contract, root, side, qty, price, at, key, order_id if order_id.isdigit() else "",
                       account, row.line, _seq(fill_id, i)))
    out.fills = fills.order
    out.pnl_note = "worked out from the fills, before commissions and fees"
    return out


def _parse_tradovate_orders(table: Table, zone: Zone | None, pc_offset: int | None) -> Parsed:
    out = Parsed("tradovate_orders")
    out.zone = _tradovate_zone(table, zone, pc_offset)
    fills = _Fills()
    for i, row in enumerate(table.rows):
        filled = parse_number(row.get("filledqty", "filled qty"))
        when = row.get("fill time")
        if not filled or filled <= 0:
            out.skipped += 1   # cancelled, rejected or still working: never filled
            continue
        order_id = row.get("order id", "orderid")
        side = parse_side(_clean(row.get("b/s")))
        price = parse_number(row.get("avgprice", "decimalfillavg", "avg fill price"))
        contract = clean_symbol(row.get("contract"))
        account = row.get("account")
        stamp = parse_datetime(when, day_first=False)
        why = ("the side isn’t Buy or Sell" if side is None else "no fill price" if price is None else
               "the fill price isn’t above zero" if price <= 0 else
               "no contract" if not contract else "filled, but no fill time" if not when else
               f"can’t read the fill time “{when}”" if stamp is None else "")
        if why:
            out.problems.append(Problem(row.line, why, row.text, account, contract,
                                        to_local(stamp, out.zone) if stamp is not None else None))
            continue
        if (_mangled_id(order_id) or not stamp.has_seconds) and _RESAVED not in out.notes:
            out.notes.append(_RESAVED)
        at = to_local(stamp, out.zone)
        key = (f"csv:tradovate:order:{order_id}" if order_id.isdigit() else
               f"csv:tradovate:{contract}|{side}|{fmt_num(filled)}|{fmt_num(price)}|{stamp.at.isoformat()}#{i}")
        root, _ = split_contract(contract, at.year)
        if not fills.add(Fill(contract, root, side, filled, price, at, key, order_id if order_id.isdigit() else "",
                              account, row.line, _seq(order_id, i), stamp.has_time)):
            out.skipped += 1
    out.fills = fills.order
    out.pnl_note = "worked out from the fill prices, before commissions and fees"
    _orders_alone(table, out)
    return out


# ---- an Orders report as a source of stop losses and take profits ------------------------------------------------

@dataclass
class _RawOrder:
    """One row of an Orders report, as written: nothing converted to journal time, nothing grouped."""
    line: int
    order_id: str = ""               # only when it is all digits
    account: str = ""
    side: str = ""                   # "buy" / "sell" / "" (unreadable)
    symbol: str = ""
    type_text: str = ""
    status_text: str = ""
    filled: float = 0.0              # filledQty; above zero, this row is an execution
    qty: float | None = None
    stop: float | None = None
    limit: float | None = None
    stamp: Stamp | None = None       # Timestamp
    fill_stamp: Stamp | None = None  # Fill Time
    day: date | None = None          # the Date cell
    error: str = ""                  # why the row can't be trusted as an order


@dataclass
class _OrderCounts:
    """What an Orders report held, per ORDER (an order may have several rows)."""
    orders: int = 0
    rows: int = 0
    stops: int = 0
    limits: int = 0
    odd: list[str] = field(default_factory=list)       # the type or status of each order that wasn't understood
    working: int = 0
    unreadable: list[int] = field(default_factory=list)   # first row of each unfilled order that couldn't be read
    filled: list[tuple[str, float]] = field(default_factory=list)   # (kind, Fill Time − Timestamp in seconds)


_NO_TYPE = "This Orders report has no Type column, so stops can’t be told from targets."
_DAMAGED_IDS = ("this trade’s order numbers were damaged in the file (re-saved in a spreadsheet), so orders can’t be "
                "tied to it")
_PLAIN_NUMBER = re.compile(r"-?\d+(\.\d*)?|-?\.\d+")


def _order_kind(type_text: str) -> tuple[str, bool, bool]:
    """Tradovate's Type cell -> (kind, trailing, stop limit). Anything the journal doesn't know is OTHER."""
    t = _clean(type_text)
    if "trail" in t:
        return om.STOP, True, False
    if t == "stoplimit":
        return om.STOP, False, True
    return {"stop": om.STOP, "limit": om.LIMIT, "market": om.MARKET}.get(t, om.OTHER), False, False


def _order_price(row: Row, what: str, shown: str, exact: str, tick: float) -> tuple[float | None, str]:
    """An order's stop or limit price -> (price, error). The exact column (decimalStop) is the one that counts; the
    displayed one (Stop Price) is only read when the exact one is empty. The two disagree only when both are plain
    numbers more than half a tick apart."""
    text, precise = row.get(shown), row.get(exact)
    if precise:
        if not _PLAIN_NUMBER.fullmatch(precise):
            return None, f"can’t read the {what} price “{precise}”"
        value = float(precise)
        if _PLAIN_NUMBER.fullmatch(text) and abs(float(text) - value) > tick / 2:
            return None, f"{what.capitalize()} Price {text} and decimal{what.capitalize()} {precise} disagree"
    elif text:
        value = parse_number(text)
        if value is None:
            return None, f"can’t read the {what} price “{text}”"
    else:
        return None, ""
    if value <= 0:
        return None, f"the {what} price isn’t above zero"
    return value, ""


def _read_tradovate_orders(table: Table) -> list[_RawOrder]:
    """Every row of a Tradovate Orders report as an order row (filled or not). It reads nothing the fill loop of
    _parse_tradovate_orders reads differently, and it never makes a Fill."""
    out = []
    for row in table.rows:
        number = row.get("order id", "orderid")
        filled = parse_number(row.get("filledqty", "filled qty"))
        o = _RawOrder(row.line, number if number.isdigit() else "", row.get("account"),
                      parse_side(_clean(row.get("b/s"))) or "", clean_symbol(row.get("contract")),
                      row.get("type"), row.get("status"), max(filled or 0.0, 0.0))
        quantity = parse_number(row.get("quantity"))
        o.qty = quantity if quantity and quantity > 0 else None
        when = row.get("timestamp")
        o.stamp = parse_datetime(when, day_first=False)
        o.fill_stamp = parse_datetime(row.get("fill time"), day_first=False)
        dated = parse_datetime(row.get("date"), day_first=False)
        o.day = dated.at.date() if dated is not None else None
        tick = parse_number(row.get("_ticksize"))
        tick = tick if tick and tick > 0 else EPS
        kind, _trailing, _stop_limit = _order_kind(o.type_text)
        problems = ["the side isn’t Buy or Sell" if not o.side else "", "no contract" if not o.symbol else ""]
        if kind in (om.STOP, om.OTHER):
            o.stop, why = _order_price(row, "stop", "stop price", "decimalstop", tick)
            problems.append(why or ("no stop price" if kind == om.STOP and o.stop is None else ""))
        if kind == om.LIMIT:
            o.limit, why = _order_price(row, "limit", "limit price", "decimallimit", tick)
            problems.append(why or ("no limit price" if o.limit is None else ""))
        if not o.filled:   # a filled order is tied to its trade by its number; any other only by its time
            problems.append("no time" if not when else f"can’t read the time “{when}”" if o.stamp is None else
                            f"the time “{when}” has no seconds" if not (o.stamp.has_time and o.stamp.has_seconds)
                            else "")
        o.error = next((why for why in problems if why), "")
        out.append(o)
    if any(o.account for o in out):   # then an order without one may be on any of them
        for o in out:
            if not (o.account or o.filled or o.error):
                o.error = "no account"
    return out


def _order_status(rows: list[_RawOrder]) -> tuple[str, str]:
    """(status, the Status text to quote) of one order from all of its rows, whatever order they are in."""
    texts = list(dict.fromkeys(r.status_text for r in rows))
    if any(r.filled for r in rows):
        return om.FILLED, next(r.status_text for r in rows if r.filled)
    seen = {_clean(t): t for t in texts}
    cancelled = [seen[w] for w in ("canceled", "cancelled", "expired") if w in seen]
    rejected = [seen[w] for w in ("rejected",) if w in seen]
    if cancelled and rejected:
        return om.UNKNOWN, " / ".join(texts)
    if cancelled:
        return om.CANCELLED, cancelled[0]
    if rejected:
        return om.REJECTED, rejected[0]
    unknown = [t for w, t in seen.items() if w not in ("working", "pending", "suspended")]
    if unknown:
        return om.UNKNOWN, unknown[0] or "no status"
    return om.WORKING, texts[0]


def _order_records(raw: list[_RawOrder], to_journal) -> tuple[list[om.OrderRecord], _OrderCounts]:
    """Order rows -> one OrderRecord per order (rows that share an order number are one order), plus the counts.
    `to_journal(Stamp)` gives (journal time, the same instant under the other clock offset or None)."""
    groups: dict[object, list[_RawOrder]] = {}
    for o in raw:
        groups.setdefault(o.order_id or ("row", o.line), []).append(o)
    records, counts = [], _OrderCounts(orders=len(groups), rows=len(raw))
    for rows in groups.values():
        first = rows[0]
        kind, trailing, stop_limit = _order_kind(first.type_text)
        status, status_text = _order_status(rows)
        differ = [what for what, values in (("account", {r.account for r in rows}), ("side", {r.side for r in rows}),
                                            ("contract", {r.symbol for r in rows}),
                                            ("type", {_clean(r.type_text) for r in rows})) if len(values) > 1]
        error = f"its rows disagree ({', '.join(differ)})" if differ else next((r.error for r in rows if r.error), "")
        prices: list[float] = []
        for r in rows:
            level = r.limit if kind == om.LIMIT else r.stop
            if level is not None and level not in prices:
                prices.append(level)
        times, alt = set(), set()
        for r in rows:
            if r.stamp is not None and r.stamp.has_time:
                main, other = to_journal(r.stamp)
                times.add(main)
                alt.add(main if other is None else other)
        sizes = [r.qty for r in rows if r.qty is not None]
        side = "" if "side" in differ else first.side
        name = " ".join(first.type_text.split())
        records.append(om.OrderRecord(
            account="" if "account" in differ else first.account, symbol="" if "contract" in differ else first.symbol,
            side=side, kind=kind, status=status, prices=tuple(prices), qty=max(sizes) if sizes else None,
            times=tuple(sorted(times)), alt_times=tuple(sorted(alt)) if alt != times else (), day=first.day,
            order_id=first.order_id, trailing=trailing, stop_limit=stop_limit, line=first.line,
            label=" ".join(w for w in ({"buy": "Buy", "sell": "Sell"}.get(side, ""), name, "order") if w),
            type_text=name, status_text=" ".join(status_text.split()), error=error))
        counts.stops += kind == om.STOP
        counts.limits += kind == om.LIMIT
        if kind == om.OTHER:
            counts.odd.append(name or "no type")
        elif status == om.UNKNOWN:
            counts.odd.append(records[-1].status_text)
        counts.working += status == om.WORKING and not error
        if error and status != om.FILLED:
            counts.unreadable.append(first.line)
        both = [r for r in rows if r.filled and r.stamp is not None and r.fill_stamp is not None
                and r.stamp.has_time and r.fill_stamp.has_time]
        if both:   # as the two cells are written on the order's last row: no zone comes into it
            counts.filled.append((kind, (both[-1].fill_stamp.at - both[-1].stamp.at).total_seconds()))
    return records, counts


def _order_census(counts: _OrderCounts) -> tuple[list[str], list[str]]:
    """What the Orders report held, in words: (routine notes, warnings). Nothing is left out without a line."""
    def n(count: int, word: str) -> str:
        return f"{count} {word}{'s' * (count != 1)}"

    odd = list(dict.fromkeys(counts.odd))
    notes = [f"Orders file: {n(counts.orders, 'order')} ({n(counts.rows, 'row')}) · {n(counts.stops, 'stop order')}, "
             f"{n(counts.limits, 'limit order')}"
             + (f", {len(counts.odd)} not understood ({', '.join(f'“{text}”' for text in odd)})" if odd else "")]
    if counts.working:
        notes.append(f"{n(counts.working, 'order')} still working when the file was downloaded "
                     f"{'wasn’t' if counts.working == 1 else 'weren’t'} counted.")
    warnings = []
    if counts.unreadable:
        k = len(counts.unreadable)
        warnings.append(f"{n(k, 'order')} couldn’t be read ({row_words(sorted(counts.unreadable))}); the trades around "
                        f"{'it' if k == 1 else 'them'} are flagged.")
    return notes, warnings


def _refuse_orders(out: Parsed, why: str):
    """The orders can't be used for stops and targets: every trade says why, and the trades still import."""
    out.order_source = om.OrderSource("none", none_reason=why)
    out.order_warnings.append(why)


def _order_timing(out: Parsed, counts: _OrderCounts) -> str:
    """What an order's time means in this report (OrderSource.timing). How that was told is about the file's columns,
    so it is kept for the mouse to find; the notes say what it comes down to for you, if anything."""
    timing, out.order_details = om.timing_of(counts.filled)
    if timing == om.T_UNKNOWN:
        out.order_notes.insert(1, "When two trades are very close together, a stop or target that could belong to "
                                  "either is left blank.")
    return timing


def _orders_alone(table: Table, out: Parsed):
    """An Orders report imported by itself is also the source of its trades' stops and targets: the same rows hold
    the fills and the orders, and every order time is converted exactly like the fill times (same parse, same
    zone), so the “Times in the file” box moves both together."""
    if "type" not in table.keys:
        return _refuse_orders(out, _NO_TYPE)
    records, counts = _order_records(_read_tradovate_orders(table), lambda stamp: (to_local(stamp, out.zone), None))
    out.order_notes, warnings = _order_census(counts)
    verdict, why = om.clock_check(counts.filled)
    if verdict != om.SAME:
        return _refuse_orders(out, why)
    timing = _order_timing(out, counts)
    out.order_warnings += warnings
    out.orders = records
    out.order_source = om.OrderSource("orders", "the Orders file", timing=timing, own_rows=True)


_NOTHING_READ = "No stop loss or take profit was read."


def _orders_beside(table: Table, out: Parsed):
    """An Orders report picked together with the Fills report (`out`): the source of its trades' stops and targets and
    of nothing else. It is only read by the order reader, which never makes a fill, so no trade is counted twice.

    What ties the two files together are the order numbers both hold: they prove that the files belong together, and
    what clock the Orders report is written on. A trade whose own orders aren't proved that way is left alone
    (Parsed.order_gaps); if none can be, the Orders report isn't used at all."""
    if "type" not in table.keys:
        return _refuse_orders(out, _NO_TYPE)
    raw = ORDER_READERS[ORDER_PARTNERS[out.format]](table)
    _as_written, counts = _order_records(raw, lambda stamp: (stamp.at, None))
    out.order_notes, warnings = _order_census(counts)
    verdict, why = om.clock_check(counts.filled)
    if verdict != om.SAME:
        return _refuse_orders(out, why)

    rows: dict[str, list[_RawOrder]] = {}
    for r in raw:
        if r.order_id:
            rows.setdefault(r.order_id, []).append(r)
    ids = {f.order_id for f in out.fills if f.order_id}
    for what, numbers in (("Fills", ids or not out.fills), ("Orders", rows)):
        if not numbers:
            return _refuse_orders(out, f"The order numbers in the {what} file are missing or damaged (was it re-saved "
                                       f"in a spreadsheet?), so orders can’t be tied to trades. {_NOTHING_READ}")
    if not ids & rows.keys():
        return _refuse_orders(out, "None of the order numbers in the Fills file appear in the Orders file, so it "
                                   f"covers other dates or another account. {_NOTHING_READ[:-1]} from it.")
    for f in out.fills:
        for r in rows.get(f.order_id, ()):
            if (r.side or f.side, r.symbol or f.symbol) != (f.side, f.symbol):
                here, there = (f"a {side.title()} of {symbol}" for side, symbol in (
                    (f.side, f.symbol), (r.side or f.side, r.symbol or f.symbol)))
            elif f.account and r.account != f.account:
                here = f"on account {f.account}"
                there = f"on account {r.account}" if r.account else "on no account"
            else:
                continue
            return _refuse_orders(out, f"Order {f.order_id} is {here} in one file and {there} in the other, so these "
                                       f"two files don’t belong together. {_NOTHING_READ}")

    shared = []
    for f in out.fills:
        done = [r.fill_stamp for r in rows.get(f.order_id, ())
                if r.filled and r.fill_stamp is not None and r.fill_stamp.has_time]
        if done:
            shared.append((f.order_id, done[-1].at, f.at))
    clock = om.anchor_offsets(shared)
    if not clock.ok:
        return _refuse_orders(out, clock.refusal)
    proved = {order_id for _written, _offset, order_id in clock.anchors}
    for f in out.fills:
        if f.order_id and f.order_id not in rows:
            why = "the Orders file doesn’t cover this trade (its order numbers aren’t in it)"
        elif f.order_id and not all(r.side and r.symbol for r in rows[f.order_id]):
            why = f"one of this trade’s own orders couldn’t be read in the Orders file (order {f.order_id})"
        elif f.order_id and f.order_id not in proved:
            why = ("the Orders file’s times for this trade’s own orders don’t line up with the Fills file (order "
                   f"{f.order_id})")
        else:
            continue
        out.order_gaps[f.order_id] = why

    timing = _order_timing(out, counts)
    out.order_details = f"{_orders_clock(clock)} {out.order_details}"
    missing = {r.order_id: r for r in raw if r.filled and r.order_id and r.order_id not in ids}
    out.order_fills = [_missing_fill(r, clock) for r in missing.values()
                       if r.side and r.symbol and r.fill_stamp is not None and r.fill_stamp.has_time]
    extra = len(missing)
    if extra:
        out.order_notes.append(
            f"The Orders file also has {extra} filled order{'s' * (extra != 1)} that "
            f"{'isn’t in the Fills file. It isn’t' if extra == 1 else 'aren’t in the Fills file. They aren’t'} imported "
            "from here: only the Fills file creates trades.")
    if table.problems:   # rows cut short: the reader never sees them, so what they held can't be known
        lost = sorted(p.line for p in table.problems)
        out.order_warnings.append(f"{row_words(lost).capitalize()} of the Orders file couldn’t be read, so any stop or "
                                  f"target on {'it' if len(lost) == 1 else 'them'} is missing below: check the stops "
                                  "against what you remember.")
    out.order_warnings += warnings
    out.orders, _counts = _order_records(raw, lambda stamp: clock.to_journal(stamp.at))
    out.order_source = om.OrderSource("orders", "the Orders file", timing=timing, own_rows=False)


def _missing_fill(r: _RawOrder, clock: om.Anchors) -> Fill:
    """A filled order the Fills file doesn't hold. It only ever stands beside that file's trades (see protect): it has
    no price, and it is never imported."""
    at, _other = clock.to_journal(r.fill_stamp.at)
    root, _contract = split_contract(r.symbol, at.year)
    return Fill(r.symbol, root, r.side, r.filled, 0.0, at, r.order_id, r.order_id, r.account, r.line, float(r.order_id))


def _orders_clock(clock: om.Anchors) -> str:
    """The clock a separate Orders report turned out to be written on, in words."""
    here = home_zone.info()
    labels = []
    for written, offset, _order_id in clock.anchors:
        away = (written - timedelta(seconds=offset)).replace(tzinfo=here).utcoffset()
        labels.append(offset_label(int(away.total_seconds() + offset) // 60))
    labels = list(dict.fromkeys(labels))
    n = len(clock.anchors)
    changed = " (the clock changed in between)" if len(labels) > 1 else ""
    return (f"Orders report clock: {' and '.join(labels)}{changed}, worked out from {n} order{'s' * (n != 1)} that "
            f"{'is' if n == 1 else 'are'} in both files.")


def _parse_tradovate_pairs(table: Table, zone: Zone | None, pc_offset: int | None, positions: bool) -> Parsed:
    """Performance and Position History: one row per matched buy + sell. The buys and sells are rebuilt as fills
    (rows that share a fill id are parts of one fill), then grouped like any other fills."""
    out = Parsed("tradovate_positions" if positions else "tradovate_performance")
    out.zone = _tradovate_zone(table, zone, pc_offset)
    c = ({"symbol": "contract", "buy_id": "buy fill id", "sell_id": "sell fill id", "qty": "paired qty",
          "buy": "buy price", "sell": "sell price", "pnl": "p/l", "bought": "bought timestamp",
          "sold": "sold timestamp"} if positions else
         {"symbol": "symbol", "buy_id": "buyfillid", "sell_id": "sellfillid", "qty": "qty", "buy": "buyprice",
          "sell": "sellprice", "pnl": "pnl", "bought": "boughttimestamp", "sold": "soldtimestamp"})
    if any(_mangled_id(row.get(c["buy_id"])) or _mangled_id(row.get(c["sell_id"])) for row in table.rows):
        raise CsvError(_RESAVED_PAIRS)
    if not positions and "account" not in table.keys:
        out.notes.append("Tradovate’s Performance report doesn’t say which account each trade was on. Download it "
                         "for one account at a time: the trades of two accounts in one file can’t be told apart.")
    fills = _Fills()
    for i, row in enumerate(table.rows):
        contract = clean_symbol(row.get(c["symbol"]))
        qty = parse_number(row.get(c["qty"]))
        buy, sell = parse_number(row.get(c["buy"])), parse_number(row.get(c["sell"]))
        bought = parse_datetime(row.get(c["bought"]), day_first=False)
        sold = parse_datetime(row.get(c["sold"]), day_first=False)
        account = row.get("account")
        why = ("no contract" if not contract else "no quantity" if not qty or qty <= 0 else
               "no buy price" if buy is None else "the buy price isn’t above zero" if buy <= 0 else
               "no sell price" if sell is None else "the sell price isn’t above zero" if sell <= 0 else
               f"can’t read the bought time “{row.get(c['bought'])}”" if bought is None else
               f"can’t read the sold time “{row.get(c['sold'])}”" if sold is None else "")
        if why:   # the trade this row is a part of is now short of it: build() puts that trade in doubt
            out.problems.append(Problem(row.line, why, row.text, account, contract,
                                        *_row_span(out.zone, bought, sold)))
            continue
        buy_id, sell_id = row.get(c["buy_id"]), row.get(c["sell_id"])
        if (not bought.has_seconds or not sold.has_seconds) and _RESAVED not in out.notes:
            out.notes.append(_RESAVED)
        b, sl = to_local(bought, out.zone), to_local(sold, out.zone)
        root, _ = split_contract(contract, b.year)
        keys = []
        for side, fid, price, stamp, at, n in (("buy", buy_id, buy, bought, b, 0), ("sell", sell_id, sell, sold, sl, 1)):
            if fid.isdigit():
                key = f"csv:tradovate:fill:{fid}"
            else:   # no fill number: every row is its own fill
                key = (f"csv:tradovate:{contract}|{side}|{fmt_num(qty)}|{fmt_num(price)}|{stamp.at.isoformat()}"
                       f"#{row.line}")
            keys.append(key)
            fills.add(Fill(contract, root, side, qty, price, at, key, "", account, row.line,
                           _seq(fid, i * 2 + n), stamp.has_time), merge=True)
        out.pairs.append(Pair(account, contract, qty, parse_number(row.get(c["pnl"])), tuple(keys), row.line))
    out.fills = fills.order
    out.pnl_note = "as the file states it (before commissions and fees)"
    return out


def _parse_deepcharts(table: Table, zone: Zone | None) -> Parsed:
    """Strategy Report > Export CSV: one row per entry-to-exit pairing; Quantity is signed (negative = short)."""
    out = Parsed("deepcharts")
    out.zone = zone or Zone(home_zone.name(), why="DeepCharts writes times in the time zone set in its own settings "
                                                "(Settings > General > Time Zone) and the file doesn’t say which, "
                                                f"so {home_zone.label()} is assumed",
                            assumed=True)
    comma = uses_decimal_comma(table)
    order = _file_order([s.at if (s := parse_datetime(r.get("entry dt"))) else None for r in table.rows])
    fills = _Fills()
    spans = []
    for i, row in enumerate(table.rows):
        symbol = clean_symbol(row.get("symbol"))
        qty = parse_number(row.get("quantity"), comma)
        entry, exit_ = parse_number(row.get("entry price"), comma), parse_number(row.get("exit price"), comma)
        opened, closed = parse_datetime(row.get("entry dt")), parse_datetime(row.get("exit dt"))
        ambiguous = [n for n in ("entry dt", "exit dt") if _DMY.match(row.get(n))]
        why = ("no symbol" if not symbol else "no quantity" if not qty else
               "no entry price" if entry is None else "the entry price isn’t above zero" if entry <= 0 else
               "no exit price" if exit_ is None else "the exit price isn’t above zero" if exit_ <= 0 else
               f"can’t read the entry time “{row.get('entry dt')}”" if opened is None else
               f"can’t read the exit time “{row.get('exit dt')}”" if closed is None else
               "the date isn’t in DeepCharts’ usual year-month-day form, so day and month can’t be told apart"
               if ambiguous else "the exit is before the entry" if closed.at < opened.at else "")
        long = bool(qty) and qty > 0
        pnl = parse_number(row.get("profitloss"), comma)
        if not why:
            o, cl = to_local(opened, out.zone), to_local(closed, out.zone)
            root, contract = split_contract(symbol, o.year)
            symbol = contract or symbol
            if _pnl_says_other_way(pnl, root, qty, entry, exit_, long):
                why = ("the P/L doesn’t fit the direction the quantity’s sign gives "
                       f"({'long' if long else 'short'}), so long and short can’t be told apart")
        if why:
            span = (None, None) if ambiguous else _row_span(out.zone, opened, closed)
            out.problems.append(Problem(row.line, why, row.text, "", symbol, *span))
            continue
        keys = []
        for kind, side, price, stamp, at, n in (("in", "buy" if long else "sell", entry, opened, o, 0),
                                                ("out", "sell" if long else "buy", exit_, closed, cl, 1)):
            raw = row.get("entry dt" if kind == "in" else "exit dt")
            key = f"csv:deepcharts:{symbol}|{side}|{fmt_num(price)}|{raw}|{kind}"
            keys.append(key)
            fills.add(Fill(symbol, root, side, abs(qty), price, at, key, "", "", row.line,
                           has_time=stamp.has_time), merge=True)
        spans.append((o, cl, order(i), tuple(keys)))
        out.pairs.append(Pair("", symbol, abs(qty), pnl, tuple(keys), row.line))
    _rank_pairs(fills, spans)
    out.fills = fills.order
    out.pnl_note = "as DeepCharts states it"
    return out


# ---- Generic CSV: you say which column is which ---------------------------------------------------------------

@dataclass(frozen=True)
class MapField:
    key: str
    label: str
    required: bool
    hint: str = ""
    words: tuple = ()   # header names that usually mean this, most specific first


KIND_TRADES, KIND_FILLS = "trades", "fills"
KINDS = {KIND_TRADES: "A finished trade (it has an entry and an exit)", KIND_FILLS: "One fill (a single buy or sell)"}

MAP_FIELDS = {
    KIND_TRADES: (
        MapField("symbol", "Symbol", True, "", ("symbol", "contract", "contractname", "instrument", "ticker",
                                                  "market", "product")),
        MapField("date", "Entry date / time", True, "the date, or date and time together",
                 ("entrydatetime", "entrydate", "entrydt", "opendatetime", "opendate", "datetime", "timestamp", "date",
                  "entrytime", "opentime", "opened", "enteredat", "time")),
        MapField("time", "Entry time", False, "only if the time is in its own column", ("entrytime", "opentime", "time")),
        MapField("side", "Long / short", False, "not needed if the quantity is negative for shorts",
                 ("side", "direction", "longshort", "marketpos", "type", "action", "bs", "buysell", "position")),
        MapField("qty", "Contracts", True, "", ("quantity", "qty", "contracts", "size", "volume", "lots", "amount")),
        MapField("entry_price", "Entry price", True, "",
                 ("entryprice", "entry", "openprice", "avgentry", "buyprice", "pricein", "open")),
        MapField("exit_price", "Exit price", True, "",
                 ("exitprice", "exit", "closeprice", "avgexit", "sellprice", "priceout", "close")),
        MapField("exit_date", "Exit date / time", False, "",
                 ("exitdatetime", "exitdate", "exitdt", "closedatetime", "closedate", "exittime", "closetime",
                  "closed", "exitedat")),
        MapField("exit_time", "Exit time", False, "only if the time is in its own column", ("exittime", "closetime")),
        MapField("pnl", "P/L ($)", False, "left out, it is worked out from the prices",
                 ("profitloss", "pnl", "pl", "netpnl", "netpl", "grosspnl", "grosspl", "netprofit", "profit",
                  "realizedpnl", "realisedpnl", "realizedpl", "profitandloss", "net", "gain", "result")),
        MapField("account", "Account", False, "", ("account", "accountname", "accountid")),
        MapField("stop", "Stop loss", False, "the planned stop price; leave on (none) if the file has none",
                 ("stoploss", "stoplossprice", "initialstop", "stopprice", "sl")),
        MapField("tp", "Take profit", False, "a price; leave on (none) if the file has none",
                 ("takeprofit", "takeprofitprice", "profittarget", "targetprice", "target", "tp", "tp1", "target1",
                  "takeprofit1")),
        *(MapField(f"tp{n}", f"Take profit {n}", False, "only if the file has more than one take profit",
                   (f"tp{n}", f"target{n}", f"takeprofit{n}")) for n in (2, 3, 4)),
    ),
    KIND_FILLS: (
        MapField("symbol", "Symbol", True, "", ("symbol", "contract", "contractname", "instrument", "ticker",
                                                  "market", "product")),
        MapField("date", "Date / time", True, "the date, or date and time together",
                 ("datetime", "timestamp", "filldate", "tradedate", "date", "filltime", "executiontime", "exectime",
                  "tradetime", "closingtime", "time")),
        MapField("time", "Time", False, "only if the time is in its own column",
                 ("filltime", "executiontime", "exectime", "tradetime", "time")),
        MapField("side", "Buy / sell", False, "not needed if the quantity is negative for sells",
                 ("side", "bs", "buysell", "action", "direction", "type")),
        MapField("qty", "Quantity", True, "",
                 ("filledqty", "quantity", "qty", "contracts", "size", "volume", "lots", "amount")),
        MapField("price", "Price", True, "", ("fillprice", "avgprice", "avgfillprice", "price", "executionprice")),
        MapField("order_id", "Order / fill number", False, "helps to spot a file imported twice",
                 ("fillid", "executionid", "execid", "tradeid", "orderid", "id")),
        MapField("account", "Account", False, "", ("account", "accountname", "accountid")),
    ),
}


TARGET_FIELDS = ("tp", "tp2", "tp3", "tp4")


def _norm(header: str) -> str:
    return re.sub(r"[^a-z0-9]", "", header.lower())


def guess_kind(table: Table) -> str:
    names = {_norm(h) for h in table.headers}
    exits = any(re.search(r"exit|close|sellprice|priceout", n) for n in names)
    entries = any(re.search(r"entry|open|buyprice|pricein", n) for n in names)
    return KIND_TRADES if exits and entries else KIND_FILLS if any("price" in n for n in names) and \
        any(n in ("side", "bs", "buysell", "action") for n in names) else KIND_TRADES


def guess_mapping(table: Table, kind: str | None = None) -> dict:
    """A first go at which column is which, from the header names. The user checks it on the mapping step."""
    kind = kind or guess_kind(table)
    cols: dict[str, str] = {}
    taken: set[str] = set()
    normed = [(h, _norm(h)) for h in table.headers]
    for f in MAP_FIELDS[kind]:
        for word in f.words:
            hit = next((h for h, n in normed if n == word and h not in taken), None)
            if hit:
                cols[f.key] = hit
                taken.add(hit)
                break
    if cols.get("time") and not cols.get("date"):   # a lone "Time" column is the date / time
        cols["date"] = cols.pop("time")
    stamps = [r.cells.get(cols.get("date", "").lower(), "") for r in table.rows[:300]]
    if kind == KIND_TRADES and cols.get("exit_date"):
        stamps += [r.cells.get(cols["exit_date"].lower(), "") for r in table.rows[:300]]
    return {"kind": kind, "cols": cols, "day_first": detect_day_first(stamps), "zone": ""}


def missing_fields(mapping: dict) -> list[str]:
    """Labels of the required fields that have no column yet."""
    cols = mapping.get("cols", {})
    return [f.label for f in MAP_FIELDS[mapping.get("kind", KIND_TRADES)] if f.required and not cols.get(f.key)]


def _generic_zone(mapping: dict, zone: Zone | None) -> Zone:
    if zone is not None:
        return zone
    saved = mapping.get("zone")
    if isinstance(saved, str) and re.fullmatch(r"offset:-?\d{1,4}", saved):
        return Zone("", int(saved[7:]))
    if isinstance(saved, str) and saved in home_zone.choices():
        return Zone(saved)
    return Zone(home_zone.name(), why="the file doesn’t say which time zone its times are in, so "
                                    f"{home_zone.label()} is assumed", assumed=True)


def _stated_price(text: str, what: str, line: int, entry: float, comma: bool) -> tuple[float | None, str]:
    """A Stop loss or Take profit cell -> (price, why it can't be used). An empty cell or a 0 is no price at all."""
    value = parse_number(text, comma)
    if not text.strip() or value == 0:
        return None, ""
    if value is None:
        return None, f"can’t read the {what} “{text}” on row {line}"
    if value < 0:
        return None, f"the {what} on row {line} is {fmt_num(value)}: a price must be above zero"
    if not entry / 2 <= value <= entry * 2:   # 20 on a trade at 25600: never saved as a stop at 20
        return None, (f"the {what} {fmt_num(value)} on row {line} is too far from the entry {fmt_num(entry)} to be a "
                      "price (is it a distance or an amount?)")
    return value, ""


_NEVER_FILLED = re.compile(r"cancel|reject|expired|working|pending|inactive", re.I)


def _parse_generic(table: Table, mapping: dict, zone: Zone | None) -> Parsed:
    out = Parsed("generic")
    kind = mapping.get("kind") if mapping.get("kind") in MAP_FIELDS else KIND_TRADES
    picked = mapping.get("cols") if isinstance(mapping.get("cols"), dict) else {}
    cols = {k: v.lower() for k, v in picked.items() if isinstance(v, str) and v}
    lacking = missing_fields({"kind": kind, "cols": cols})
    if lacking:
        raise CsvError("Choose a column for: " + ", ".join(lacking) + ".")
    out.zone = _generic_zone(mapping, zone)
    comma = uses_decimal_comma(table)
    if kind == KIND_TRADES:
        out.stop_columns = (picked["stop"],) if "stop" in cols else ()
        out.target_columns = tuple(picked[k] for k in TARGET_FIELDS if k in cols)
        if out.stop_columns or out.target_columns:
            out.order_source = om.OrderSource("columns", "the file’s Stop loss / Take profit columns")
    else:
        out.order_source = om.OrderSource("none", none_reason=_NO_COLUMNS_FOR_FILLS)

    def cell(row: Row, key: str) -> str:
        return row.cells.get(cols.get(key, ""), "") if cols.get(key) else ""

    # 03/04/2026: what the file itself shows wins (a 25 can only be a day); your choice settles the rest
    dated = [cell(r, k) for r in table.rows for k in ("date", "exit_date")]
    lines = [r.line for r in table.rows for _ in range(2)]
    d, m = _settling_dates(dated)
    if d is not None and m is not None:   # both ways round in one file: 03/04/2026 could then be either
        raise CsvError("This file mixes day/month/year and month/day/year dates, so its dates can’t be read "
                       f"reliably: row {lines[d]} has “{dated[d]}” (day first) and row {lines[m]} has "
                       f"“{dated[m]}” (month first). Export it again with every date written the same way.")
    evidence = detect_day_first(dated)
    day_first = evidence if evidence is not None else mapping.get("day_first")
    if not isinstance(day_first, bool):
        day_first = True
    if evidence is None and any(_DMY.match(" ".join(v.split())) for v in dated):
        out.notes.append("Dates like 03/04/2026 are read as " +
                         ("day/month/year (3 April)" if day_first else "month/day/year (4 March)") +
                         ". Nothing in the file settles which it is, so check a date you know.")

    def stamp_of(row: Row, date_key: str, time_key: str, base: Stamp | None = None) -> tuple[Stamp | None, str]:
        d, t = cell(row, date_key), cell(row, time_key)
        text = f"{d} {t}" if d and t else d or t
        s = parse_datetime(d, day_first) if d else None
        clock = parse_clock(t) if t else None
        if s is not None and clock and (not s.has_time or (s.at.hour, s.at.minute, s.at.second) == (0, 0, 0)):
            h, mi, sec, offset, seconds = clock   # the date column (even "… 00:00:00") plus the time column
            s = Stamp(s.at.replace(hour=h, minute=mi, second=sec), offset if offset is not None else s.offset,
                      True, seconds)
        elif s is None and t and not d:
            s = parse_datetime(t, day_first)
        if s is None and base is not None and (only := parse_clock(d) if d else clock):   # a time with no date
            h, mi, sec, offset, seconds = only
            at = base.at.replace(hour=h, minute=mi, second=sec)
            if at < base.at:
                at += timedelta(days=1)   # earlier than the entry: the next day
            s = Stamp(at, offset if offset is not None else base.offset, True, seconds)
        return s, text

    order = _file_order([s.at if (s := stamp_of(r, "date", "time")[0]) else None for r in table.rows])
    signs = {q < 0 for r in table.rows if (q := parse_number(cell(r, "qty"), comma))}
    shorts_are_negative = True in signs
    if kind == KIND_FILLS and not cols.get("side") and signs == {False}:   # every row would be read as a buy
        raise CsvError("This file’s buys and sells can’t be told apart: no Buy / sell column is chosen and no "
                       "quantity has a minus sign. Choose the Buy / sell column (without one, sells need a "
                       "negative quantity).")
    offsets = set()
    fills = _Fills()
    spans = []
    guessed = False   # a direction that came from the P/L
    for i, row in enumerate(table.rows):
        symbol = clean_symbol(cell(row, "symbol"))
        qty = parse_number(cell(row, "qty"), comma)
        opened, opened_text = stamp_of(row, "date", "time")
        side = parse_side(cell(row, "side")) if cols.get("side") else None
        account = cell(row, "account")
        if kind == KIND_FILLS:
            price = parse_number(cell(row, "price"), comma)
            if not price and _NEVER_FILLED.search(row.get("status")):   # TradingView's own export lists every order
                out.skipped += 1
                continue
            if side is None and qty and (not cols.get("side") or (qty < 0 and not cell(row, "side"))):
                side = "sell" if qty < 0 else "buy"
            why = ("no symbol" if not symbol else "no quantity" if not qty else "no price" if price is None else
                   "the price isn’t above zero" if price <= 0 else
                   f"can’t read the date / time “{opened_text}”" if opened is None else
                   f"can’t tell buy from sell (“{cell(row, 'side')}”)" if side is None else "")
            if why:
                at = to_local(opened, out.zone) if opened is not None else None
                out.problems.append(Problem(row.line, why, row.text, account, symbol if symbol and qty else "", at))
                continue
            if opened.offset is not None:
                offsets.add(opened.offset)
            ident = cell(row, "order_id")
            at = to_local(opened, out.zone)
            root, contract = split_contract(symbol, at.year)
            symbol = contract or symbol
            key = (f"csv:generic:{account}|{symbol}|{side}|{fmt_num(abs(qty))}|{fmt_num(price)}|{opened_text}"
                   f"|{ident}#")
            n = 1
            while key + str(n) in fills.by_key:   # two identical fills in the same second are two fills
                n += 1
            fills.add(Fill(symbol, root, side, abs(qty), price, at, key + str(n), ident if ident.isdigit() else "",
                           account, row.line, order(i), opened.has_time))
            continue
        entry, exit_ = parse_number(cell(row, "entry_price"), comma), parse_number(cell(row, "exit_price"), comma)
        pnl = parse_number(cell(row, "pnl"), comma) if cols.get("pnl") else None
        closed, closed_text = (stamp_of(row, "exit_date", "exit_time", opened)
                               if cols.get("exit_date") or cols.get("exit_time") else (None, ""))
        from_pnl, unsure, by_sign = False, "", False
        if side is None and qty and not cell(row, "side"):
            if qty < 0:
                side = "sell"
            elif shorts_are_negative:
                side = "buy"   # the file marks shorts with a minus, so a plain quantity is a long
            elif (not cols.get("side") and pnl and entry is not None and exit_ is not None and exit_ != entry
                  and opened is not None):   # only the P/L gives it away, where fees can't have changed its sign
                root = split_contract(symbol, opened.at.year)[0]
                won, unsure = _won(pnl, root, qty, entry, exit_)
                from_pnl = won is not None
                by_sign = won is False and root not in FILL_POINT_VALUES
                side = None if won is None else "buy" if won == (exit_ > entry) else "sell"
        why = ("no symbol" if not symbol else "no quantity" if not qty else
               "no entry price" if entry is None else "the entry price isn’t above zero" if entry <= 0 else
               "no exit price" if exit_ is None else "the exit price isn’t above zero" if exit_ <= 0 else
               f"can’t read the entry date / time “{opened_text}”" if opened is None else
               f"can’t read the exit date / time “{closed_text}”" if closed_text and closed is None else
               ("can’t tell long from short" + (
                   f" (“{cell(row, 'side')}”)" if cell(row, "side") else
                   f": no direction column, and the P/L doesn’t settle it ({unsure})" if unsure else
                   ": no direction column, and the quantity isn’t negative for shorts"))
               if side is None else "")
        if why:
            span = _row_span(out.zone, opened, closed if closed_text else opened)   # no exit given: an instant
            out.problems.append(Problem(row.line, why, row.text, account, symbol if symbol and qty else "", *span))
            continue
        guessed = guessed or from_pnl
        for st in (opened, closed):
            if st is not None and st.offset is not None:
                offsets.add(st.offset)
        o = to_local(opened, out.zone)
        cl = to_local(closed, out.zone) if closed is not None else o
        exit_known = closed is not None and closed.has_time
        root, contract = split_contract(symbol, o.year)
        symbol = contract or symbol
        if closed is not None and not closed.has_time:   # the exit is a date only: compare the days
            if cl.date() < o.date():
                out.problems.append(Problem(row.line, "the exit is before the entry", row.text, account, symbol,
                                            cl, o))
                continue
            cl = o if cl.date() == o.date() else cl
        elif cl < o:
            out.problems.append(Problem(row.line, "the exit is before the entry", row.text, account, symbol, cl, o))
            continue
        long = side == "buy"
        base = f"csv:generic:{account}|{symbol}|{fmt_num(abs(qty))}|{fmt_num(entry)}|{fmt_num(exit_)}|{opened_text}"
        n = 1
        while f"{base}#{n}|in" in fills.by_key:
            n += 1
        keys = (f"{base}#{n}|in", f"{base}#{n}|out")
        fills.add(Fill(symbol, root, "buy" if long else "sell", abs(qty), entry, o, keys[0], "", account, row.line,
                       has_time=opened.has_time))
        fills.add(Fill(symbol, root, "sell" if long else "buy", abs(qty), exit_, cl, keys[1], "", account, row.line,
                       has_time=exit_known))
        spans.append((o, cl, order(i), keys))
        out.pairs.append(Pair(account, symbol, abs(qty), pnl, keys, row.line, by_sign))
        for key in ("stop", *TARGET_FIELDS):   # stated on the row itself, so tied to its two fills
            price, error = _stated_price(cell(row, key), "stop loss" if key == "stop" else "take profit", row.line,
                                         entry, comma)
            if price is not None or error:
                out.orders.append(om.OrderRecord(
                    account.strip(), symbol, "sell" if long else "buy", om.STOP if key == "stop" else om.LIMIT, om.STATED,
                    () if price is None else (price,), bound_in=keys[0], bound_out=keys[1], line=row.line,
                    label=f"the “{picked[key]}” column", error=error))
    if kind == KIND_TRADES:
        _rank_pairs(fills, spans)
    if guessed:
        out.notes.append("This file has no long / short column, so each trade’s direction was worked out from its "
                         "P/L and its prices. Check a trade you know.")
    out.fills = fills.order
    if offsets and _has_offset(table, cols):
        out.zone = Zone("", next(iter(offsets)), "every time in the file states its own UTC offset") \
            if len(offsets) == 1 else Zone("UTC", why="every time in the file states its own UTC offset")
        out.zone_fixed = True
    out.pnl_note = ("as the file states it" if cols.get("pnl") and kind == KIND_TRADES
                    else "worked out from the prices, before commissions and fees")
    return out


def _has_offset(table: Table, cols: dict) -> bool:
    """Every time in the mapped date columns carries its own UTC offset."""
    seen = False
    for row in table.rows[:300]:
        for key in ("date", "time", "exit_date", "exit_time"):
            v = row.cells.get(cols.get(key, ""), "") if cols.get(key) else ""
            if not v:
                continue
            s = parse_datetime(v)
            clock = parse_clock(v) if s is None else None
            offset = s.offset if s is not None else clock[3] if clock else None
            if s is not None and not s.has_time:
                continue
            if s is None and clock is None:
                continue
            if offset is None:
                return False
            seen = True
    return seen


# Stops and targets: which formats list orders, and for the others why a trade from them has none (the sentence
# every such trade carries). A format gets a reader when one of its exports is known to list orders.
ORDER_READERS = {"tradovate_orders": _read_tradovate_orders}
ORDER_PARTNERS = {"tradovate_fills": "tradovate_orders"}   # a file of trades -> the report that holds its orders
_NO_ORDERS_PAIRED = ("this report doesn’t list stop or target orders. For stops and targets, import the Fills report "
                     "together with the Orders report")
_NO_COLUMNS_FOR_FILLS = ("a file with one fill per row has no stop-loss or take-profit column. If your file has one "
                         "finished trade per row, choose that under “Each row is”")
NO_ORDERS = {
    "tradovate_fills": "the Fills report doesn’t list stop or target orders. Pick the Orders report together with it",
    "tradovate_performance": _NO_ORDERS_PAIRED,
    "tradovate_positions": _NO_ORDERS_PAIRED,
    "deepcharts": "a DeepCharts Strategy Report has no stop-loss or take-profit columns, so they are left for you "
                  "to type in",
    "generic": "no Stop loss or Take profit column was chosen for this file (Back to columns to choose them)",
}


def too_many_files(n: int) -> CsvError:
    return CsvError("Pick one file, or the Tradovate Fills report together with its Orders report. You picked "
                    f"{n} files.")


def sort_files(tables: list[Table]) -> tuple[Table, Table | None]:
    """The files picked together -> (the one the trades come from, the Orders report beside it or None). What each
    file is decides, never its name or the order they were picked in. Raises CsvError for files that can't be
    imported together."""
    if len(tables) > 2:
        raise too_many_files(len(tables))
    if len(tables) == 1:
        return tables[0], None
    first, second = ((t, detect_format(t)) for t in tables)
    if first[1] in ORDER_READERS:
        first, second = second, first
    (trades, fmt), (other, other_fmt) = first, second

    def named(t: Table, f: str | None) -> str:
        return FORMATS[f][1].replace(" · ", " ") if f else t.name

    if fmt in ORDER_READERS:
        raise CsvError("These are two Orders reports. Pick one, or one Orders report with its Fills report.")
    if other_fmt not in ORDER_READERS:
        if fmt and other_fmt and fmt != other_fmt and FORMATS[fmt][0] == FORMATS[other_fmt][0]:
            raise CsvError(f"These are two reports of the same trades ({named(trades, fmt)} and "
                           f"{named(other, other_fmt)}). Pick just one (the Fills report is the most exact), plus the "
                           "Orders report for stops and targets.")
        raise CsvError(f"These are two files of trades ({trades.name} and {other.name}). Import them one at a time.")
    if ORDER_PARTNERS.get(fmt) == other_fmt:
        return trades, other
    if fmt in ("tradovate_performance", "tradovate_positions"):
        raise CsvError("The Orders report can only be combined with the Fills report. A "
                       f"{FORMATS[fmt][1].split(' · ')[1]} has no order numbers, so a stop or target that filled can’t "
                       "be tied to its trade and stopped-out trades would be misread. Pick the Fills report with the "
                       "Orders report.")
    raise CsvError(f"The Orders report is from Tradovate and {trades.name} isn’t a Tradovate Fills report, so they "
                   "can’t be combined.")


def parse(table: Table, fmt: str, zone: Zone | None = None, mapping: dict | None = None,
          pc_offset: int | None = None) -> Parsed:
    """Rows -> fills. `zone` overrides the detected time zone; `pc_offset` (minutes) is the UTC offset of the PC
    that downloaded a Tradovate report, for every row of it. Left out, it is worked out from this PC's clock on the
    file's own date (see _tradovate_zone). Raises CsvError when the file can't be read reliably."""
    try:
        if fmt == "tradovate_fills":
            out = _parse_tradovate_fills(table, zone, pc_offset)
        elif fmt == "tradovate_orders":
            out = _parse_tradovate_orders(table, zone, pc_offset)
        elif fmt in ("tradovate_performance", "tradovate_positions"):
            out = _parse_tradovate_pairs(table, zone, pc_offset, fmt == "tradovate_positions")
        elif fmt == "deepcharts":
            out = _parse_deepcharts(table, zone)
        elif fmt == "generic":
            out = _parse_generic(table, mapping or guess_mapping(table), zone)
        else:
            raise CsvError(f"Unknown format: {fmt}")
    except (OverflowError, ArithmeticError) as e:   # a date or number far outside anything real
        raise CsvError(f"A value in this file is out of range ({e}), so it can’t be read.") from e
    if out.order_source.kind == "none" and not out.order_source.none_reason:
        out.order_source = om.OrderSource("none", none_reason=NO_ORDERS[fmt])
    out.rows = len(table.rows) + len(table.problems)   # every row under the header, readable or not
    out.problems = sorted(table.problems + out.problems, key=lambda p: p.line)
    return out


# ---- 4. fills -> trades (flat to flat) ------------------------------------------------------------------------

NEW, DUPLICATE, OPEN, DOUBT = "new", "duplicate", "open", "doubt"
# OPEN: not a whole trade (no closing fill, or it closes something from before the file): can't be imported.
# DOUBT: a fill of this contract couldn't be read, so the trade may be wrong: unticked, but yours to tick.


@dataclass
class Candidate(Position):
    """One trade the import would create: a position (see positions.py) and what the import knows about it."""
    file_pnl: float | None = None
    status: str = NEW
    duplicate_of: int | None = None
    certain: bool = False        # a duplicate for sure (the very same fills), not just a look-alike
    reason: str = ""             # why it's flagged, in words
    include: bool = True
    saved_id: int | None = None  # the journal trade it became, once saved (never saved twice)
    doubt: str = ""              # why it was in DOUBT before it was flagged as a duplicate (a re-check puts it back)
    protection: om.Protection | None = None   # its stop loss, take profits and risk, or why not (see protect)
    closed_by: list = field(default_factory=list)   # the orders that closed it, as tracking.Order (see protect)
    update: Update | None = None   # what the file's orders add to the journal trade it already is (Preview.mark)

    @property
    def fills(self) -> list[Fill]:
        return sorted(self.entries + self.exits, key=lambda f: (f.at, f.seq))

    @property
    def entry_at(self) -> datetime:
        return min(f.at for f in self.entries) if self.entries else self.start_at

    @property
    def start_at(self) -> datetime:
        """The first thing known about it (the entry; for fills that only close something older, the first of them)."""
        return min(f.at for f in self.entries + self.exits)

    @property
    def exit_at(self) -> datetime | None:
        return max(f.at for f in self.exits) if self.exits else None

    @property
    def has_entry_time(self) -> bool:
        return all(f.has_time for f in self.entries or self.exits)

    @property
    def has_exit_time(self) -> bool:
        return bool(self.exits) and all(f.has_time for f in self.exits)

    @property
    def exact_entry(self) -> float | None:
        """The average entry as the fill review works it out: what the risk is worked out from."""
        return round(average(self.entries), 6) if self.entries else None

    def _average(self, fills: list[Fill]) -> float | None:
        price = average(fills)
        if price is None:
            return None
        places = max(len(fmt_num(f.price).partition(".")[2]) for f in fills)
        return round(price, min(places + 2, 8))

    @property
    def entry_price(self) -> float | None:
        return self._average(self.entries)

    @property
    def exit_price(self) -> float | None:
        return self._average(self.exits)

    @property
    def price_pnl(self) -> float | None:
        """Dollars from the fills themselves: (sold − bought) × the contract's dollars per point. None when the
        journal doesn't know that contract's value (CONTRACT_SPECS in config.py)."""
        value = FILL_POINT_VALUES.get(self.root)
        if value is None or self.status == OPEN:
            return None
        bought = sum(f.qty * f.price for f in self.entries + self.exits if f.side == "buy")
        sold = sum(f.qty * f.price for f in self.entries + self.exits if f.side == "sell")
        return round((sold - bought) * value, 2)

    @property
    def pnl(self) -> float | None:
        return self.file_pnl if self.file_pnl is not None else self.price_pnl

    @property
    def result(self) -> str:
        """win / loss / breakeven: from the P/L, or from the price move when the dollars aren't known."""
        pnl = self.pnl
        if pnl is None:   # no dollar value for this contract: the price move itself (1.0850 -> 1.0853 is a win)
            move = (self.exit_price or 0) - (self.entry_price or 0)
            move = move if self.direction == "long" else -move
            flat = abs(move) <= 1e-9 * max(1.0, abs(self.entry_price or 0))
            return "breakeven" if flat else "win" if move > 0 else "loss"
        return trade_exits.result(pnl)

    @property
    def trade_date(self) -> str:
        return self.entry_at.date().isoformat()

    @property
    def trade_time(self) -> str:
        return self.entry_at.strftime("%H:%M") if self.has_entry_time else ""

    @property
    def exit_time(self) -> str:
        return self.exit_at.strftime("%H:%M") if self.has_exit_time and self.has_entry_time else ""

    @property
    def days_later(self) -> int:
        """How many calendar days after the entry it was closed (1 = it crossed midnight)."""
        return (self.exit_at.date() - self.entry_at.date()).days if self.exit_at else 0

    @property
    def lines(self) -> list[int]:
        return sorted({f.line for f in self.entries + self.exits})


def _walk(account: str, fills: list[Fill]) -> list[Candidate]:
    """One account's fills in one contract, oldest first -> trades from flat to flat. A position left open at the
    end comes last, with status OPEN."""
    out = walk(fills, Candidate, account)
    if not out[-1].complete:
        out[-1].status, out[-1].include = OPEN, False
        out[-1].reason = "still open at the end of the file (no closing fill), so it can’t be imported yet"
    openers, closers = [f for c in out for f in c.entries], [f for c in out for f in c.exits]
    reversing = {f.order_id for f in openers} & {f.order_id for f in closers} - {""}
    for group, opens in ((openers, True), (closers, False)):
        for f in group:
            f.opens = opens if f.order_id in reversing else None
    return out


def _with_its_entry(fills: list[Fill], held: dict, groups: dict, account_ids: dict[str, int]) -> list[Fill]:
    """One account's fills in one contract, with those of the trade that is open in the journal (fill_review.Held) put
    before them when the file starts after it was last read: its exit must not read as another trade's entry. Not when
    two accounts of the file have the contract: whose trade it is isn't known then. Nor when the file's account is to be
    saved to another journal account than the open trade's: a trade of another account (your real one beside a Paper
    one, say) that starts the other way round is a trade of its own, not that one's exit."""
    first = fills[0]
    contract = symbol_contract(first.symbol, first.root, first.at.year)
    open_one = held.get(contract)
    target = account_ids.get(first.account)
    if (open_one is None or first.at <= open_one.last_at
            or first.side == open_one.fills[0].side or sum(symbol == first.symbol for _account, symbol in groups) > 1
            or target is not None and open_one.trade.account_id not in (None, target)):
        return fills
    return [Fill(first.symbol, first.root, f.side, f.qty, f.price, f.at, f.key, f.order_id, first.account, first.line)
            for f in open_one.fills] + fills


def build(parsed: Parsed, held: dict | None = None, account_ids: dict[str, int] | None = None) -> list[Candidate]:
    """Groups fills into trades: per account and contract, a trade opens from flat and ends when flat again.
    Contracts = the biggest position held; entry / exit = the size-weighted averages of the opening / closing fills.

    A position still open at the end of the file comes back with status OPEN (never importable), with a note on
    the preview: the journal can't tell that apart from a file that starts part-way through a position. A row of a
    contract that couldn't be read leaves a hole: the trades it may have been a part of come back as DOUBT
    (unticked), see _doubt; so do the trades whose long or short is only a guess, see _doubt_directions. A row that
    doesn't even name its contract can't be placed; a note says so. `held`: the positions that are open in the journal,
    by contract, and `account_ids` the journal account each of the file's accounts is saved to (see _with_its_entry)."""
    out: list[Candidate] = []
    groups: dict[tuple[str, str], list[Fill]] = {}
    for f in sorted(parsed.fills, key=lambda f: (f.at, f.seq)):
        groups.setdefault((f.account, f.symbol), []).append(f)
    unread: dict[tuple[str, str], list[Problem]] = {}
    for p in parsed.problems:
        if p.symbol:
            unread.setdefault((p.account, p.symbol), []).append(p)
    for (account, symbol), fills in groups.items():
        cands = _walk(account, _with_its_entry(fills, held, groups, account_ids or {}) if held and not parsed.pairs else fills)
        lopsided = cands[-1].status == OPEN
        bad = unread.get((account, symbol))
        if bad:
            _doubt(cands, symbol, bad, lopsided)
        elif lopsided:
            note = (f"{symbol} doesn’t end flat in this file: either a position was still open when it was "
                    "downloaded, or the file starts part-way through one. If it starts part-way, the trades of "
                    f"{symbol} below are paired wrongly, so check them against what you remember.")
            if note not in parsed.notes:
                parsed.notes.append(note)
        out.extend(cands)
    out.sort(key=lambda c: (c.start_at, min(f.seq for f in c.entries + c.exits)))
    _assign_file_pnl(out, parsed.pairs)
    _doubt_directions(out, parsed.pairs)
    lost = sorted(p.line for p in parsed.problems if not p.symbol)
    if lost and any(c.status != OPEN for c in out):
        belongs, was, it, that = (("it belongs", "it was", "it", "that row") if len(lost) == 1 else
                                  ("they belong", "they were", "them", "those rows"))
        note = (f"{row_words(lost).capitalize()} couldn’t be read well enough to tell which contract {belongs} to, so "
                f"if {was} part of a trade, that trade is short of {it}. Check the trades near {that} against what "
                "you remember.")
        if note not in parsed.notes:
            parsed.notes.append(note)
    return out


def _doubt(cands: list[Candidate], symbol: str, bad: list[Problem], lopsided: bool):
    """Puts in DOUBT (unticked) the trades of one account and contract that unreadable rows of it may have been a
    part of. When the contract doesn't end flat, a missing fill has thrown off everything after it: every trade
    that ends after the first of those rows. When it does end flat (always, in a paired report: a row that can't be
    read takes its buy and its sell with it), a trade can still be short of a row and look complete: every trade
    whose time span touches a row's time, and every trade of the contract for a row whose time couldn't be read.
    Single fills that are missing and still leave the contract flat cancel each other out (a buy and a sell), so
    the trades between the first and the last of them are no better."""
    known = [p.at for p in bad if p.at is not None]
    since = min(known) if len(known) == len(bad) else None
    timeless = sorted(p.line for p in bad if p.at is None)
    single = sorted((p.at, p.line) for p in bad if p.at is not None and p.until is None)
    for c in cands:
        if c.status == OPEN:
            continue
        if lopsided:
            if since is None or c.exit_at >= since:
                c.status, c.include = DOUBT, False
                c.reason = (f"a {symbol} fill on row {min(p.line for p in bad)} couldn’t be read and the fills after "
                            "it don’t add up, so this trade may be wrong: check it before ticking it")
            continue
        inside = sorted(p.line for p in bad if p.at is not None
                        and c.start_at <= (p.until or p.at) and p.at <= c.exit_at)
        if inside:
            c.status, c.include = DOUBT, False
            c.reason = (f"{symbol} {row_words(inside)} couldn’t be read and {'falls' if len(inside) == 1 else 'fall'} "
                        "within this trade, so this trade may be wrong (too few contracts, too little P/L): check it "
                        "before ticking it")
        elif timeless:
            c.status, c.include = DOUBT, False
            c.reason = (f"{symbol} {row_words(timeless)} couldn’t be read, {'its' if len(timeless) == 1 else 'their'} "
                        "time included, so this trade may be wrong (it could be short of a part): check it before "
                        "ticking it")
        elif len(single) > 1 and single[0][0] <= c.exit_at and c.start_at <= single[-1][0]:
            c.status, c.include = DOUBT, False
            c.reason = (f"{symbol} {row_words(sorted(line for _at, line in single))} couldn’t be read and this trade "
                        "lies between them, so this trade may be wrong (it could be short of a part): check it "
                        "before ticking it")


def _doubt_directions(cands: list[Candidate], pairs: list[Pair]):
    """Puts in DOUBT (unticked) the trades made from a row whose long or short was read from the sign of a loss
    alone (Pair.unsure): the row has no direction, and the journal has no dollar value for its contract to tell a
    real loss from a small winner whose fees came to more than it made (which is a trade the other way round)."""
    rows = {key: p.line for p in pairs if p.unsure for key in p.keys}
    for c in cands:
        if c.status != NEW:
            continue   # one already in doubt keeps its reason
        lines = sorted({rows[key] for f in c.entries + c.exits if (key := _base_key(f.key)) in rows})
        if lines:
            c.status, c.include = DOUBT, False
            c.reason = (f"{c.symbol} {row_words(lines)} {'doesn’t' if len(lines) == 1 else 'don’t'} say long or short, "
                        f"and the journal has no dollar value for {c.root} to tell a loss from a small winner eaten "
                        f"by fees, so {c.direction} was taken from the sign of the P/L alone: check it before "
                        "ticking it")


def _base_key(key: str) -> str:
    """A fill's key without the /open or /close a reversal adds."""
    return key[:-6] if key.endswith("/close") else key[:-5] if key.endswith("/open") else key


def _uncovered(c: Candidate, parsed: Parsed) -> str:
    """Why the file's orders can't be tied to this trade at all ("" when they can). A filled stop or target is
    tied to its trade by its order number, so a trade needs the order number of every one of its fills (and, with a
    separate Orders file, each of those numbers proved to be in it)."""
    if parsed.order_source.kind != "orders":
        return ""
    ids = [f.order_id for f in c.fills]
    if not all(ids):
        return _DAMAGED_IDS
    return next((parsed.order_gaps[n] for n in ids if n in parsed.order_gaps), "")


def _position(ref: int, c: Candidate, parsed: Parsed) -> om.Position:
    """A trade as order_match needs it."""
    why = _uncovered(c, parsed)
    return om.Position(
        ref=ref, account=c.account.strip(), symbol=clean_symbol(c.symbol), root=c.root, long=c.direction == "long",
        state={OPEN: "open", DOUBT: "doubt"}.get(c.status, "closed"),
        entry_prices=tuple(f.price for f in c.entries), entry_price=c.entry_price,
        exits=tuple((f.price, f.order_id) for f in c.exits), contracts=c.contracts, traded=c.traded,
        entry_at=c.entry_at if c.entries else None, exit_at=c.exit_at,
        timed=c.has_entry_time and (c.has_exit_time or not c.exits),
        entry_order_ids=frozenset(f.order_id for f in c.entries if f.order_id),
        exit_order_ids=frozenset(f.order_id for f in c.exits if f.order_id),
        entry_keys=frozenset(_base_key(f.key) for f in c.entries),
        exit_keys=frozenset(_base_key(f.key) for f in c.exits), covered=not why, uncovered_why=why,
        first_entry_id=c.entries[0].order_id if c.entries else "",
        first_entry_qty=tracking.base(c).entry_qty if c.entries else None, exact_entry=c.exact_entry)


def protect(parsed: Parsed, cands: list[Candidate]) -> None:
    """Gives every trade its `protection`: the stop loss, take profits and risk the file's orders show for it, or
    the reason there is none. Pass every trade build() made of the file (open and doubtful ones too): a trade's
    neighbours decide whether an order between them can be told apart."""
    if parsed.order_source.kind == "columns":
        return _protect_from_columns(parsed, cands)
    positions = [_position(n, c, parsed) for n, c in enumerate(cands)]
    # Trades that only the Orders file knows of get nothing themselves, but an order can be theirs. One that looks
    # unfinished ends at its last fill: the rest of it may be in the Fills file.
    beside = [replace(_position(n, c, parsed), state="doubt", exit_at=max(f.at for f in c.fills))
              for n, c in enumerate(build(Parsed(parsed.format, fills=parsed.order_fills)), start=len(cands))]
    filled = {o.order_id: o for o in parsed.orders if o.order_id and not o.error}
    for c, found in zip(cands, om.match(positions + beside, parsed.orders, parsed.order_source)):
        c.protection = found
        c.closed_by = [tracking.Order(o.kind, o.prices, status=o.status, order_id=o.order_id)
                       for number in {f.order_id for f in c.exits} if (o := filled.get(number))]


def tracked(c: Candidate) -> tracking.Track:
    """What the file proves about a trade's stops, targets and exits, to keep with it. Where `protection` gives no stop
    because an order can't be trusted or placed, neither does this."""
    found = c.protection
    if found is None:
        return tracking.track(c, (), unclear="no orders were read")
    if found.stop_state in (om.UNCLEAR, om.UNCOVERED, om.NO_SOURCE):
        out = tracking.track(c, found.orders, unclear=found.stop_note)
    else:
        out = tracking.track(c, found.orders).with_risk(found.risk)
    return trade_exits.told(out, c, [*c.closed_by, *found.orders])


def _protect_from_columns(parsed: Parsed, cands: list[Candidate]):
    """protect() for a file whose rows state their own stop loss and take profits. A cell belongs to its row and to
    nothing else, so each trade is matched with the cells of its own rows; which columns were chosen, and which cells
    are empty or unusable, is known here, so the sentences about that are written here too."""
    cells: dict[str, list[om.OrderRecord]] = {}
    for o in parsed.orders:
        cells.setdefault(o.bound_in, []).append(o)
        cells.setdefault(o.bound_out, []).append(o)

    def columns(names: tuple[str, ...]) -> str:
        return f"the {', '.join(f'“{n}”' for n in names)} column{'s' * (len(names) != 1)}"

    for n, c in enumerate(cands):
        at = _position(n, c, parsed)
        mine = list(dict.fromkeys(o for f in c.entries + c.exits for o in cells.get(_base_key(f.key), ())))
        # rows that overlap can end up split over two trades: then nothing on them is used, and the matcher says so
        whole = at.state == "closed" and all(o.bound_in in at.entry_keys and o.bound_out in at.exit_keys for o in mine)
        bad_targets = [o for o in mine if whole and o.error and o.kind == om.LIMIT]
        used = [o for o in mine if o not in bad_targets]
        (c.protection,) = om.match([at], used, parsed.order_source)
        if whole:
            p, on_rows = c.protection, row_words(c.lines)
            stops = [o for o in used if o.kind == om.STOP]
            unread = next((o.error for o in stops if o.error), "")
            without = sorted(set(c.lines) - {o.line for o in stops})
            if unread:
                p.stop_note = unread
            elif not stops:
                p.stop_note = f"no stop loss in {columns(parsed.stop_columns)} on {on_rows}"
            elif p.stop_state == om.SEVERAL:
                prices = " / ".join(fmt_num(v) for v in dict.fromkeys(o.prices[0] for o in stops))
                p.stop_note = (f"{row_words([o.line for o in stops])} are one trade but state different stop losses "
                               f"({prices}), so the planned stop isn’t known")
            elif p.stop_state == om.MOVED:
                p.stop_state = om.UNCLEAR   # a cell can't show that a stop was moved, only that it isn't the planned one
            elif without:
                p.risk, p.risk_note = None, (f"{row_words(without)} of this trade state{'s' * (len(without) == 1)} no "
                                             "stop loss, so type the risk in")
            notes = [p.target_note.removeprefix(f"no take profit for this trade in {parsed.order_source.label}. ")]
            if not any(o.kind == om.LIMIT for o in used):
                notes = [] if bad_targets else [f"no take profit in {columns(parsed.target_columns)} on {on_rows}"]
            errors = [o.error for o in bad_targets]
            p.target_note, p.target_check = ". ".join(notes + errors), ". ".join(errors)
        if not parsed.stop_columns:
            c.protection.stop_state = om.NO_SOURCE
            c.protection.stop_note = "no Stop loss column was chosen for this file (Back to columns to choose one)"
        if not parsed.target_columns:
            c.protection.target_note = "no Take profit column was chosen for this file (Back to columns to choose one)"


def _assign_file_pnl(cands: list[Candidate], pairs: list[Pair]):
    """The P/L the file states, summed over the paired rows a trade's own fills came from (rows are matched by
    their fills, never by time, so two trades in the same minute can't take each other's). Only used when those
    rows cover the whole trade and every one has a P/L; otherwise the P/L is worked out from the prices."""
    if not pairs:
        return
    owners: dict[str, set[int]] = {}
    for n, c in enumerate(cands):
        if c.status == OPEN:
            continue
        for f in c.entries + c.exits:
            owners.setdefault(_base_key(f.key), set()).add(n)
    totals: dict[int, list] = {}
    for p in pairs:
        both = owners.get(p.keys[0], set()) & owners.get(p.keys[1], set())
        if len(both) != 1:
            continue
        qty_pnl_ok = totals.setdefault(next(iter(both)), [0.0, 0.0, True])
        qty_pnl_ok[0] += p.qty
        if p.pnl is None:
            qty_pnl_ok[2] = False
        else:
            qty_pnl_ok[1] += p.pnl
    for n, (qty, pnl, complete) in totals.items():
        if complete and abs(qty - cands[n].traded) < 1e-6:
            cands[n].file_pnl = round(pnl, 2)


# ---- 5. already in the journal? --------------------------------------------------------------------------------

def _trade_at(t) -> datetime | None:
    try:
        return datetime.fromisoformat(f"{t.trade_date}T{t.trade_time or '00:00'}")
    except ValueError:
        return None


def _scoped_key(key: str, account_id: int) -> str:
    """The key a fill is stored under when a trade of another journal account already holds the plain one (a file
    without an account column, imported once for each copied account). The /open or /close of a reversal stays
    last."""
    base = _base_key(key)
    return f"{base}@account:{account_id}{key[len(base):]}"


def _plain_key(key: str) -> str:
    """A stored key as the file itself has it (without the account _scoped_key adds)."""
    return re.sub(r"@account:\d+(?=(?:/open|/close)?$)", "", key)


def _broker_numbered(key: str) -> bool:
    """A key made of Tradovate's own fill or order number, which belongs to one real account and is never used
    twice: the same key is the same fill whichever journal account is chosen, never a copied account's own."""
    return key.startswith(("csv:tradovate:fill:", "csv:tradovate:order:"))


def _same_side(f: Fill, stored: Linked) -> bool:
    """The same market, side and half of a reversal."""
    if stored.root and not same_market(f.root, stored.root):
        return False
    if stored.side and stored.side != f.side:
        return False
    return same_half(f, stored)


def _same_order(f: Fill, stored) -> bool:
    """An order number alone proves nothing (another file's numbers may start at 1 again; both halves of a reversal
    carry the same one). It only counts when the stored fill is the same market and side, the same half of a
    reversal, and within a few minutes."""
    if not isinstance(stored, Linked):
        return True   # a bare trade id: the caller vouches for it
    if not _same_side(f, stored):
        return False
    return stored.at is None or abs((stored.at - f.at).total_seconds()) <= ORDER_SECONDS


def _order_time_gap(f: Fill, stored) -> float | None:
    """Seconds between a fill and a stored one that is the same order at another time of day: a broker's long order
    number, the same market, side, half of a reversal, quantity and price. That is one fill read on two clocks (a
    wrong time zone, or an hour of daylight saving), not two fills. None when it isn't."""
    if not isinstance(stored, Linked) or stored.at is None or stored.qty is None or stored.price is None:
        return None
    if not (f.order_id.isdigit() and len(f.order_id) >= ORDER_LONG_DIGITS) or not stored.root or not stored.side:
        return None
    if not _same_side(f, stored) or abs(stored.qty - f.qty) > EPS:
        return None
    if abs(stored.price - f.price) > 1e-6 * max(1.0, abs(f.price)):
        return None
    gap = abs((stored.at - f.at).total_seconds())
    return gap if gap > ORDER_SECONDS else None


def _order_twins(fills: list[Fill], order_links: dict, skip) -> tuple[dict[str, int], set[int]]:
    """Pairs the file's fills with the stored fills of the same order (_same_order), the closest in time first. A
    stored fill is the twin of no more of the file than its own quantity: of an order filled in two parts, of
    which the journal holds one, one part is that stored fill and the other is new. (The quantities are pooled, so
    one stored order still covers the parts a Fills report splits it into, and the other way round.)
    skip(fill, stored) leaves a stored fill out. Returns (fill key -> trade id, the id()s of the stored fills
    used up)."""
    near = []
    for n, f in enumerate(fills):
        stored = order_links.get(f.order_id) if f.order_id else None
        for one in stored if isinstance(stored, (list, tuple)) else ():
            if isinstance(one, Linked) and not skip(f, one) and _same_order(f, one):
                gap = abs((one.at - f.at).total_seconds()) if one.at is not None else 0.0
                near.append((gap, n, f, one))
    twins: dict[str, int] = {}
    need = {f.key: f.qty for _gap, _n, f, _one in near}
    left = {id(one): one.qty if one.qty is not None else float("inf") for _gap, _n, _f, one in near}
    for _gap, _n, f, one in sorted(near, key=lambda x: x[:2]):
        used = min(need[f.key], left[id(one)])
        if used <= EPS:
            continue
        need[f.key] -= used
        left[id(one)] -= used
        twins.setdefault(f.key, one.trade_id)
    return twins, {key for key, qty in left.items() if qty <= EPS}


def _flag(c: Candidate, trade_id: int, certain: bool, reason: str):
    """Marks a candidate as already in the journal, and unticks it."""
    if c.status == DOUBT:
        c.doubt = c.reason
    c.status, c.duplicate_of, c.include, c.certain, c.reason = DUPLICATE, trade_id, False, certain, reason


def mark_duplicates(cands: list[Candidate], trades: list, fill_links: dict[str, int] | None = None,
                    order_links: dict | None = None, account_ids: dict[str, int] | None = None,
                    file_fills: list[Fill] | None = None, zone_assumed: bool = False,
                    zone_fixed: bool = False) -> None:
    """Flags candidates that are already in the journal and unticks them.
      certain   the very same fills are already on a trade (this file, or part of it, was imported before; or
                the fill review already brought in the same orders)
      probable  the very same fills are on a trade of another journal account, and the file names no account: it
                may be a copied account's own trade, which only you can say (tick it to import it for this one)
      probable  the same order (a broker's long order number, same market, side, size and price) is already on a
                trade, at another time of day: one of the two was read in the wrong time zone
      certain   a journal trade with the same market, date, entry minute, size and entry price
      probable  a journal trade in the same market that started within DUPLICATE_MINUTES, at about the same price
      probable  a journal trade saved under another market's symbol (or none) that started within a minute of it, at
                an entry price within DUPLICATE_PRICE: this trade saved under the wrong symbol
      probable  only when the file's time zone is a guess (zone_assumed): a journal trade in the same market with
                the same size and entry price, a whole number of half-hours away
    `trades` are db.Trade objects; fill_links maps trade_fills.fill_key -> trade id; order_links maps an order number
    to the fills stored under it (Linked, see fill_review.journal_links()); account_ids maps an account name in the
    file to the journal account it will be saved to: a look-alike on another account is a different trade (a copied
    account), not a duplicate. file_fills are all the fills of the file, when `cands` is only some of its trades;
    zone_fixed says the file states its own zone (there is no box to change)."""
    fill_links, order_links, account_ids = fill_links or {}, order_links or {}, account_ids or {}
    by_id = {t.id: t for t in trades}
    if file_fills is None:
        file_fills = [f for c in cands for f in c.entries + c.exits]
    own = {f.key for f in file_fills}
    claimed: set[int] = set()

    def copied(f: Fill, trade_id: int) -> bool:
        """A file without an account column can be the trades of a copied account: the same fills on a trade of
        another journal account may be that account's own, not this trade over again. Never a fill that carries
        the broker's own number."""
        t, target = by_id.get(trade_id), account_ids.get(f.account)
        return (not f.account and not _broker_numbered(f.key) and target is not None and t is not None
                and t.account_id is not None and t.account_id != target)

    def not_this_one(f: Fill, one: Linked) -> bool:
        # a copied account's own; or a stored fill that is in this file under its own key, so it can't be f too
        return copied(f, one.trade_id) or _plain_key(one.key) in own

    twins, used_up = _order_twins(file_fills, order_links, not_this_one)
    for c in cands:
        if c.status in (OPEN, DUPLICATE):
            continue
        fills = c.fills
        target = account_ids.get(c.account) if not c.account else None
        hits, moved, elsewhere = [], [], []
        for f in fills:
            found = fill_links.get(_scoped_key(f.key, target)) if target is not None else None
            if found is None:
                found = fill_links.get(f.key)
                if found is not None and copied(f, found):
                    elsewhere.append(found)
                    found = None
            if found is None and f.order_id:
                found = twins.get(f.key)
                stored = order_links.get(f.order_id)
                for one in stored if isinstance(stored, (list, tuple)) else [] if stored is None else [stored]:
                    if found is not None:
                        break
                    if not isinstance(one, Linked):   # a bare trade id: the caller vouches for it
                        found = None if copied(f, one) else one
                        continue
                    if not_this_one(f, one) or id(one) in used_up:
                        continue   # used up: a nearer fill of this file is that stored fill
                    gap = _order_time_gap(f, one)
                    if gap is not None:
                        moved.append((one.trade_id, gap))
            hits.append(found)
        real = [h for h in hits if h is not None]
        if real:
            trade_id = max(set(real), key=real.count)
            whole = len(real) == len(fills)
            where = trade_words(by_id[trade_id]) if trade_id in by_id else f"#{trade_id}"
            _flag(c, trade_id, whole, f"already in your journal: the trade of {where} has these exact fills" if whole
                  else f"some of these fills are already on the trade of {where}")
        elif elsewhere:
            trade_id = max(set(elsewhere), key=elsewhere.count)
            _flag(c, trade_id, False,
                  ("these exact fills are" if len(elsewhere) == len(fills) else "some of these fills are")
                  + f" already on the trade of {trade_words(by_id[trade_id])}, on another account: tick this one only "
                    "if it is that trade copied to the account chosen here")
        elif moved:
            ids = [trade_id for trade_id, _gap in moved]
            trade_id = max(set(ids), key=ids.count)
            gap = next(gap for one, gap in moved if one == trade_id)
            where = trade_words(by_id[trade_id]) if trade_id in by_id else f"#{trade_id}"
            _flag(c, trade_id, False,
                  f"the order number matches the trade of {where} already in your journal, but the time differs by "
                  f"{apart_words(gap)}: " + ("that trade may have been imported with the wrong time zone" if zone_fixed
                                        else "check the “Times in the file” box"))
        else:
            continue
        claimed.add(trade_id)

    by_day: dict[str, list] = {}
    for t in trades:
        at, root = _trade_at(t), journal_root(t.symbol)
        if at is not None and root:
            by_day.setdefault(t.trade_date, []).append((t, at, root))
    # What the trades that have fills were opened with: a long is never the twin of a short, and one that opened with
    # the very same fill is that trade, however much was added to it since.
    opening: dict[int, Linked] = {}
    for one in (one for stored in order_links.values() if isinstance(stored, (list, tuple)) for one in stored):
        if isinstance(one, Linked) and one.opens and (
                one.trade_id not in opening or one.at < opening[one.trade_id].at):
            opening[one.trade_id] = one

    def opens_with(c: Candidate, one: Linked | None) -> bool:
        f = min(c.entries, key=lambda f: (f.at, f.seq), default=None)
        return (f is not None and one is not None and f.has_time and one.price is not None and f.side == one.side
                and abs((f.at - one.at).total_seconds()) <= 60
                and abs(f.price - one.price) <= DUPLICATE_PRICE * one.price)

    options = []
    for n, c in enumerate(cands):
        if c.status not in (NEW, DOUBT):
            continue
        entry_at, entry_price, timed = c.entry_at, c.entry_price, c.has_entry_time
        start = entry_at.replace(second=0, microsecond=0)
        target = account_ids.get(c.account)
        near = [x for d in (-1, 0, 1) for x in by_day.get((start.date() + timedelta(days=d)).isoformat(), ())]
        for t, at, root in near:
            if t.id in claimed or not same_market(c.root, root):
                continue
            first = opening.get(t.id)
            if c.status == NEW and c.entries and first is not None and first.side != c.entries[0].side:
                continue
            known = opens_with(c, first)
            if target is not None and t.account_id is not None and t.account_id != target:
                continue
            both_priced = bool(t.entry_price) and bool(entry_price)
            apart = abs(t.entry_price - entry_price) / abs(entry_price) if both_priced else None
            if apart is not None and apart > DUPLICATE_PRICE and not known:
                continue
            if t.trade_time and timed:
                gap = abs((at - start).total_seconds()) / 60
                if gap > DUPLICATE_MINUTES:
                    continue
            else:   # one of them has no time: the same day, and the prices must both be known and agree
                if t.trade_date != c.trade_date or not both_priced:
                    continue
                gap = float(DUPLICATE_MINUTES)
            same = (gap < 1 and root == c.root and both_priced and apart <= 1e-6
                    and (t.contracts is None or abs(t.contracts - c.contracts) < EPS))
            # the best twin first: an exact one, then its first fill, then the closest price, then the closest time
            options.append((0 if same else 1 if known else 2,
                            round(apart, 5) if apart is not None else DUPLICATE_PRICE / 2,
                            gap, n, c, t, same))
    for _rank, _price, _gap, _n, c, t, same in sorted(options, key=lambda o: o[:4]):
        if c.status not in (NEW, DOUBT) or t.id in claimed:
            continue   # each journal trade can only be the twin of one imported trade
        claimed.add(t.id)
        _flag(c, t.id, same,
              f"already in your journal: the trade of {trade_words(t)} has the same time, size and entry price"
              if same else
              f"looks like the trade of {trade_words(t)} already in your journal (same market, about the same time)")
    # A trade saved under another market's symbol, or none, is never the same market as the file's. At the same minute
    # and this trade's own price it is this trade all the same: a symbol picked wrong (gold's prices under MNQ), as a
    # market's price is far from any other's. After the checks above, so the right symbol always wins.
    wrong = []
    for n, c in enumerate(cands):
        if c.status not in (NEW, DOUBT) or not c.has_entry_time or not c.entry_price:
            continue
        start = c.entry_at.replace(second=0, microsecond=0)
        target = account_ids.get(c.account)
        for t in trades:
            at = _trade_at(t)
            if (t.id in claimed or at is None or not t.trade_time or not t.entry_price
                    or same_market(c.root, journal_root(t.symbol))):
                continue
            if target is not None and t.account_id is not None and t.account_id != target:
                continue
            gap = abs((at - start).total_seconds()) / 60
            apart = abs(t.entry_price - c.entry_price) / abs(c.entry_price)
            if gap <= 1 and apart <= DUPLICATE_PRICE:
                wrong.append((apart, gap, n, c, t))
    for _apart, _gap, _n, c, t in sorted(wrong, key=lambda o: o[:3]):
        if c.status not in (NEW, DOUBT) or t.id in claimed:
            continue
        claimed.add(t.id)
        _flag(c, t.id, False, f"looks like the trade of {trade_words(t)} already in your journal, but that one is "
                              f"saved as {t.symbol.strip() or 'no symbol'}: check its symbol")
    if not zone_assumed:
        return
    # Last, so it never takes a trade a closer check wanted: the file's clock is a guess, and the same trade read on
    # the wrong clock sits a whole number of half-hours away (nearly every time zone is that far from the others).
    far = []
    for n, c in enumerate(cands):
        if c.status not in (NEW, DOUBT) or not c.has_entry_time or not c.entry_price:
            continue
        start = c.entry_at.replace(second=0, microsecond=0)
        target = account_ids.get(c.account)
        near = [x for d in (-2, -1, 0, 1, 2) for x in by_day.get((start.date() + timedelta(days=d)).isoformat(), ())]
        for t, at, root in near:
            if t.id in claimed or not t.trade_time or not same_market(c.root, root):
                continue
            if target is not None and t.account_id is not None and t.account_id != target:
                continue
            if t.contracts is None or abs(t.contracts - c.contracts) >= EPS or not t.entry_price:
                continue
            if abs(t.entry_price - c.entry_price) / abs(c.entry_price) > 1e-6:
                continue
            minutes = round(abs((at - start).total_seconds()) / 60)
            if minutes % 30 == 0 and 30 <= minutes <= ZONE_HOURS * 60:
                far.append((minutes, n, c, t))
    for minutes, _n, c, t in sorted(far, key=lambda o: o[:2]):
        if c.status not in (NEW, DOUBT) or t.id in claimed:
            continue
        claimed.add(t.id)
        _flag(c, t.id, False,
              f"looks like the trade of {trade_words(t)} already in your journal, but {apart_words(minutes * 60)} "
              "apart: check the “Times in the file” box")


# ---- filling in what's missing on a trade already in the journal -----------------------------------------------

@dataclass
class Update:
    """What an Orders file adds to one trade already in the journal (see plan_update): blanks only. Nothing else about
    the trade is ever written."""
    trade_id: int
    label: str                             # how the trade is named to you: "1 Dec 2026, 1:35 am"
    sets: dict = field(default_factory=dict)          # column -> value, only for columns that are blank now
    take_profits: tuple[float, ...] | None = None     # the list of take-profit orders, when it says more than the price
    seen: dict = field(default_factory=dict)          # Database.fill_guard when this was planned
    own: dict = field(default_factory=dict)           # column -> what the trade has now (None = blank)
    kept: list[str] = field(default_factory=list)     # what was there already, in words
    blank: dict = field(default_factory=dict)         # column -> why it stays blank
    risk_note: str = ""                    # how the risk to fill in was worked out
    pnl: float = 0.0                       # the trade's P/L, which is never changed
    track: tracking.Track | None = None    # all that the file shows of its stops, targets and exits
    closes: closing.Found | None = None    # the trade is still open in the journal, and this is how it closed
    fills: list[Fill] = field(default_factory=list)   # (closes) the file's fills of it
    said: list[str] = field(default_factory=list)     # (closes) what closing it will do, in words
    ask: bool = False                      # (closes) the file can't show whether some of it is still open
    ending: object = None                  # the trade as it will be (a db.Trade) when how it ended is filled in too
    nothing: str = ""                      # why nothing is filled in ("" when something is)
    blocked: bool = False                  # the file had something for this trade, but it was left alone

    @property
    def adds(self) -> bool:
        return (bool(self.sets) or self.take_profits is not None or self.closes is not None
                or self.ending is not None)

    @property
    def unfinished(self) -> bool:
        """Is the stop loss or the risk still blank once `sets` is on the trade?"""
        return any(self.own[column] is None and column not in self.sets for column in ("stop_price", "risk_amount"))

    def added(self) -> str:
        """'stop loss 25580, take profit 25640, risk $80.00'"""
        if self.closes is not None:
            return " ".join(self.said).removesuffix(".")
        words = [word + " " + (money(self.sets[column], signed=False) if column == "risk_amount" else
                               fmt_num(self.sets[column]))
                 for column, word in FILLED_IN.items() if column in self.sets]
        if self.take_profits is not None and len(self.take_profits) > 1:
            words.append(f"the list of its take-profit orders ({' · '.join(map(fmt_num, self.take_profits))})")
        elif self.take_profits is not None and "target_price" not in self.sets:
            words.append(f"a note of its take-profit order ({fmt_num(self.take_profits[0])})")
        if self.ending is not None:
            words.append("its partials" if self.ending.exits else "how it ended")
        return ", ".join(words)

    def leave_alone(self, why: str):
        self.sets, self.take_profits, self.ending, self.nothing, self.blocked = {}, None, None, why, True


LOOK_ALIKE = "only a look-alike, not tied by order number"
FILLED_IN = {"stop_price": "stop loss", "target_price": "take profit", "risk_amount": "risk"}


def beyond(stored_fills, fills: list[Fill]) -> list[Fill] | None:
    """What `fills` (a trade of a file, its entry first) have that an open trade's `stored_fills` don't yet; None when
    they don't have all of the stored ones or it went the other way, so it is another trade. A fill is known by its order
    number, or where one of the two has none by its side, minute and price. A part of a fill counts: a file can list in
    pieces what the fill review saw as one order."""
    if sum(r["qty"] if r["side"] == fills[0].side else -r["qty"] for r in stored_fills) < EPS:
        return None
    left = [f.qty for f in fills]
    for r in stored_fills:
        at, wanted = datetime.fromisoformat(r["filled_at"]), r["qty"]
        for n, f in enumerate(fills):
            alike = (f.order_id == r["order_id"] if f.order_id and r["order_id"] else
                     abs(f.price - r["price"]) <= DUPLICATE_PRICE * r["price"]
                     and (abs((f.at - at).total_seconds()) <= 60 if f.has_time else f.at.date() == at.date()))
            if alike and f.side == r["side"]:
                taken = min(left[n], wanted)
                left[n], wanted = left[n] - taken, wanted - taken
        if wanted > EPS:
            return None
    return [f if qty == f.qty else replace(f, qty=qty) for f, qty in zip(fills, left) if qty > EPS]


def how_it_closed(c: Candidate) -> closing.Found:
    """What a file shows of a trade that is still open in the journal."""
    p = c.protection

    def risk(entry, stop, contracts) -> tuple[float | None, str]:
        if p is not None and (entry, stop, contracts) == (c.entry_price, p.stop, c.contracts):
            return p.risk, p.risk_note
        return om.risk_and_rr(c.root, c.exact_entry if entry == c.entry_price else entry, stop, None, contracts,
                              contracts + c.traded - c.contracts)[:2]

    return closing.Found(c.entry_price, c.contracts, p and p.stop, p and p.target, risk, tracked(c), True, c.exit_price,
                         c.exit_time, c.result, c.pnl, exit_days=c.days_later if c.exit_time else 0)


def exact_link(c: Candidate, order_source: om.OrderSource, fill_links: dict[str, int], order_links: dict,
               stored_fills) -> int | None:
    """The journal trade this one is for certain, so that its blanks may be filled in, else None. Every fill must be on
    that one trade, by Tradovate's own fill or order number, and the trade must hold no other fill and no other
    quantity (`stored_fills` = its trade_fills rows). A look-alike never qualifies, however alike it is."""
    if order_source.kind != "orders" or c.status != DUPLICATE or c.duplicate_of is None:
        return None
    fills = c.entries + c.exits
    for f in fills:
        if not f.order_id:
            return None
        if _broker_numbered(f.key) and f.key in fill_links:
            on = {fill_links[f.key]}
        else:
            on = {one.trade_id for one in order_links.get(f.order_id, ()) if _same_order(f, one)}
        if on != {c.duplicate_of}:
            return None
    keys, orders = {f.key for f in fills}, {(f.order_id, f.side) for f in fills}
    if any(r["fill_key"] not in keys and (r["order_id"], r["side"]) not in orders for r in stored_fills):
        return None
    for side in ("buy", "sell"):
        stored = sum(r["qty"] for r in stored_fills if r["side"] == side)
        if abs(stored - sum(f.qty for f in fills if f.side == side)) > EPS:
            return None
    return c.duplicate_of


def plan_update(t, c: Candidate, seen: dict, busy_id: int | None = None) -> Update:
    """What the stop loss, take profits and risk found for `c` add to `t`, the journal trade it is (a db.Trade). Only
    blanks are filled, nothing typed is replaced, and nothing at all is written on a trade whose P/L is worked out from
    these values. `seen`: Database.fill_guard, read before `t` was. `busy_id`: the trade being edited right now."""
    p, long = c.protection, c.direction == "long"
    out = Update(t.id, trade_words(t), seen=seen, pnl=t.pnl, track=tracked(c), own={
        "stop_price": t.stop_price, "target_price": t.target_price, "risk_amount": t.risk_amount})
    entry = c.entry_price if t.entry_price is None else t.entry_price

    def wrong_side(price: float, winning: bool) -> bool:
        return (price - entry if long == winning else entry - price) <= EPS * max(1.0, abs(entry))

    def same(mine: float | None, of_fills: float | None) -> bool:
        return mine is not None and of_fills is not None and abs(mine - of_fills) <= 1e-6 * abs(of_fills)

    for column, word, mine, found, note in (("stop_price", "stop loss", t.stop_price, p.stop, p.stop_note),
                                            ("target_price", "take profit", t.target_price, p.target, p.target_note)):
        if mine is not None:
            differs = found is not None and not same(mine, found)
            out.kept.append(f"your {word} {fmt_num(mine)}" + (f" (the orders show {fmt_num(found)})" if differs else ""))
        elif found is None:
            out.blank[column] = note
        elif column in t.offered:
            out.blank[column] = f"you left the {word} blank, so it stays blank"
        elif wrong_side(found, winning=column == "target_price"):
            out.blank[column] = (f"the orders show a {word} at {fmt_num(found)}, on the wrong side of the entry in your "
                                 f"journal ({fmt_num(entry)}), so it wasn’t filled in")
        else:
            out.sets[column] = found

    stop, target = (out.sets.get(column, out.own[column]) for column in ("stop_price", "target_price"))
    unlike = " and ".join(word for word, ours, fills in (("entry price", t.entry_price, c.entry_price),
                                                         ("contracts", t.contracts, c.contracts))
                          if not same(ours, fills))
    risk, why = None, ""
    if t.risk_amount is not None:
        out.kept.append(f"your risk {money(t.risk_amount, signed=False)}")
    elif stop is None:
        why = om.NO_RISK
    elif "risk_amount" in t.offered:
        why = "you left the risk blank, so it stays blank"
    elif unlike:
        why = f"risk not filled in: the {unlike} in your journal and in the fills aren’t the same"
    elif same(stop, p.stop):   # (also when an earlier import put it there: the same file must say the same again)
        risk, why = p.risk, p.risk_note
    elif wrong_side(stop, winning=False):
        why = f"your stop loss {fmt_num(stop)} isn’t on the losing side of the entry, so the risk can’t be worked out"
    else:   # a stop of your own covers the whole position: there is no order whose quantity would say otherwise
        risk, why, _rr = om.risk_and_rr(c.root, c.exact_entry, stop, None, t.contracts, c.traded)
    if risk is not None:
        out.sets["risk_amount"], out.risk_note = risk, why
    elif why:
        out.blank["risk_amount"] = why

    if t.rr is None and not t.rr_manual and not unlike and {"stop_price", "target_price"} & set(out.sets):
        rr = risk_reward(t.entry_price, stop, target)[0]
        if rr is not None:
            out.sets["rr"] = rr
    if p.targets and not t.take_profits and "target_price" not in out.blank:
        if "target_price" in out.sets or len(p.targets) > 1 or not same(target, p.target):
            out.take_profits = p.targets   # (a single price that is the trade's own already says nothing new)

    ending = closing.told_better(t, out.track)[0]
    if ending is not None and (ending.exits or t.exits) and ending.pnl == t.pnl:
        out.ending = ending   # (a blank Outcome is left to you on a trade that was there already)

    if not out.adds and out.ending is None:
        left = [why for column, why in out.blank.items() if column != "risk_amount" or stop is not None]
        out.nothing = ". ".join(left) or "it already has a stop loss, take profit and risk"
    elif t.id == busy_id:
        out.leave_alone("open in the editor with unsaved changes: not touched. Save or discard it, then import the "
                        "Orders file again")
    elif (t.exits and not closing.from_fills(t, out.track)) or (t.exit_outcome and not t.pnl_override):
        out.leave_alone("the P/L is worked out from the Outcome (or the partial exits), and adding the stop or risk "
                        "would change it")
    elif c.doubt:
        out.leave_alone("some of the rows around it in this file couldn’t be read, so nothing was taken from it")
    return out


def _has_part_of(db, t, c: Candidate) -> bool:
    """Does a closed trade still have the result of a file of closed pairs that was made while part of it was open?"""
    stored, first = db.trade_fills(t.id), min(c.entries, key=lambda f: (f.at, f.seq))
    return (bool(stored) and all(r["fill_key"].startswith("csv:") and not r["order_id"] for r in stored)
            and sum(r["qty"] for r in stored) < sum(f.qty for f in c.fills) - EPS
            and any(r["side"] == first.side and r["price"] == first.price
                    and abs((datetime.fromisoformat(r["filled_at"]) - first.at).total_seconds()) <= 60 for r in stored)
            and closing.follows_fills(t, db.written(t.id)))


# ---- the whole thing, for the preview -------------------------------------------------------------------------

@dataclass
class Preview:
    table: Table
    parsed: Parsed
    candidates: list[Candidate]

    @property
    def new(self) -> list[Candidate]:
        return [c for c in self.candidates if c.status == NEW]

    @property
    def doubtful(self) -> list[Candidate]:
        return [c for c in self.candidates if c.status == DOUBT]

    def mark(self, db, account_ids: dict[str, int] | None = None, busy_id: int | None = None):
        """(Re)checks every trade against the journal as it is now. Flags from an earlier check are cleared first
        (a trade that was in doubt before it was flagged is in doubt again, unticked); which rows are ticked follows
        the fresh flags. With an Orders file, what it adds to the trades already there is worked out too (`update`);
        `busy_id` is the trade open in the editor with unsaved changes."""
        for c in self.candidates:
            c.update = None
            if c.status == DUPLICATE:
                c.status, c.reason, c.include = (DOUBT, c.doubt, False) if c.doubt else (NEW, "", True)
                c.duplicate_of, c.certain, c.doubt = None, False, ""
        fill_links, order_links = journal_links(db)
        mark_duplicates(self.candidates, db.trades(open_too=True), fill_links, order_links, account_ids,
                        zone_assumed=self.parsed.zone.assumed, zone_fixed=self.parsed.zone_fixed)
        if self.parsed.order_source.kind == "orders":
            self._plan_updates(db, fill_links, order_links, busy_id)
        self._plan_closing(db, account_ids or {}, busy_id)

    def _plan_closing(self, db, account_ids: dict[str, int], busy_id: int | None):
        """A trade that is still open in the journal is closed by the trade of the file that it is."""
        may_close = {t.id: t for t in db.read_open()}
        for c in (c for c in self.duplicates if c.duplicate_of in may_close):
            t = may_close[c.duplicate_of]
            if not t.is_open and not _has_part_of(db, t, c):
                continue
            u = c.update = Update(t.id, trade_words(t), own={name: getattr(t, name) for name in FILLED_IN})
            if not t.is_open:
                u.pnl = t.pnl
                u.leave_alone("it was imported before all of it had closed, so its contracts and P/L are only those of "
                              "the part that had. Correct them on that trade")
                continue
            copied = not c.account and account_ids.get("") not in (None, t.account_id)
            if t.id == busy_id:
                u.leave_alone("open in the editor with unsaved changes: not closed. Save or discard it, then import "
                              "the file again")
            elif c.doubt:
                u.leave_alone("still open in your journal, but some of the rows around it in this file couldn’t be "
                              "read, so it wasn’t closed")
            elif c.account and account_ids.get(c.account) not in (None, t.account_id) and not c.certain:
                u.leave_alone("still open in your journal on another account, so it wasn’t closed")
            elif copied or beyond(db.trade_fills(t.id), c.entries + c.exits) is None:
                u.leave_alone("still open in your journal, but its fills there aren’t in this trade of the file, so it "
                              "wasn’t closed")
            elif self.parsed.pairs and (seen := last_seen_open(db, t.id)) and seen > c.exits[-1].at:
                u.leave_alone("still open when it was last seen, after the exits in this file, so it wasn’t "
                              "closed")
            else:
                u.closes, u.fills, u.pnl, u.ask = how_it_closed(c), c.entries + c.exits, c.pnl, bool(self.parsed.pairs)
                after, _mine, u.said = closing.brought_up_to_date(t, u.closes, db.written(t.id))
                u.own = {name: getattr(after, name) for name in FILLED_IN}

    def _plan_updates(self, db, fill_links: dict[str, int], order_links: dict, busy_id: int | None):
        known = [c for c in self.duplicates if c.protection is not None]
        # The guards first, then the trades: a change in between is caught when saving, never written over.
        seen = {trade_id: db.fill_guard(trade_id) for trade_id in {c.duplicate_of for c in known}}
        trades = {t.id: t for t in db.trades()} if known else {}
        for c in known:
            t = trades.get(c.duplicate_of)
            if t is None:
                continue   # deleted this very moment
            c.update = plan_update(t, c, seen[t.id], busy_id)
            if c.update.adds and exact_link(c, self.parsed.order_source, fill_links, order_links,
                                            db.trade_fills(t.id)) is None:
                tied = any(f.key in fill_links or f.order_id in order_links for f in c.fills)
                c.update.leave_alone("its fills in this file and in your journal don’t match exactly" if tied else
                                     LOOK_ALIKE)

    def mark_late(self, db, cands: list[Candidate], account_ids: dict[str, int] | None = None) -> list[Candidate]:
        """Checks only `cands` (the ticked trades, just before saving) against the journal as it is now, and returns
        those that have turned up there since the last check. Every other flag is left as it is."""
        fill_links, order_links = journal_links(db)
        # a journal trade already matched to another row of this file is that row's twin, not a new look-alike
        taken = {c.duplicate_of for c in self.candidates if c.status == DUPLICATE}
        fresh = [c for c in cands if c.status in (NEW, DOUBT)]
        mark_duplicates(fresh, [t for t in db.trades(open_too=True) if t.id not in taken], fill_links, order_links,
                        account_ids,
                        file_fills=[f for c in self.candidates for f in c.entries + c.exits],
                        zone_assumed=self.parsed.zone.assumed, zone_fixed=self.parsed.zone_fixed)
        return [c for c in fresh if c.status == DUPLICATE]

    @property
    def duplicates(self) -> list[Candidate]:
        return [c for c in self.candidates if c.status == DUPLICATE]

    @property
    def still_open(self) -> list[Candidate]:
        return [c for c in self.candidates if c.status == OPEN]

    @property
    def accounts(self) -> list[str]:
        """Account names in the file, in order of appearance ([''] when the file has no account column)."""
        seen: list[str] = []
        for c in self.candidates:
            if c.account not in seen:
                seen.append(c.account)
        return seen or [""]

    def summary(self) -> str:
        n = len([c for c in self.candidates if c.status != OPEN])
        bits = [f"{self.parsed.rows} row{'s' * (self.parsed.rows != 1)} → {n} trade{'s' * (n != 1)}",
                f"{len(self.new)} new"]
        closes = [c for c in self.duplicates if c.update is not None and c.update.closes is not None]
        if closes:
            bits.append(f"{len(closes)} open in your journal")
        known = [c for c in self.duplicates if c not in closes]
        if known:
            bits.append(f"{len(known)} already in your journal" if all(c.certain for c in known)
                        else f"{len(known)} look like duplicates")
        if self.doubtful:
            bits.append(f"{len(self.doubtful)} to check")
        if self.still_open:
            bits.append(f"{len(self.still_open)} still open")
        if self.parsed.problems:
            k = len(self.parsed.problems)
            bits.append(f"{k} row{'s' * (k != 1)} couldn’t be read")
        return "  ·  ".join(bits)

    def protection_summary(self) -> str:
        """How many trades the file gives a stop loss and a take profit for, or why it gives none ("" when there is
        no whole trade to say it about). "By hand" counts the trades that will still lack a stop or the risk in the
        journal: what one that is there already has, or gets filled in, isn't missing."""
        found = [c.protection for c in self.candidates if c.status != OPEN]
        if not found:
            return ""
        if self.parsed.order_source.kind == "none":   # a reason is a few words, or a whole sentence with its full stop
            return f"No stops or targets: {self.parsed.order_source.none_reason.removesuffix('.')}."
        missing = check = 0
        for c in self.candidates:
            if c.status == OPEN or (c.status == DUPLICATE and c.update is None):
                continue   # nothing becomes of it
            u, p = c.update, c.protection
            missing += (p.stop is None or p.risk is None) if u is None else u.unfinished
            check += bool(p.target_check) and (u is None or "target_price" in u.sets)
        bits = [f"Stop loss found for {sum(p.stop is not None for p in found)} of {len(found)} "
                f"trade{'s' * (len(found) != 1)}",
                f"take profit for {sum(p.target is not None for p in found)}", f"{missing} to fill in by hand"]
        if check:
            bits.append(f"{check} take profit{'s' * (check != 1)} to check")
        return "  ·  ".join(bits)


def preview(table: Table, fmt: str, db=None, zone: Zone | None = None, mapping: dict | None = None,
            pc_offset: int | None = None, account_ids: dict[str, int] | None = None,
            orders_table: Table | None = None, busy_id: int | None = None) -> Preview:
    """`orders_table`: the Orders report picked beside `table` (see sort_files), read for stops and targets only.
    `busy_id`: see Preview.mark. `account_ids` (the journal account each of the file's accounts is saved to) also
    decides which trades open in the journal the file can go on with (see build)."""
    parsed = parse(table, fmt, zone, mapping, pc_offset)
    if orders_table is not None:
        _orders_beside(orders_table, parsed)
    out = Preview(table, parsed, build(parsed, known_positions(db).still_open if db is not None else None, account_ids))
    protect(parsed, out.candidates)
    if db is not None:
        out.mark(db, account_ids, busy_id)
    return out


# ---- 6. saving ---------------------------------------------------------------------------------------------------

TODO_LABEL = "Imported, missing stop or risk"   # the Journal's tick box that lists unfinished()


def unfinished(db) -> list:
    """Imported trades still missing a stop loss or the risk, newest first."""
    tag_id = import_tag_id(db)
    if tag_id is None:
        return []
    return db.trades("WHERE is_open = 0 AND (stop_price IS NULL OR risk_amount IS NULL) "
                     "AND id IN (SELECT trade_id FROM trade_tags WHERE tag_id = ?)", (tag_id,))


def unfinished_count(db) -> int:
    tag_id = import_tag_id(db)
    if tag_id is None:
        return 0
    return db.conn.execute(
        "SELECT COUNT(*) FROM trades WHERE is_open = 0 AND (stop_price IS NULL OR risk_amount IS NULL) "
        "AND id IN (SELECT trade_id FROM trade_tags WHERE tag_id = ?)", (tag_id,)).fetchone()[0]


def to_trade(c: Candidate, known_symbols: list[str], account_id: int | None, tag_id: int | None):
    """The journal trade for one candidate. Only what the file knows is set: the strategy, notes and screenshots
    stay blank for you to add, and so do the stop loss, take profit and risk unless the file itself gave them
    (c.protection). How the trade ended is filled in later, by closing.put_ending: the P/L stays the broker's."""
    from db import Trade  # here, so the parsers still import without the database
    pnl = c.pnl
    t = Trade(
        account_id=account_id,
        trade_date=c.trade_date,
        trade_time=c.trade_time,
        exit_time=c.exit_time,
        exit_days=c.days_later if c.exit_time else 0,   # held overnight or longer: the duration counts every day
        symbol=journal_symbol(c.root, known_symbols),
        outcome=c.result,
        amount=abs(round(pnl, 2)) if pnl else 0.0,
        entry_price=c.entry_price,
        exit_price=c.exit_price,
        contracts=c.contracts,
        tag_ids={tag_id} if tag_id is not None else set(),
    )
    year = int(c.trade_date[:4])
    _root, contract = split_contract(c.symbol, year)   # the exact contract the file names: MGCZ6 -> MGCZ2026
    t.contract = (contracts.canonical(contract, year) if contract else "") or \
        contracts.from_date(t.symbol, t.trade_date, t.trade_time)
    found = c.protection
    if found is not None:   # (all blank when the file has no such source)
        t.stop_price, t.target_price, t.risk_amount = found.stop, found.target, found.risk
        t.rr, t.rr_manual = found.rr, False
    return t


@dataclass
class Saved:
    trade_ids: list[int] = field(default_factory=list)
    failed: list[tuple[Candidate, str]] = field(default_factory=list)
    backup: Path | None = None
    updated_ids: list[int] = field(default_factory=list)   # trades that were here already and had blanks filled in
    closed_ids: list[int] = field(default_factory=list)    # those of them that were still open, and are closed now
    update_skipped: list[tuple[Update, str]] = field(default_factory=list)


def backup_before(db) -> Path | None:
    """A copy of the whole journal from just before an import, kept beside the daily backups (the last 5)."""
    folder = DATA_DIR / "backups"
    try:
        folder.mkdir(exist_ok=True)
        target = folder / f"before-import-{datetime.now():%Y-%m-%d-%H%M%S}.db"
        db.backup_to(target)
    except Exception:  # noqa: BLE001 (a failed safety copy must not stop the import; the daily backup still exists)
        return None
    # The copy is made: tidying the older ones is a separate matter, and never a reason to say it wasn't.
    try:
        stale = sorted(folder.glob("before-import-*.db"))[:-5]
    except OSError:
        stale = []
    for old in stale:
        try:
            old.unlink(missing_ok=True)
        except OSError:   # held open by another program (OneDrive, a virus scanner): a later import tidies it
            pass
    return target


def save(db, cands: list[Candidate], account_ids: dict[str, int] | None = None, backup: bool = True,
         progress=None, updates: list[Update] | None = None) -> Saved:
    """Saves the candidates that are ticked (include) as journal trades, each through Database.save_trade and
    add_trade_fills, exactly like a trade created by the fill review. One that fails doesn't stop the rest and leaves
    nothing behind; a candidate is never saved twice. Every ticked one that isn't saved is in Saved.failed with the
    reason (only a position still open is passed over without a word: it can't be ticked). progress(done, total) is
    called after each one. `updates`: the trades already in the journal to fill blanks in on (Candidate.update). They
    are only touched once a safety copy of the journal has been made."""
    ticked = [c for c in cands if c.include and c.status != OPEN and c.saved_id is None]
    # One that closes a trade of the journal is that trade, ticked or not: never a second one.
    closes = [c.update for c in ticked if c.update is not None and c.update.closes is not None]
    ticked = [c for c in ticked if c.update not in closes]
    updates = list(updates or ()) + [u for u in closes if u not in (updates or ())]
    chosen = [c for c in ticked if c.exits and c.entries]
    out = Saved()
    out.failed = [(c, "it has no opening fill in this file, so it isn’t a whole trade" if c.exits else
                   "it has no closing fill in this file, so it isn’t a whole trade")
                  for c in ticked if not (c.exits and c.entries)]
    updates = [u for u in updates if u.adds]
    if not chosen and not updates:
        return out
    if backup:
        out.backup = backup_before(db)
    if chosen:
        _save_new(db, chosen, account_ids, progress, out)
    if backup and out.backup is None:
        out.update_skipped = [(u, "no safety copy of your journal could be made first: not touched") for u in updates]
    else:
        apply_updates(db, updates, out)
    return out


def apply_updates(db, updates: list[Update], out: Saved):
    """Writes what the preview showed, trade by trade, or nothing on a trade that has changed since. One that fails
    doesn't stop the rest; each one left alone is in Saved.update_skipped with the reason."""
    for u in updates:
        filled, missing = False, "its list of take-profit orders"
        try:
            if u.closes is not None:
                _close(db, u)
                out.updated_ids.append(u.trade_id)
                out.closed_ids.append(u.trade_id)
                continue
            filled = db.fill_blanks(u.trade_id, u.sets, u.seen)
            if not filled:
                out.update_skipped.append((u, "changed while this window was open: not touched"))
                continue
            if u.ending is not None:
                missing = "how it ended"
                db.fill_ending(u.ending)
            if u.take_profits is not None:
                missing = "its list of take-profit orders"
                db.set_take_profits(u.trade_id, u.take_profits)
            missing = "the record of its stops, targets and exits"
            if u.track is not None:
                db.save_track(u.trade_id, u.track)
            db.set_offered(u.trade_id, u.sets)
        except Exception as e:  # noqa: BLE001 (e.g. the database is locked)
            why = str(e) or type(e).__name__
            if not (filled and u.sets):
                out.update_skipped.append((u, f"not touched: {why}"))
                continue
            out.update_skipped.append((u, f"only {missing} is missing: {why}"))
        out.updated_ids.append(u.trade_id)


def _close(db, u: Update):
    """Closes an open trade with what the file shows (see closing.py)."""
    t = db.trade(u.trade_id)
    new = beyond(db.trade_fills(u.trade_id), u.fills) if t is not None and t.is_open else None
    if new is None:
        raise ValueError("it changed while this window was open")

    def link() -> list[str]:
        db.add_trade_fills(t.id, new)
        if u.closes.track.targets:
            db.set_take_profits(t.id, [x.price for x in u.closes.track.targets])
        return []
    closing.save(db, t, u.closes, link)


def _save_new(db, chosen: list[Candidate], account_ids: dict[str, int] | None, progress, out: Saved):
    tag_id = import_tag_id(db, create=True)
    account_ids = account_ids or {}
    known = db.symbols(active_only=False) + db.traded_symbols()
    holders = {t.id: t.account_id for t in db.trades(open_too=True)}
    for n, c in enumerate(sorted(chosen, key=lambda c: c.entry_at)):
        try:
            account_id = account_ids.get(c.account)
            t = to_trade(c, known, account_id, tag_id)
            track = tracked(c)
            if c.pnl is not None:
                closing.put_ending(t, track)
            fills = _fills_to_store(c, account_id, db.stored_fill_keys(), holders)
            with db.transaction():
                trade_id = db.save_trade(t)
                db.add_trade_fills(trade_id, fills)
                # add_trade_fills leaves a fill that is already on a trade where it is. Only a duplicate ticked on
                # purpose may be saved without them; anything else would be a trade that lost its fills unseen.
                if c.status != DUPLICATE and len(db.trade_fills(trade_id)) < len(fills):
                    raise ValueError("some of its fills are already on another trade in your journal, so it was left "
                                     "out: open the file again to see which trade that is")
                if c.protection is not None and c.protection.targets:
                    db.set_take_profits(trade_id, c.protection.targets)
                db.save_track(trade_id, track)
                if not any(f.order_id for f in fills):   # a file of closed pairs: more of this trade may still be open
                    db.set_written(trade_id, {name: getattr(t, name) for name in (*closing.LABELS, "exit_price", "pnl")
                                              if getattr(t, name) is not None})
                else:
                    db.set_offered(trade_id, [name for name in closing.LABELS if getattr(t, name) is not None])
            c.saved_id = trade_id
            holders[trade_id] = account_id
            out.trade_ids.append(trade_id)
            if t.symbol not in known:
                known.append(t.symbol)
        except Exception as e:  # noqa: BLE001
            out.failed.append((c, str(e) or type(e).__name__))
        if progress is not None:
            progress(n + 1, len(chosen))


def _fills_to_store(c: Candidate, account_id: int | None, linked: dict[str, int], holders: dict) -> list[Fill]:
    """The candidate's fills as they are stored. A file without an account column can be imported once for each
    copied account: a fill whose key is already on a trade of another journal account gets a key of this account's
    own (_scoped_key), so it is linked all the same and a second import for this account is recognised. A fill
    under the broker's own number is one fill on one real account, and keeps its key."""
    if c.account or account_id is None:
        return c.fills
    out = []
    for f in c.fills:
        holder = holders.get(linked.get(f.key))
        scoped = holder not in (None, account_id) and not _broker_numbered(f.key)
        out.append(replace(f, key=_scoped_key(f.key, account_id)) if scoped else f)
    return out


# ---- remembered choices ----------------------------------------------------------------------------------------

def saved_mapping(db, table: Table) -> dict | None:
    """The column mapping used the last time a file with this exact header row was imported (None if there is none,
    or what was remembered can't be read)."""
    try:
        found = json.loads(db.setting(MAPPINGS_SETTING) or "{}").get(table.signature)
    except (ValueError, AttributeError):
        return None
    if not isinstance(found, dict) or found.get("kind") not in MAP_FIELDS:
        return None
    have = {h.lower(): h for h in table.headers}   # the header may be in other capitals this time
    picked = found.get("cols") if isinstance(found.get("cols"), dict) else {}
    cols = {k: have[v.lower()] for k, v in picked.items()
            if isinstance(k, str) and isinstance(v, str) and v.lower() in have}
    zone = found.get("zone")
    ok_zone = isinstance(zone, str) and (zone in home_zone.choices() or re.fullmatch(r"offset:-?\d{1,4}", zone))
    day_first = found.get("day_first")
    return {"kind": found["kind"], "cols": cols, "day_first": day_first if isinstance(day_first, bool) else None,
            "zone": zone if ok_zone else ""}


def remember_mapping(db, table: Table, mapping: dict):
    try:
        saved = json.loads(db.setting(MAPPINGS_SETTING) or "{}")
        if not isinstance(saved, dict):
            saved = {}
    except ValueError:
        saved = {}
    saved.pop(table.signature, None)
    saved[table.signature] = mapping
    for old in list(saved)[:-20]:   # the 20 most recent layouts
        del saved[old]
    db.set_setting(MAPPINGS_SETTING, json.dumps(saved))


def saved_accounts(db) -> dict[str, int]:
    try:
        found = json.loads(db.setting(ACCOUNTS_SETTING) or "{}")
        return {str(k): int(v) for k, v in found.items()} if isinstance(found, dict) else {}
    except (ValueError, TypeError, OverflowError, AttributeError):
        return {}


def remember_accounts(db, chosen: dict[str, int]):
    saved = saved_accounts(db)
    saved.update({k: v for k, v in chosen.items() if k})
    db.set_setting(ACCOUNTS_SETTING, json.dumps(saved))
