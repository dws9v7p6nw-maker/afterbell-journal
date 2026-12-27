"""CSV import, reading and parsing: the file -> table (read_table), cells -> numbers and times (parse_number,
parse_clock, parse_datetime, detect_day_first), times -> Sydney wall-clock (to_local, pc_offset), which export it is
(detect_format, not_trades_reason), and every sample file in tests/samples -> the trades in make_samples.EXPECTED.

No database is opened and nothing is saved. Expected values come from the spec, from the verified facts about the
real exports and from arithmetic written out beside each test, not from what the code returns.

    .venv\\Scripts\\python.exe -I -B -X utf8 -m unittest discover -s tests -p "test_import_parsing.py" -v

Tests whose docstring starts with FIXED BUG guard real defects found while writing this file and since fixed
(each says what was wrong and where). Section 8 covers what the review round changed (re-saved Tradovate files,
the nasty Generic CSV cases, title lines, repeated headers, Parsed.rows, Problem fields, the "doesn't end flat" note).
"""
from __future__ import annotations

import atexit
import csv
import io
import itertools
import os
import re
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

CODE = Path(__file__).resolve().parents[1]
TESTS = Path(__file__).resolve().parent

# ---- never the live journal: a throw-away data folder, set before any app module is imported -----------------
TMP = Path(tempfile.mkdtemp(prefix="tj-import-parsing-")).resolve()
atexit.register(shutil.rmtree, TMP, ignore_errors=True)
_CONFIG_WAS_LOADED = "config" in sys.modules      # another test file in the same run got there first
if not _CONFIG_WAS_LOADED:
    os.environ["AFTERBELL_JOURNAL_DIR"] = str(TMP)
for _p in (str(TESTS), str(CODE)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import config  # noqa: E402
import home_zone  # noqa: E402
import trader  # noqa: E402, F401

_DATA = Path(config.DATA_DIR).resolve()
_SYSTEM_TEMP = Path(tempfile.gettempdir()).resolve()
if _CONFIG_WAS_LOADED:   # config is only imported once per run: then it must already point at a temp folder
    assert _DATA.is_relative_to(_SYSTEM_TEMP), f"config.DATA_DIR is not a temp folder: {_DATA}"
else:
    assert _DATA == TMP or _DATA.is_relative_to(TMP), f"config.DATA_DIR is not inside {TMP}: {_DATA}"
assert "TradingJournal" not in _DATA.parts, f"refusing to run against {_DATA}"

import trade_import as ti  # noqa: E402
from make_samples import A1, A2, EXPECTED, PC_OFFSET  # noqa: E402

SAMPLES = TESTS / "samples"

UTC = ti.Zone("UTC")
SYDNEY = ti.Zone("Australia/Sydney")
CHICAGO = ti.Zone("America/Chicago")
NEW_YORK = ti.Zone("America/New_York")
LONDON = ti.Zone("Europe/London")


# ---- helpers ---------------------------------------------------------------------------------------------------

def table(data) -> ti.Table:
    """Text or bytes -> Table (always handed over as bytes, the way a file's content arrives)."""
    return ti.read_table(data if isinstance(data, bytes) else data.encode("utf-8"))


def shape(t: ti.Table):
    return t.headers, [(r.line, r.cells) for r in t.rows], [(p.line, p.reason) for p in t.problems]


def stamp(text, day_first=True):
    """parse_datetime as a plain tuple: (datetime, offset minutes, has a time, has seconds) or None."""
    s = ti.parse_datetime(text, day_first)
    return None if s is None else (s.at, s.offset, s.has_time, s.has_seconds)


def D(text: str) -> datetime:
    return datetime.fromisoformat(text)


def local(text: str, zone: ti.Zone, offset: int | None = None) -> datetime:
    """A naive time as written in a file (in `zone`, or with its own UTC offset) -> Sydney wall-clock."""
    return ti.to_local(ti.Stamp(D(text), offset), zone)


def physical_lines(text: str) -> list[str]:
    return re.split(r"\r\n|\r|\n", text)


def line_of(text: str, marker: str) -> int:
    """The 1-based line of the only line in the file that contains `marker`."""
    hits = [i + 1 for i, line in enumerate(physical_lines(text)) if marker in line]
    assert len(hits) == 1, f"{marker!r} should be on exactly one line, found {hits}"
    return hits[0]


def cand_tuple(c: ti.Candidate):
    return (c.account, c.symbol, c.root, c.direction, float(c.contracts), round(c.entry_price, 4),
            round(c.exit_price, 4), round(c.pnl, 2), c.trade_date, c.trade_time, c.exit_time)


def expected_rows(accounts: bool, roots_only: bool, only: tuple = ()):
    """make_samples.EXPECTED as tuples. A file with no account column holds the first account's trades only and
    has '' for the account; DeepCharts writes the root (MNQ) instead of the contract (MNQZ6)."""
    out = []
    for key, e in EXPECTED.items():
        if (not accounts and e["account"] != A1) or (only and key not in only):
            continue
        root = e["symbol"][:-2]   # MNQZ6 -> MNQ: the month letter and the year digit come off
        out.append((e["account"] if accounts else "", root if roots_only else e["symbol"], root, e["direction"],
                    float(e["contracts"]), round(e["entry"], 4), round(e["exit"], 4), round(e["pnl"], 2),
                    e["date"], e["time"], e["exit_time"]))
    return sorted(out)


# generic_fills_semicolon.csv has German headers, so its columns are chosen by hand (the mapping step)
FILLS_MAPPING = {"kind": ti.KIND_FILLS, "day_first": None, "zone": "",
                 "cols": {"account": "Konto", "symbol": "Symbol", "side": "Seite", "qty": "Menge", "date": "Datum",
                          "time": "Uhrzeit", "price": "Kurs", "order_id": "Ordernummer"}}

# bad: (text found only on the malformed line, words one of which the reason must contain)
SPECS = {
    "tradovate_fills.csv": dict(
        fmt="tradovate_fills", delim=",", accounts=True, roots_only=False, open=1, skipped=1,
        bad=[("700000008888", ("quantity", "qty")), ("is cut short", ("column",))]),
    "tradovate_orders.csv": dict(
        fmt="tradovate_orders", delim=",", accounts=True, roots_only=False, open=1, skipped=1,
        bad=[("Hold", ("buy", "sell", "side"))]),
    "tradovate_performance.csv": dict(
        fmt="tradovate_performance", delim=",", accounts=False, roots_only=False, open=0, skipped=0,
        bad=[("not a time", ("time", "date"))]),
    "tradovate_position_history.csv": dict(
        fmt="tradovate_positions", delim=",", accounts=True, roots_only=False, open=0, skipped=0,
        bad=[("700000000999", ("quantity", "qty"))]),
    "deepcharts.csv": dict(
        fmt="deepcharts", delim=";", accounts=False, roots_only=True, open=0, skipped=0,
        bad=[("two", ("quantity", "qty"))]),
    "generic_trades.csv": dict(
        fmt="generic", delim=",", accounts=True, roots_only=False, open=0, skipped=0,
        bad=[("31/31/2026", ("date", "time"))]),
    "generic_fills_semicolon.csv": dict(
        fmt="generic", delim=";", accounts=True, roots_only=False, open=1, skipped=0,
        bad=[("Hold", ("buy", "sell", "side"))]),
}


def sample_text(name: str) -> str:
    return (SAMPLES / name).read_bytes().decode("utf-8-sig")


def mapping_for(name: str, t: ti.Table):
    if name == "generic_trades.csv":
        return ti.guess_mapping(t)
    if name == "generic_fills_semicolon.csv":
        return FILLS_MAPPING
    return None


# ================================================================================================================
# 1. read_table
# ================================================================================================================

class ReadTable(unittest.TestCase):

    PLAIN = "Symbol,Qty,Price\r\nMNQZ6,2,25600.25\r\nMGCG7,1,3650.0\r\n"
    PLAIN_SHAPE = (["Symbol", "Qty", "Price"],
                   [(2, {"symbol": "MNQZ6", "qty": "2", "price": "25600.25"}),
                    (3, {"symbol": "MGCG7", "qty": "1", "price": "3650.0"})],
                   [])

    def test_plain_comma_file(self):
        t = table(self.PLAIN)
        self.assertEqual(shape(t), self.PLAIN_SHAPE)
        self.assertEqual(t.delimiter, ",")
        self.assertFalse(t.bom)

    def test_header_is_line_1_and_rows_count_from_2(self):
        t = table("A,B\n1,2\n3,4\n5,6\n")
        self.assertEqual([r.line for r in t.rows], [2, 3, 4])

    def test_cells_are_trimmed_and_headers_are_found_whatever_their_case(self):
        t = table(" Account , B/S ,Fill Time\n DEMO ,  Buy ,\n")
        self.assertEqual(t.headers, ["Account", "B/S", "Fill Time"])
        self.assertEqual(t.keys, {"account", "b/s", "fill time"})
        row = t.rows[0]
        self.assertEqual(row.cells, {"account": "DEMO", "b/s": "Buy", "fill time": ""})
        self.assertEqual(row.get("B/S"), "Buy")
        self.assertEqual(row.get("fill time", "ACCOUNT"), "DEMO", "the first of the columns that has something in it")
        self.assertEqual(row.get("no such column"), "")

    def test_utf8_bom_is_not_part_of_the_first_header(self):
        for data in (b"\xef\xbb\xbf" + self.PLAIN.encode(), b"\xef\xbb\xbf" + self.PLAIN.replace("Symbol", '"Symbol"').encode()):
            with self.subTest(data=data[:14]):
                t = table(data)
                self.assertEqual(shape(t), self.PLAIN_SHAPE)
                self.assertTrue(t.bom)

    def test_utf16_with_a_bom_either_byte_order(self):
        le = self.PLAIN.encode("utf-16-le")
        be = self.PLAIN.encode("utf-16-be")
        for label, data in (("little endian", b"\xff\xfe" + le), ("big endian", b"\xfe\xff" + be)):
            with self.subTest(label):
                t = table(data)
                self.assertEqual(shape(t), self.PLAIN_SHAPE)
                self.assertEqual(t.delimiter, ",")
                self.assertTrue(t.bom)

    def test_utf16_without_a_bom(self):
        self.assertEqual(shape(table(self.PLAIN.encode("utf-16-le"))), self.PLAIN_SHAPE)

    def test_excel_unicode_text_is_utf16_with_tabs(self):
        t = table(self.PLAIN.replace(",", "\t").encode("utf-16"))
        self.assertEqual(shape(t), self.PLAIN_SHAPE)
        self.assertEqual(t.delimiter, "\t")

    def test_letters_outside_ascii_survive_in_utf8_utf16_and_windows_1252(self):
        text = "Name,Qty\nCafé Zürich,2\n"
        for enc in ("utf-8", "utf-8-sig", "utf-16", "cp1252"):
            with self.subTest(enc):
                self.assertEqual(table(text.encode(enc)).rows[0].cells["name"], "Café Zürich")

    def test_semicolon_and_tab_delimiters(self):
        for d in (",", ";", "\t"):
            with self.subTest(delimiter=d):
                t = table(self.PLAIN.replace(",", d))
                self.assertEqual(t.delimiter, d)
                self.assertEqual(shape(t), self.PLAIN_SHAPE)

    def test_decimal_commas_in_a_semicolon_file_stay_inside_their_cell(self):
        t = table("Symbol;Menge;Kurs\nMNQZ6;2;25600,25\nMGCG7;1;3650,00\n")
        self.assertEqual(t.delimiter, ";")
        self.assertEqual([r.cells["kurs"] for r in t.rows], ["25600,25", "3650,00"])

    def test_the_other_separator_inside_a_cell_is_just_text(self):
        self.assertEqual(table("A,B\nx;y,2\n").rows[0].cells, {"a": "x;y", "b": "2"})
        self.assertEqual(table("A;B\nx,y;2\n").rows[0].cells, {"a": "x,y", "b": "2"})

    def test_excel_sep_line(self):
        for label, data, delim in (
                ("semicolon", b"sep=;\r\nA;B\r\n1;2\r\n", ";"),
                ("comma", b"sep=,\nA,B\n1,2\n", ","),
                ("upper case", b"SEP=;\nA;B\n1;2\n", ";"),
                ("with a BOM", b"\xef\xbb\xbfsep=;\r\nA;B\r\n1;2\r\n", ";")):
            with self.subTest(label):
                t = table(data)
                self.assertEqual(t.headers, ["A", "B"])
                self.assertEqual(t.delimiter, delim)
                # sep= is line 1, the header line 2, so the row is on line 3 of the file
                self.assertEqual([(r.line, r.cells) for r in t.rows], [(3, {"a": "1", "b": "2"})])

    def test_sep_line_decides_even_when_the_header_has_more_commas(self):
        t = table("sep=;\nPrice, USD, net;Qty\n1;2\n")
        self.assertEqual(t.headers, ["Price, USD, net", "Qty"])
        self.assertEqual(t.rows[0].cells, {"price, usd, net": "1", "qty": "2"})

    def test_excel_sep_line_with_a_tab(self):
        """FIXED BUG (was trade_import.py:141): the sep= line is strip()ped before it is matched, which removes the tab, so
        "sep=<TAB>" is taken for the header row and the file is refused ("its first line has no columns")."""
        t = table("sep=\t\nA\tB\n1\t2\n")
        self.assertEqual(t.headers, ["A", "B"])
        self.assertEqual([(r.line, r.cells) for r in t.rows], [(3, {"a": "1", "b": "2"})])

    def test_quoted_cells_keep_their_commas_and_quotes(self):
        t = table('Account,Notional,Text\r\nA1,"51,800.00","say ""hi"", ok"\r\nA2,"1,200.00",plain\r\n')
        self.assertEqual(t.problems, [])
        self.assertEqual([r.cells for r in t.rows],
                         [{"account": "A1", "notional": "51,800.00", "text": 'say "hi", ok'},
                          {"account": "A2", "notional": "1,200.00", "text": "plain"}])

    def test_quoted_header_with_the_separator_in_it(self):
        t = table('"Price, USD",Qty\n"1,200.50",3\n')
        self.assertEqual(t.headers, ["Price, USD", "Qty"])
        self.assertEqual(t.rows[0].cells, {"price, usd": "1,200.50", "qty": "3"})

    def test_quoted_commas_in_the_header_do_not_make_a_semicolon_file_a_comma_file(self):
        t = table('"P/L, net, USD";Qty\n"1,5";2\n')    # two commas inside quotes, one real semicolon
        self.assertEqual(t.delimiter, ";")
        self.assertEqual(t.headers, ["P/L, net, USD", "Qty"])
        self.assertEqual(t.rows[0].cells, {"p/l, net, usd": "1,5", "qty": "2"})

    def test_crlf_lf_and_cr_line_endings_give_the_same_table(self):
        body = "A,B,C\n1,2,3\n\n4\n6,7,8\n"   # (a row of one cell under three columns is a problem row)
        want = shape(table(body))
        self.assertEqual([line for line, _c in want[1]], [2, 5])
        self.assertEqual([line for line, _r in want[2]], [4])
        for label, nl in (("CRLF", "\r\n"), ("CR", "\r")):
            with self.subTest(label):
                self.assertEqual(shape(table(body.replace("\n", nl))), want)
        with self.subTest("no line ending after the last row"):
            self.assertEqual(shape(table(body.rstrip("\n"))), want)

    def test_empty_rows_and_rows_of_only_separators_are_skipped(self):
        lines = ["A,B",        # 1
                 "1,2",        # 2
                 "",           # 3  empty
                 "3,4",        # 4
                 ",",          # 5  only a separator
                 "   ",        # 6  only spaces
                 "5,6",        # 7
                 '"",""',      # 8  only empty quoted cells
                 " , ",        # 9  separators and spaces
                 "7,8",        # 10
                 "", ""]
        t = table("\r\n".join(lines))
        self.assertEqual(t.problems, [], "an empty row is not a problem row")
        self.assertEqual([(r.line, r.cells["a"]) for r in t.rows], [(2, "1"), (4, "3"), (7, "5"), (10, "7")])

    def test_separator_only_rows_in_semicolon_and_tab_files(self):
        for d in (";", "\t"):
            with self.subTest(delimiter=d):
                t = table(f"A{d}B{d}C\n1{d}2{d}3\n{d}{d}\n4{d}5{d}6\n")
                self.assertEqual(t.problems, [])
                self.assertEqual([r.line for r in t.rows], [2, 4])

    def test_blank_lines_before_the_header_still_count_as_lines(self):
        t = table("\r\n\r\n,,\r\nA,B\r\n\r\n1,2\r\n")     # header on line 4, the row on line 6
        self.assertEqual(t.headers, ["A", "B"])
        self.assertEqual([(r.line, r.cells) for r in t.rows], [(6, {"a": "1", "b": "2"})])
        t = table("\nsep=;\n\nA;B\n1;2\nx\n")             # header on line 4, row on 5, a bad row on 6
        self.assertEqual([r.line for r in t.rows], [5])
        self.assertEqual([p.line for p in t.problems], [6])

    def test_a_line_break_inside_a_quoted_cell_does_not_shift_the_rows_after_it(self):
        t = table('A,B\n"x\ny",2\n3,4\n5\n')
        self.assertEqual(t.rows[0].cells, {"a": "x\ny", "b": "2"})
        self.assertIn(t.rows[0].line, (2, 3))             # it starts on line 2 and ends on line 3
        self.assertEqual((t.rows[1].line, t.rows[1].cells), (4, {"a": "3", "b": "4"}))
        self.assertEqual([p.line for p in t.problems], [5])

    def test_wrong_number_of_columns_is_a_problem_with_the_line_and_a_reason(self):
        lines = ["A,B,C",      # 1
                 "1,2",        # 2  fine: its empty last cell left out (padded, see test_audit_bugs_b)
                 "1,2,3,4",    # 3  too many
                 "1,2,3,",     # 4  fine: a trailing separator
                 "1,2,3,,,",   # 5  fine: trailing separators
                 "5",          # 6  too few: one cell under three columns is no row of the table
                 "6,7,8"]      # 7
        t = table("\n".join(lines) + "\n")
        self.assertEqual([r.line for r in t.rows], [2, 4, 5, 7])
        self.assertEqual([r.cells for r in t.rows], [{"a": "1", "b": "2", "c": ""}] + [{"a": "1", "b": "2", "c": "3"}] * 2
                         + [{"a": "6", "b": "7", "c": "8"}])
        self.assertEqual([(p.line, p.text) for p in t.problems], [(3, "1,2,3,4"), (6, "5")])
        for p, found in zip(t.problems, ("4", "1")):
            with self.subTest(line=p.line):
                self.assertIn("column", p.reason.lower())
                self.assertIn(found, p.reason, "the reason says how many columns the row has")
                self.assertIn("3", p.reason, "...and how many the header has")

    def test_an_unquoted_thousands_comma_is_flagged_not_read_as_a_smaller_number(self):
        t = table("Symbol,Qty,Price\nMNQZ6,1,25,900.00\nMNQZ6,1,25900.00\n")
        self.assertEqual([p.line for p in t.problems], [2])
        self.assertEqual([(r.line, r.cells["price"]) for r in t.rows], [(3, "25900.00")])

    def test_a_trailing_separator_on_the_header_is_not_a_column(self):
        t = table("A,B,\n1,2,\n3,4\n")
        self.assertEqual(shape(t), (["A", "B"], [(2, {"a": "1", "b": "2"}), (3, {"a": "3", "b": "4"})], []))

    def test_a_file_with_only_malformed_rows_is_still_shown(self):
        t = table("A,B\n1,2,3\n")
        self.assertEqual(t.rows, [])
        self.assertEqual([p.line for p in t.problems], [2])

    def test_reading_from_a_path_keeps_the_name_and_the_download_time(self):
        path = TMP / "my export.csv"
        path.write_bytes(self.PLAIN.encode())
        for source in (path, str(path)):
            with self.subTest(type=type(source).__name__):
                t = ti.read_table(source)
                self.assertEqual(shape(t), self.PLAIN_SHAPE)
                self.assertEqual(t.name, "my export.csv")
                self.assertAlmostEqual(t.modified, path.stat().st_mtime, places=3)
        t = table(self.PLAIN)
        self.assertEqual((t.name, t.modified), ("", None))
        self.assertEqual(ti.read_table(self.PLAIN.encode(), name="given.csv").name, "given.csv")

    # ---- files that can't be imported at all -------------------------------------------------------------------

    def assertRefused(self, source, *words):
        """read_table raises CsvError with a message in plain words that contains one of `words`."""
        with self.assertRaises(ti.CsvError) as ctx:
            ti.read_table(source)
        message = str(ctx.exception)
        self.assertGreater(len(message), 15, "a sentence the user can read")
        self.assertNotIn("Traceback", message)
        self.assertNotIn("Errno", message)
        if words:
            self.assertTrue(any(w in message.lower() for w in words), f"{message!r} should mention one of {words}")
        return message

    def test_empty_file(self):
        for label, data in (("no bytes", b""), ("only a BOM", b"\xef\xbb\xbf"), ("utf-16 BOM only", b"\xff\xfe")):
            with self.subTest(label):
                self.assertRefused(data, "empty", "nothing")
        self.assertRefused(SAMPLES / "empty.csv", "empty", "nothing")

    def test_only_blank_lines(self):
        for label, data in (("line ends", b"\r\n\r\n\n"), ("spaces and tabs", b"   \n\t\n  "),
                            ("separators", b",,,\n;;\n\t\t\n")):
            with self.subTest(label):
                self.assertRefused(data, "empty", "nothing")
        self.assertRefused(SAMPLES / "only_blank_lines.csv", "empty", "nothing")

    def test_header_only(self):
        for label, data in (("with a line end", b"A,B,C\r\n"), ("without", b"A,B,C"),
                            ("then blank rows", b"A,B,C\r\n\r\n,,\r\n"), ("after sep=", b"sep=;\nA;B\n")):
            with self.subTest(label):
                self.assertRefused(data, "header", "no rows", "no trades")
        self.assertRefused(SAMPLES / "header_only.csv", "header", "no rows", "no trades")

    def test_one_column(self):
        self.assertRefused(b"just some text\r\nwith no separators at all\r\n", "column", "csv")
        self.assertRefused(b"Symbol\nMNQZ6\nMGCG7\n", "column", "csv")
        self.assertRefused(b"Symbol,\nMNQZ6,\n", "column", "csv")     # a trailing separator is not a second column
        self.assertRefused(SAMPLES / "one_column.csv", "column", "csv")

    def test_spreadsheets_and_pdfs_are_refused_by_name(self):
        for label, data in (("xlsx / zip", b"PK\x03\x04\x14\x00\x06\x00\x08\x00\x00\x00!\x00, sheet1.xml, more\n1,2\n"),
                            ("pdf", b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n1 0 obj, 2 0 obj\n"),
                            ("old xls", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1\x00\x00,\x00,\n1,2\n")):
            with self.subTest(label):
                self.assertRefused(data, "csv")
        self.assertRefused(SAMPLES / "not_a_csv.csv", "csv")

    def test_other_binary_files_are_refused(self):
        for label, data in (("png", b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x02\x00\x00\x00\x02\x00\x08\x06"),
                            ("jpeg", b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"),
                            ("gzip", b"\x1f\x8b\x08\x00\x00\x00\x00\x00\x00\x03\xcbH\xcd\xc9\xc9\x07\x00")):
            with self.subTest(label):
                self.assertRefused(data)

    def test_a_file_that_is_not_there(self):
        self.assertRefused(TMP / "no such file.csv", "open")
        self.assertRefused(str(TMP / "no such file.csv"), "open")

    def test_a_cell_longer_than_the_csv_modules_limit_is_refused_politely(self):
        """FIXED BUG (was trade_import.py:154): csv.reader raises _csv.Error ("field larger than field limit (131072)") and
        read_table lets it through. import_view only catches CsvError, so the user gets a traceback instead of a
        message. The same happens when a stray opening quote swallows more than 131,072 characters of the file."""
        for label, data in (("one huge cell", b"A,B\n" + b"x" * 200_000 + b",2\n"),
                            ("a stray opening quote", b'A,B\n"oops,2\n' + b"3,4\n" * 60_000)):
            with self.subTest(label):
                try:
                    ti.read_table(data)
                except ti.CsvError:
                    pass   # fine: refused in words

    def test_unicode_line_separator_inside_a_cell_does_not_split_the_row(self):
        """FIXED BUG (was trade_import.py:135): str.splitlines() also splits on U+2028, U+2029, U+0085, form feed and
        vertical tab, which are not line ends in a CSV file. A comment cell that holds one breaks its row in two."""
        t = table("Comment,Qty\nfirst part\u2028second part,2\n3,4\n")
        self.assertEqual(t.problems, [])
        self.assertEqual([(r.line, r.cells["qty"]) for r in t.rows], [(2, "2"), (3, "4")])


# ================================================================================================================
# 2. numbers
# ================================================================================================================

class ParseNumber(unittest.TestCase):

    def check(self, cases, **kw):
        for text, want in cases:
            with self.subTest(text=text, **kw):
                got = ti.parse_number(text, **kw)
                if want is None:
                    self.assertIsNone(got)
                else:
                    self.assertIsNotNone(got, f"{text!r} is a number")
                    self.assertAlmostEqual(got, want, places=9)

    def test_plain_numbers(self):
        self.check([("25600", 25600.0), ("25600.25", 25600.25), ("3650.0", 3650.0), ("0", 0.0), ("0.00", 0.0),
                    (".5", 0.5), ("5.", 5.0), ("+5", 5.0), ("-12.5", -12.5), (" 5 ", 5.0), ("\t7.25\t", 7.25),
                    ("25700.4167", 25700.4167), ("0.25", 0.25)])

    def test_thousands_commas(self):
        self.check([("29,875.25", 29875.25), ("1,234", 1234.0), ("1,234,567", 1234567.0),
                    ("1,234,567.89", 1234567.89), ("51,800.00", 51800.0), ("25,600.0000", 25600.0),
                    ("-1,200.50", -1200.5)])

    def test_money(self):
        self.check([("$22.50", 22.5), ("$1,200.00", 1200.0), ("$(400.00)", -400.0), ("($126.00)", -126.0),
                    ("$(1,200.00)", -1200.0), ("(1,234.50)", -1234.5), ("-$1,200.00", -1200.0), ("$-400", -400.0),
                    ("$0.00", 0.0), ("€12.50", 12.5), ("£3", 3.0), ("USD 12.50", 12.5), ("12.50 USD", 12.5),
                    ("12.50 aud", 12.5)])

    def test_minus_signs(self):
        self.check([("\u221212.5", -12.5),          # the unicode minus sign
                    ("12.5-", -12.5), ("400.00-", -400.0), ("1,200.00-", -1200.0),   # trailing minus
                    ("(5)", -5.0), ("(0.00)", 0.0), ("-0", 0.0)])

    def test_decimal_comma_without_being_told(self):
        """One comma that can't be a thousands separator is a decimal comma."""
        self.check([("25746,5", 25746.5), ("12,5", 12.5), ("0,5", 0.5), ("-0,5", -0.5), ("3650,00", 3650.0),
                    ("25746,125", 25746.125), ("1,2345", 1.2345),
                    ("1.234,50", 1234.5), ("1.234.567,89", 1234567.89), ("-1.234,50", -1234.5),
                    ("1 234,5", 1234.5), ("1\u00a0234,5", 1234.5), ("1'234.50", 1234.5), ("1 000 000", 1000000.0)])

    def test_decimal_comma_when_the_file_uses_them(self):
        self.check([("1,234", 1.234), ("25600,00", 25600.0), ("3654,20", 3654.2), ("12,5", 12.5), ("-126,00", -126.0),
                    ("1.234", 1234.0),                  # a dot is then the thousands separator
                    ("1.234,50", 1234.5), ("25.600,25", 25600.25), ("5", 5.0), ("(126,00)", -126.0),
                    ("23,5", 23.5), ("3650", 3650.0)], decimal_comma=True)

    def test_a_dot_is_a_decimal_point_unless_the_file_uses_decimal_commas(self):
        self.check([("1.234", 1.234), ("3.650", 3.65)])

    def test_junk_is_not_a_number(self):
        junk = ["", " ", "\t", None, "abc", "two", "N/A", "n/a", "-", "+", "$", "()", "(", "1.2.3", "12abc", "abc12",
                "5%", "--5", "+-5", "(5", "nan", "NaN", "inf", "-inf", "infinity", "12:30", "12/5", "1_000", "0x10",
                "1,23,4", "12,345,67", "Buy", "true", "MNQZ6", "2026-12-01", "1 2 x"]
        self.check([(j, None) for j in junk])
        self.check([(j, None) for j in junk], decimal_comma=True)

    def test_scientific_notation_ids_are_not_numbers(self):
        """6.00000E+11 is what a spreadsheet leaves of a fill id: it must never be taken for a price or a size."""
        sci = ["6.00000E+11", "6E+11", "7.00000000101E+11", "1e5", "1.5e3", "1E-5", "6.00000e+11"]
        self.check([(s, None) for s in sci])
        self.check([(s, None) for s in sci], decimal_comma=True)

    def test_numbers_pass_straight_through(self):
        self.assertEqual(ti.parse_number(5), 5.0)
        self.assertEqual(ti.parse_number(2.5), 2.5)
        self.assertEqual(ti.parse_number(-3), -3.0)
        self.assertIsInstance(ti.parse_number(5), float)

    def test_which_files_use_decimal_commas(self):
        self.assertTrue(ti.uses_decimal_comma(ti.read_table(SAMPLES / "generic_fills_semicolon.csv")))
        for name in ("generic_trades.csv", "deepcharts.csv", "tradovate_orders.csv", "tradovate_performance.csv"):
            with self.subTest(name):
                self.assertFalse(ti.uses_decimal_comma(ti.read_table(SAMPLES / name)))


# ================================================================================================================
# 3. times
# ================================================================================================================

class ParseClock(unittest.TestCase):
    """parse_clock -> (hour, minute, second, UTC offset in minutes or None, the text had seconds)."""

    def test_24_hour(self):
        for text, want in (("17:35:22", (17, 35, 22, None, True)), ("00:00:00", (0, 0, 0, None, True)),
                           ("23:59:59", (23, 59, 59, None, True)), ("9:05", (9, 5, 0, None, False)),
                           ("09:05", (9, 5, 0, None, False)), ("0:30", (0, 30, 0, None, False)),
                           ("  14:03:49  ", (14, 3, 49, None, True))):
            with self.subTest(text):
                self.assertEqual(ti.parse_clock(text), want)

    def test_fraction_of_a_second_is_dropped(self):
        for text in ("17:35:22.186", "17:35:22.1", "17:35:22.186999", "17:35:22,186"):
            with self.subTest(text):
                self.assertEqual(ti.parse_clock(text), (17, 35, 22, None, True))

    def test_am_pm(self):
        for text, want in (("9:31:05 PM", (21, 31, 5, None, True)), ("9:31:05 AM", (9, 31, 5, None, True)),
                           ("9:31:05PM", (21, 31, 5, None, True)), ("1:05 pm", (13, 5, 0, None, False)),
                           ("11:59:59 PM", (23, 59, 59, None, True)), ("11:59 am", (11, 59, 0, None, False)),
                           ("9:31 p.m.", (21, 31, 0, None, False)), ("9:31 A.M.", (9, 31, 0, None, False)),
                           ("2:35:10\u202fPM", (14, 35, 10, None, True))):      # the narrow space newer browsers write
            with self.subTest(text):
                self.assertEqual(ti.parse_clock(text), want)

    def test_12_am_is_midnight_and_12_pm_is_noon(self):
        for text, want in (("12:00 AM", (0, 0, 0, None, False)), ("12:00 PM", (12, 0, 0, None, False)),
                           ("12:00:00 AM", (0, 0, 0, None, True)), ("12:00:00 PM", (12, 0, 0, None, True)),
                           ("12:30:15 am", (0, 30, 15, None, True)), ("12:30:15 pm", (12, 30, 15, None, True)),
                           ("12:59:59 AM", (0, 59, 59, None, True)), ("12:59:59 PM", (12, 59, 59, None, True))):
            with self.subTest(text):
                self.assertEqual(ti.parse_clock(text), want)

    def test_utc_offsets(self):
        for text, offset in (("14:03:49Z", 0), ("14:03:49.642Z", 0), ("14:03:49 UTC", 0), ("14:03:49 GMT", 0),
                             ("14:03:49+11:00", 660), ("14:03:49+10:00", 600), ("14:03:49-05:00", -300),
                             ("14:03:49-06:00", -360), ("14:03:49+0530", 330), ("14:03:49+09:30", 570),
                             ("14:03:49 +11:00", 660), ("14:03:49+11", 660), ("14:03:49.642+11:00", 660),
                             ("14:03:49+00:00", 0), ("14:03:49-00:30", -30)):
            with self.subTest(text):
                self.assertEqual(ti.parse_clock(text), (14, 3, 49, offset, True))

    def test_not_a_time(self):
        for text in ("", None, "abc", "24:00", "25:00", "12:60", "12:00:60", "9.31", "9:5", "13:00 PM", "0:30 AM",
                     "14:35 PM", "-1:00", "9:31:05 XM", "12", "noon", "2026-12-01", "1:2:3:4"):
            with self.subTest(text=text):
                self.assertIsNone(ti.parse_clock(text))


class ParseDatetime(unittest.TestCase):
    """parse_datetime -> Stamp(at, offset, has_time, has_seconds); shown here as that tuple, or None."""

    AT = datetime(2026, 12, 1, 14, 35, 10)

    def test_iso(self):
        for text in ("2026-12-01 14:35:10", "2026-12-01T14:35:10", "2026-12-01T14:35:10.123", "2026-12-01 14:35:10.642",
                     "2026-12-01T14:35:10.123456", "2026-12-01T14:35:10,123", "  2026-12-01   14:35:10  ",
                     "2026/12/01 14:35:10", "2026.12.01 14:35:10", "2026-12-1 14:35:10"):
            with self.subTest(text):
                self.assertEqual(stamp(text), (self.AT, None, True, True))
                self.assertEqual(stamp(text, day_first=False), (self.AT, None, True, True),
                                 "year first: day_first can't matter")

    def test_iso_with_a_utc_offset(self):
        for text, offset in (("2026-12-01T14:35:10Z", 0), ("2026-12-01T14:35:10.123Z", 0),
                             ("2026-12-01 14:35:10.642Z", 0),                       # Tradovate's _timestamp
                             ("2026-12-01T14:35:10+11:00", 660), ("2026-12-01T14:35:10.123456+11:00", 660),
                             ("2026-12-01T14:35:10-05:00", -300), ("2026-12-01 14:35:10 +1100", 660),
                             ("2026-12-01T14:35:10+10:00", 600), ("2026-12-01T14:35:10 UTC", 0)):
            with self.subTest(text):
                self.assertEqual(stamp(text), (self.AT, offset, True, True), "the time stays as written")

    def test_without_seconds(self):
        self.assertEqual(stamp("2026-12-01 14:35"), (datetime(2026, 12, 1, 14, 35), None, True, False))
        self.assertEqual(stamp("8/13/26 9:54", day_first=False), (datetime(2026, 8, 13, 9, 54), None, True, False))

    def test_date_only_has_no_time(self):
        for text, df in (("2026-12-01", True), ("2026/12/01", True), ("2026.12.01", True), ("20261201", True),
                         ("01/12/2026", True), ("12/01/2026", False), ("01.12.2026", True), ("01-12-2026", True),
                         ("1/12/26", True), ("12/1/26", False), ("1 Dec 2026", True), ("Dec 1, 2026", True)):
            with self.subTest(text):
                self.assertEqual(stamp(text, df), (datetime(2026, 12, 1), None, False, False))

    def test_midnight_is_a_time_not_a_missing_one(self):
        self.assertEqual(stamp("2026-12-01 00:00:00"), (datetime(2026, 12, 1), None, True, True))
        self.assertEqual(stamp("12/01/2026 12:00:00 AM", day_first=False), (datetime(2026, 12, 1), None, True, True))

    def test_month_first_or_day_first(self):
        # 12/01/2026 is 12 January (day first) or 1 December (month first)
        self.assertEqual(stamp("12/01/2026 14:35:10", day_first=True), (datetime(2026, 1, 12, 14, 35, 10), None, True, True))
        self.assertEqual(stamp("12/01/2026 14:35:10", day_first=False), (self.AT, None, True, True))
        self.assertEqual(stamp("01/12/2026 14:35:10", day_first=True), (self.AT, None, True, True))
        self.assertEqual(stamp("01/12/2026 14:35:10", day_first=False), (datetime(2026, 1, 12, 14, 35, 10), None, True, True))
        for sep in ".-":
            text = f"01{sep}12{sep}2026 14:35:10"
            with self.subTest(text):
                self.assertEqual(stamp(text, True), (self.AT, None, True, True))
                self.assertEqual(stamp(text, False), (datetime(2026, 1, 12, 14, 35, 10), None, True, True))

    def test_a_number_over_12_settles_it_whatever_day_first_says(self):
        for df in (True, False):
            with self.subTest(day_first=df):
                self.assertEqual(stamp("13/01/2026", df), (datetime(2026, 1, 13), None, False, False))
                self.assertEqual(stamp("01/13/2026", df), (datetime(2026, 1, 13), None, False, False))
                self.assertEqual(stamp("30/11/2026 14:35:10", df), (datetime(2026, 11, 30, 14, 35, 10), None, True, True))
                self.assertEqual(stamp("11/30/2026 14:35:10", df), (datetime(2026, 11, 30, 14, 35, 10), None, True, True))

    def test_two_digit_years(self):
        self.assertEqual(stamp("12/4/26", day_first=False), (datetime(2026, 12, 4), None, False, False))   # Tradovate's Date
        self.assertEqual(stamp("4/12/26", day_first=True), (datetime(2026, 12, 4), None, False, False))
        self.assertEqual(stamp("31/12/26 14:00"), (datetime(2026, 12, 31, 14, 0), None, True, False))
        self.assertEqual(stamp("1.12.26"), (datetime(2026, 12, 1), None, False, False))
        self.assertEqual(stamp("1-Dec-26"), (datetime(2026, 12, 1), None, False, False))
        self.assertEqual(stamp("11/17/23 6:02", day_first=False), (datetime(2023, 11, 17, 6, 2), None, True, False))

    def test_a_two_digit_year_more_than_a_year_ahead_is_not_a_date(self):
        """FIXED BUG (trade_import.py parse_datetime, the _DMY branch): 26/12/31 is how some programs write
        31 December 2026 (year/month/day). It was read as 26 December 2031 and the row imported with that date.
        No trade is dated more than a year ahead, so such a cell is not a date and the row is flagged."""
        this = datetime.now().year
        ahead, soon = (this + 2) % 100, (this + 1) % 100
        for text in (f"26/12/{ahead:02d}", f"26.12.{ahead:02d} 10:00:00", f"12-26-{ahead:02d}", f"1/2/{ahead:02d}",
                     "1/2/99", "31/12/99 14:00"):
            for df in (True, False):
                with self.subTest(text, day_first=df):
                    self.assertIsNone(ti.parse_datetime(text, df))
        # next year is still a date (a file written around New Year), and so is any year written in full
        self.assertEqual(stamp(f"31/12/{soon:02d}"), (datetime(this + 1, 12, 31), None, False, False))
        self.assertEqual(stamp(f"31/12/{this + 2}"), (datetime(this + 2, 12, 31), None, False, False))
        pv = generic([f"MNQZ6,Long,1,25600,25610,26/12/{ahead:02d} 10:00:00,26/12/{ahead:02d} 10:05:00",
                      "MNQZ6,Long,1,25600,25610,02/12/26 11:00:00,02/12/26 11:05:00"])
        self.assertEqual([(p.line, p.reason) for p in pv.parsed.problems],
                         [(2, f"can’t read the entry date / time “26/12/{ahead:02d} 10:00:00”")])
        self.assertEqual(times(pv), [("2026-12-02", "11:00", "11:05")])

    def test_am_pm(self):
        f = False
        self.assertEqual(stamp("12/01/2026 2:35:10 PM", f), (self.AT, None, True, True))
        self.assertEqual(stamp("12/01/2026 02:35:10 pm", f), (self.AT, None, True, True))
        self.assertEqual(stamp("12/1/2026, 2:35:10 PM", f), (self.AT, None, True, True))          # en-US toLocaleString
        self.assertEqual(stamp("12/1/2026, 2:35:10\u202fPM", f), (self.AT, None, True, True))
        self.assertEqual(stamp("01/12/2026, 2:35:10 pm", True), (self.AT, None, True, True))      # en-AU
        self.assertEqual(stamp("12/01/2026 2:35:10 AM", f), (datetime(2026, 12, 1, 2, 35, 10), None, True, True))
        self.assertEqual(stamp("12/01/2026 12:00:00 PM", f), (datetime(2026, 12, 1, 12), None, True, True))
        self.assertEqual(stamp("12/01/2026 12:30 am", f), (datetime(2026, 12, 1, 0, 30), None, True, False))
        self.assertEqual(stamp("12/01/2026 12:30 pm", f), (datetime(2026, 12, 1, 12, 30), None, True, False))
        self.assertEqual(stamp("2026-12-01 11:59:59 PM"), (datetime(2026, 12, 1, 23, 59, 59), None, True, True))

    def test_month_names(self):
        for text in ("Dec 1, 2026 2:35:10 PM", "Dec 1 2026 14:35:10", "December 1, 2026 14:35:10", "DEC 1, 2026 14:35:10",
                     "Dec. 1, 2026 14:35:10", "1 Dec 2026 14:35:10", "1 December 2026 14:35:10", "01-Dec-2026 14:35:10",
                     "1-Dec-26 2:35:10 PM", "1st December 2026 14:35:10", "December 1st, 2026, 14:35:10"):
            with self.subTest(text):
                self.assertEqual(stamp(text), (self.AT, None, True, True))
                self.assertEqual(stamp(text, day_first=False), (self.AT, None, True, True))
        months = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
        for number, name in enumerate(months, start=1):
            with self.subTest(name):
                self.assertEqual(stamp(f"5 {name} 2026"), (datetime(2026, number, 5), None, False, False))
                self.assertEqual(stamp(f"{name} 5, 2026"), (datetime(2026, number, 5), None, False, False))

    def test_non_breaking_space_between_date_and_time(self):
        self.assertEqual(stamp("12/01/2026\u00a014:35:10", day_first=False), (self.AT, None, True, True))

    def test_time_before_the_date(self):
        self.assertEqual(stamp("14:35:10 01/12/2026", True), (self.AT, None, True, True))
        self.assertEqual(stamp("14:35:10 2026-12-01"), (self.AT, None, True, True))

    def test_epoch_seconds_and_milliseconds_are_utc(self):
        # 1 Dec 2026 is day 20,788 after 1 Jan 1970 (56 years x 365 + 14 leap days + 334 days into 2026):
        # 20,788 x 86,400 = 1,796,083,200, plus 14:35:10 = 52,510 seconds -> 1,796,135,710
        self.assertEqual(stamp("1796135710"), (self.AT, 0, True, True))
        self.assertEqual(stamp("1796135710123"), (self.AT, 0, True, True))
        self.assertEqual(stamp("1796135710999"), (self.AT, 0, True, True))
        self.assertEqual(stamp(" 1796135710 "), (self.AT, 0, True, True))
        self.assertEqual(local("2026-12-01 14:35:10", CHICAGO, offset=0), datetime(2026, 12, 2, 1, 35, 10))

    def test_garbage_is_not_a_date(self):
        for text in ("", " ", None, "not a time", "hello world", "N/A", "-", "0", "12", "2026", "2026-12", "12/2026",
                     "//", "1/2/3", "12:30", "14:35:10", "Buy", "MNQZ6", "25600.25", "2026-12-01T", "2026-12-01 junk",
                     "2026-12-01 14:35:10 junk", "yesterday", "1796135710.5", "Foo 1, 2026", "1 Foo 2026"):
            with self.subTest(text=text):
                self.assertIsNone(stamp(text))
                self.assertIsNone(stamp(text, day_first=False))

    def test_impossible_dates_and_times(self):
        for text in ("31/31/2026", "31/31/2026 10:00:00", "2026-02-30", "2026-13-01", "2026-00-10", "2026-12-00",
                     "2026-12-32", "29/02/2026", "2/29/2027", "30/02/2026 10:00", "31/04/2026", "32/01/2026",
                     "13/13/2026", "00/01/2026", "0/0/2026", "31 Jun 2026", "Jun 31, 2026", "29 Feb 2026",
                     "2026-12-01 25:00:00", "2026-12-01 24:00:00", "2026-12-01 14:60:00", "2026-12-01 14:35:60",
                     "2026-12-01 13:00 PM", "20261301"):
            with self.subTest(text=text):
                self.assertIsNone(stamp(text))
                self.assertIsNone(stamp(text, day_first=False))

    def test_29_february_in_a_leap_year(self):
        self.assertEqual(stamp("29/02/2028"), (datetime(2028, 2, 29), None, False, False))
        self.assertEqual(stamp("02/29/2028 10:00:00", False), (datetime(2028, 2, 29, 10), None, True, True))
        self.assertEqual(stamp("2028-02-29"), (datetime(2028, 2, 29), None, False, False))


class DetectDayFirst(unittest.TestCase):

    def test_day_first(self):
        self.assertIs(ti.detect_day_first(["01/02/2026", "13/01/2026"]), True)
        self.assertIs(ti.detect_day_first(["30/11/2026 14:00:00"]), True)
        self.assertIs(ti.detect_day_first(["30.11.2026"]), True)
        self.assertIs(ti.detect_day_first(["  25/12/2026  10:00"]), True)

    def test_month_first(self):
        self.assertIs(ti.detect_day_first(["01/02/2026", "01/13/2026"]), False)
        self.assertIs(ti.detect_day_first(["11-30-2026 9:00 AM"]), False)
        self.assertIs(ti.detect_day_first([None, "", "12/13/26"]), False)

    def test_nothing_settles_it(self):
        for values in ([], ["01/02/2026", "03/04/2026"], ["12/12/2026"], ["2026-12-01", "2026-12-25 10:00:00"],
                       ["Dec 25, 2026"], [None, "", "garbage"], ["13/13/2026"]):
            with self.subTest(values=values):
                self.assertIsNone(ti.detect_day_first(values))

    def test_a_file_that_says_both_is_not_settled(self):
        self.assertIsNone(ti.detect_day_first(["13/01/2026", "01/13/2026"]))

    def test_the_samples(self):
        # every date in generic_trades.csv is 1 to 4 December: 01/12/2026 could be either, so nothing settles it
        t = ti.read_table(SAMPLES / "generic_trades.csv")
        self.assertIsNone(ti.detect_day_first([r.cells["opened"] for r in t.rows]))
        # the real Tradovate Performance export has 06/10/2026 and 06/12/2026 only: also unsettled, which is why
        # the Tradovate parsers must be told month-first rather than guess


# ================================================================================================================
# 4. time zones
# ================================================================================================================

class ToLocal(unittest.TestCase):
    """Sydney is UTC+11 from the first Sunday of October to the first Sunday of April, UTC+10 otherwise."""

    def test_utc(self):
        self.assertEqual(local("2026-11-30 14:35:10", UTC), D("2026-12-01 01:35:10"))       # +11 h (summer)
        self.assertEqual(local("2026-06-15 14:35:10", UTC), D("2026-06-16 00:35:10"))       # +10 h (winter)
        self.assertEqual(local("2026-12-02 13:20:00", UTC), D("2026-12-03 00:20:00"))

    def test_fixed_offsets(self):
        self.assertEqual(local("2026-12-01 01:35:10", ti.Zone("", 660)), D("2026-12-01 01:35:10"))   # already +11
        self.assertEqual(local("2026-11-30 09:35:10", ti.Zone("", -300)), D("2026-12-01 01:35:10"))  # -5 -> 14:35 UTC
        self.assertEqual(local("2026-11-30 14:35:10", ti.Zone("", 0)), D("2026-12-01 01:35:10"))
        self.assertEqual(local("2026-12-01 00:05:10", ti.Zone("", 570)), D("2026-12-01 01:35:10"))   # +9:30
        self.assertEqual(local("2026-06-15 12:00:00", ti.Zone("", 660)), D("2026-06-15 11:00:00"))   # +11 file, winter
        self.assertEqual(local("2026-06-15 12:00:00", ti.Zone("", 600)), D("2026-06-15 12:00:00"))

    def test_named_zones(self):
        self.assertEqual(local("2026-11-30 08:35:10", CHICAGO), D("2026-12-01 01:35:10"))   # CST is UTC-6
        self.assertEqual(local("2026-11-30 09:35:10", NEW_YORK), D("2026-12-01 01:35:10"))  # EST is UTC-5
        self.assertEqual(local("2026-12-15 12:00:00", LONDON), D("2026-12-15 23:00:00"))    # GMT, Sydney +11
        self.assertEqual(local("2026-06-15 12:00:00", LONDON), D("2026-06-15 21:00:00"))    # BST = UTC+1, Sydney +10
        self.assertEqual(local("2026-07-01 08:30:00", CHICAGO), D("2026-07-01 23:30:00"))   # CDT = UTC-5, Sydney +10
        self.assertEqual(local("2026-12-01 01:35:10", SYDNEY), D("2026-12-01 01:35:10"))
        self.assertEqual(local("2026-06-15 23:59:59", SYDNEY), D("2026-06-15 23:59:59"))

    def test_the_files_own_offset_wins_over_the_chosen_zone(self):
        for zone in (UTC, CHICAGO, SYDNEY, ti.Zone("", 660), ti.Zone("", -300)):
            with self.subTest(zone=zone.key):
                self.assertEqual(local("2026-11-30 14:35:10", zone, offset=0), D("2026-12-01 01:35:10"))
                self.assertEqual(local("2026-12-01 01:35:10", zone, offset=660), D("2026-12-01 01:35:10"))
                self.assertEqual(local("2026-11-30 08:35:10", zone, offset=-360), D("2026-12-01 01:35:10"))

    def test_a_date_with_no_time_is_kept_as_written(self):
        day = ti.Stamp(datetime(2026, 12, 1), None, has_time=False, has_seconds=False)
        for zone in (UTC, CHICAGO, SYDNEY, ti.Zone("", -300)):
            with self.subTest(zone=zone.key):
                self.assertEqual(ti.to_local(day, zone), datetime(2026, 12, 1))

    def test_sydney_clocks_go_back_on_5_april_2026(self):
        """At 3:00 am summer time (16:00 UTC on the 4th) the clocks go back to 2:00 am."""
        self.assertEqual(local("2026-04-04 15:59:00", UTC), D("2026-04-05 02:59:00"))   # still +11
        self.assertEqual(local("2026-04-04 16:00:00", UTC), D("2026-04-05 02:00:00"))   # now +10
        self.assertEqual(local("2026-04-04 16:30:00", UTC), D("2026-04-05 02:30:00"))
        self.assertEqual(local("2026-04-04 17:00:00", UTC), D("2026-04-05 03:00:00"))
        self.assertEqual(local("2026-04-03 12:00:00", UTC), D("2026-04-03 23:00:00"))   # the days before: +11
        self.assertEqual(local("2026-04-06 12:00:00", UTC), D("2026-04-06 22:00:00"))   # the days after: +10
        # the same instants written with their own offset
        self.assertEqual(local("2026-04-05 02:30:00", UTC, offset=660), D("2026-04-05 02:30:00"))
        self.assertEqual(local("2026-04-05 02:30:00", UTC, offset=600), D("2026-04-05 02:30:00"))
        self.assertEqual(local("2026-04-05 03:30:00", UTC, offset=660), D("2026-04-05 02:30:00"))

    def test_sydney_clocks_go_forward_on_4_october_2026(self):
        """At 2:00 am standard time (16:00 UTC on the 3rd) the clocks jump to 3:00 am."""
        self.assertEqual(local("2026-10-03 15:59:00", UTC), D("2026-10-04 01:59:00"))   # still +10
        self.assertEqual(local("2026-10-03 16:00:00", UTC), D("2026-10-04 03:00:00"))   # now +11
        self.assertEqual(local("2026-10-03 16:30:00", UTC), D("2026-10-04 03:30:00"))
        self.assertEqual(local("2026-10-02 12:00:00", UTC), D("2026-10-02 22:00:00"))   # the days before: +10
        self.assertEqual(local("2026-10-05 12:00:00", UTC), D("2026-10-05 23:00:00"))   # the days after: +11
        self.assertEqual(local("2026-10-04 01:30:00", UTC, offset=600), D("2026-10-04 01:30:00"))
        self.assertEqual(local("2026-10-04 03:30:00", UTC, offset=660), D("2026-10-04 03:30:00"))
        self.assertEqual(local("2026-10-04 02:30:00", UTC, offset=600), D("2026-10-04 03:30:00"))   # 2:30 never happened

    def test_us_clocks_go_forward_on_8_march_2026(self):
        """Chicago: 1:59 am CST (UTC-6) is followed by 3:00 am CDT (UTC-5). Sydney is on UTC+11 that day."""
        self.assertEqual(local("2026-03-08 01:30:00", CHICAGO), D("2026-03-08 18:30:00"))   # 07:30 UTC
        self.assertEqual(local("2026-03-08 03:30:00", CHICAGO), D("2026-03-08 19:30:00"))   # 08:30 UTC: 1 h later
        self.assertEqual(local("2026-03-06 09:30:00", CHICAGO), D("2026-03-07 02:30:00"))   # Friday: 15:30 UTC
        self.assertEqual(local("2026-03-09 09:30:00", CHICAGO), D("2026-03-10 01:30:00"))   # Monday: 14:30 UTC
        self.assertEqual(local("2026-03-08 01:59:00", NEW_YORK), D("2026-03-08 17:59:00"))  # 06:59 UTC
        self.assertEqual(local("2026-03-08 03:00:00", NEW_YORK), D("2026-03-08 18:00:00"))  # 07:00 UTC

    def test_us_clocks_go_back_on_1_november_2026(self):
        """Chicago: CDT (UTC-5) until 2:00 am, then CST (UTC-6). Sydney is on UTC+11."""
        self.assertEqual(local("2026-11-01 00:30:00", CHICAGO), D("2026-11-01 16:30:00"))   # 05:30 UTC
        self.assertEqual(local("2026-11-01 03:00:00", CHICAGO), D("2026-11-01 20:00:00"))   # 09:00 UTC
        self.assertEqual(local("2026-10-30 09:30:00", CHICAGO), D("2026-10-31 01:30:00"))   # Friday: 14:30 UTC
        self.assertEqual(local("2026-11-02 09:30:00", CHICAGO), D("2026-11-03 02:30:00"))   # Monday: 15:30 UTC

    def test_zone_labels_for_the_preview(self):
        self.assertEqual(ti.offset_label(0), "UTC")
        self.assertEqual(ti.offset_label(660), "UTC+11:00")
        self.assertEqual(ti.offset_label(570), "UTC+9:30")
        self.assertEqual(ti.offset_label(-300).replace("\u2212", "-"), "UTC-5:00")
        self.assertEqual(ti.Zone("", 660).label, "UTC+11:00")
        self.assertIn("Sydney", SYDNEY.label)
        self.assertIn("UTC", UTC.label)
        self.assertTrue(CHICAGO.label)


GENERIC_HEAD = "Symbol,Side,Qty,Entry Price,Exit Price,Entry Time,Exit Time\n"
ORDERS_HEAD = "orderId,Account,Order ID,B/S,Contract,Product,avgPrice,filledQty,Fill Time,Status\n"


def generic(rows: list[str], zone: ti.Zone | None = None):
    """A small Generic CSV (one finished trade per row) -> Preview. Its headers are guessed, as the dialog does."""
    t = table(GENERIC_HEAD + "".join(r + "\n" for r in rows))
    return ti.preview(t, "generic", zone=zone, mapping=ti.guess_mapping(t))


def times(pv) -> list[tuple[str, str, str]]:
    return [(c.trade_date, c.trade_time, c.exit_time) for c in pv.candidates]


class GenericFileZones(unittest.TestCase):
    """Times in a file whose zone the journal can't know: the chosen zone applies, unless the file states its own."""

    ROW = "MNQZ6,Long,1,25600,25610,{},{}"

    def test_the_headers_of_this_little_file_are_recognised(self):
        t = table(GENERIC_HEAD + self.ROW.format("2026-12-01 01:35:10", "2026-12-01 01:52:40") + "\n")
        m = ti.guess_mapping(t)
        self.assertEqual(m["kind"], ti.KIND_TRADES)
        self.assertEqual(ti.missing_fields(m), [])
        self.assertEqual(m["cols"].get("date"), "Entry Time")
        self.assertEqual(m["cols"].get("exit_date"), "Exit Time")

    def test_no_zone_in_the_file_means_sydney_time_as_written(self):
        pv = generic([self.ROW.format("2026-11-30 08:35:10", "2026-11-30 08:52:40")])
        self.assertEqual(times(pv), [("2026-11-30", "08:35", "08:52")])
        self.assertEqual(pv.parsed.zone.name, home_zone.name())
        self.assertFalse(pv.parsed.zone_fixed, "the user can still say which zone it is")
        self.assertTrue(pv.parsed.zone.why, "the preview says why this zone was assumed")

    def test_the_chosen_zone_is_applied(self):
        pv = generic([self.ROW.format("2026-11-30 08:35:10", "2026-11-30 08:52:40")], zone=CHICAGO)
        self.assertEqual(times(pv), [("2026-12-01", "01:35", "01:52")])     # CST + 17 h
        pv = generic([self.ROW.format("2026-11-30 14:35:10", "2026-11-30 14:52:40")], zone=UTC)
        self.assertEqual(times(pv), [("2026-12-01", "01:35", "01:52")])

    def test_the_zone_saved_with_the_mapping_is_applied(self):
        t = table(GENERIC_HEAD + self.ROW.format("2026-11-30 08:35:10", "2026-11-30 08:52:40") + "\n")
        mapping = dict(ti.guess_mapping(t), zone="America/Chicago")
        pv = ti.preview(t, "generic", mapping=mapping)
        self.assertEqual(times(pv), [("2026-12-01", "01:35", "01:52")])
        mapping = dict(ti.guess_mapping(t), zone="offset:-360")
        self.assertEqual(times(ti.preview(t, "generic", mapping=mapping)), [("2026-12-01", "01:35", "01:52")])

    def test_utc_times_in_the_file_are_detected_and_win_over_the_chosen_zone(self):
        for zone in (None, CHICAGO, SYDNEY):
            with self.subTest(zone=zone.key if zone else None):
                pv = generic([self.ROW.format("2026-11-30T14:35:10Z", "2026-11-30T14:52:40Z")], zone=zone)
                self.assertEqual(times(pv), [("2026-12-01", "01:35", "01:52")])
                self.assertTrue(pv.parsed.zone_fixed, "the file states its zone: nothing to choose")
                self.assertEqual(pv.parsed.zone.label, "UTC")

    def test_offsets_in_the_file_are_detected_and_win_over_the_chosen_zone(self):
        for zone in (None, UTC, CHICAGO):
            with self.subTest(zone=zone.key if zone else None):
                pv = generic([self.ROW.format("2026-11-30T08:35:10-06:00", "2026-11-30T08:52:40-06:00")], zone=zone)
                self.assertEqual(times(pv), [("2026-12-01", "01:35", "01:52")])
                self.assertTrue(pv.parsed.zone_fixed)
                self.assertEqual(pv.parsed.zone.label.replace("\u2212", "-"), "UTC-6:00")

    def test_each_rows_own_offset_is_used_across_the_sydney_change(self):
        pv = generic([self.ROW.format("2026-10-04T01:30:00+10:00", "2026-10-04T01:45:00+10:00"),
                      self.ROW.format("2026-10-04T03:30:00+11:00", "2026-10-04T03:45:00+11:00"),
                      self.ROW.format("2026-04-05T02:30:00+11:00", "2026-04-05T02:40:00+10:00")], zone=CHICAGO)
        self.assertEqual(pv.parsed.problems, [])
        # the last one: in at 2:30 am summer time, out at 2:40 am standard time, 70 minutes later
        self.assertEqual(sorted(times(pv)), [("2026-04-05", "02:30", "02:40"), ("2026-10-04", "01:30", "01:45"),
                                             ("2026-10-04", "03:30", "03:45")])

    def test_epoch_times_are_utc(self):
        pv = generic([self.ROW.format("1796135710", "1796135710123")], zone=CHICAGO)
        self.assertEqual(times(pv), [("2026-12-02", "01:35", "01:35")])

    def test_an_impossible_utc_offset_is_a_flagged_row_not_a_crash(self):
        """FIXED BUG (was trade_import.py:267-294 and :418): parse_clock accepts any two-digit hour as a UTC offset
        ("+25:00", "+99"), and to_local then raises ValueError from timezone(). One such row stops the whole
        import with a traceback instead of being listed as a row that couldn't be read."""
        pv = generic([self.ROW.format("2026-12-01T01:35:10+25:00", "2026-12-01T01:40:10+25:00"),
                      self.ROW.format("2026-12-01T02:35:10+11:00", "2026-12-01T02:40:10+11:00")])
        self.assertEqual([p.line for p in pv.parsed.problems], [2])
        self.assertEqual(times(pv), [("2026-12-01", "02:35", "02:40")])

    def test_a_placeholder_date_at_the_edge_of_the_calendar_is_a_flagged_row_not_a_crash(self):
        """FIXED BUG (was trade_import.py:419): to_local lets OverflowError out when the conversion leaves the years 1-9999.
        "9999-12-31 23:59:59" and "0001-01-01 00:00:00" are the usual placeholders for "no date" in exports, so one
        such cell stops the whole import with a traceback (unless the zone happens to be Sydney itself)."""
        for label, text, zone in (("end of time, file in UTC", "9999-12-31 23:59:59", UTC),
                                  ("start of time, file on UTC+11", "0001-01-01 00:00:00", ti.Zone("", 660))):
            with self.subTest(label):
                pv = generic([self.ROW.format("2026-12-01 01:35:10", text),
                              self.ROW.format("2026-12-01 02:35:10", "2026-12-01 02:40:10")], zone=zone)
                self.assertEqual([p.line for p in pv.parsed.problems], [2])
                self.assertEqual(len(pv.candidates), 1)


class TradovatePcOffset(unittest.TestCase):
    """Orders, Performance and Position History write their times on the exporting PC's clock (v_tradovate.md,
    section D). A pc_offset handed in is one fixed offset for the whole file; what happens when it is left out
    is in TradovateDaylightSaving. Fills has _timestamp, which is UTC whatever the PC."""

    LOCAL_TIME_FILES = (("tradovate_orders.csv", "tradovate_orders"),
                        ("tradovate_performance.csv", "tradovate_performance"),
                        ("tradovate_position_history.csv", "tradovate_positions"))

    def fills_at(self, name: str, fmt: str, **kw) -> dict[str, datetime]:
        parsed = ti.parse(ti.read_table(SAMPLES / name), fmt, **kw)
        self.assertGreater(len(parsed.fills), 10)
        return {f.key: f.at for f in parsed.fills}

    def test_a_different_pc_offset_shifts_every_time_by_exactly_that_much(self):
        for name, fmt in self.LOCAL_TIME_FILES:
            base = self.fills_at(name, fmt, pc_offset=660)
            # a PC further west wrote the same clock time later: 660 - offset minutes later
            for offset in (0, 600, 570, 720, -300, -420):
                with self.subTest(name=name, pc_offset=offset):
                    shifted = self.fills_at(name, fmt, pc_offset=offset)
                    self.assertEqual(set(shifted), set(base))
                    self.assertEqual({shifted[k] - base[k] for k in base}, {timedelta(minutes=660 - offset)})

    def test_pc_offset_zero_is_utc_not_missing(self):
        """0 is a real offset (a PC on UTC): it must not fall back to this PC's own clock."""
        pv = ti.preview(ti.read_table(SAMPLES / "tradovate_orders.csv"), "tradovate_orders", pc_offset=0)
        first = min(pv.candidates, key=lambda c: c.entry_at)
        # T1's fill time is written 12/01/2026 01:35:10; read as UTC that is 12:35:10 in Sydney
        self.assertEqual((first.trade_date, first.trade_time, first.exit_time), ("2026-12-01", "12:35", "12:52"))

    def test_fills_report_ignores_the_pc_offset(self):
        base = self.fills_at("tradovate_fills.csv", "tradovate_fills", pc_offset=660)
        for offset in (0, 600, -300, 720, None):
            with self.subTest(pc_offset=offset):
                self.assertEqual(self.fills_at("tradovate_fills.csv", "tradovate_fills", pc_offset=offset), base)

    def test_fills_report_ignores_a_chosen_zone_too(self):
        base = self.fills_at("tradovate_fills.csv", "tradovate_fills", pc_offset=660)
        self.assertEqual(self.fills_at("tradovate_fills.csv", "tradovate_fills", zone=CHICAGO, pc_offset=660), base)

    def test_a_chosen_zone_replaces_the_pc_offset(self):
        for name, fmt in self.LOCAL_TIME_FILES:
            with self.subTest(name):
                base = self.fills_at(name, fmt, pc_offset=660)
                chosen = self.fills_at(name, fmt, zone=CHICAGO, pc_offset=660)
                # Chicago is UTC-6 in December: the same clock time is 17 hours later than on a UTC+11 PC
                self.assertEqual({chosen[k] - base[k] for k in base}, {timedelta(hours=17)})

    def test_the_zone_shown_on_the_preview(self):
        for name, fmt in self.LOCAL_TIME_FILES:
            with self.subTest(name):
                parsed = ti.parse(ti.read_table(SAMPLES / name), fmt, pc_offset=660)
                self.assertEqual((parsed.zone.name, parsed.zone.minutes), ("", 660))
                self.assertEqual(parsed.zone.label, "UTC+11:00")
                self.assertFalse(parsed.zone_fixed, "the PC's clock is a guess the user can change")
                self.assertTrue(parsed.zone.why)
                parsed = ti.parse(ti.read_table(SAMPLES / name), fmt, pc_offset=-300)
                self.assertEqual(parsed.zone.label.replace("\u2212", "-"), "UTC-5:00")
        parsed = ti.parse(ti.read_table(SAMPLES / "tradovate_fills.csv"), "tradovate_fills", pc_offset=660)
        self.assertEqual(parsed.zone.label, "UTC")
        self.assertTrue(parsed.zone_fixed, "the file says UTC: nothing to choose")
        self.assertTrue(parsed.zone.why)

    def orders(self, rows: list[str], pc_offset: int) -> list[datetime]:
        t = table(ORDERS_HEAD + "".join(r + "\n" for r in rows))
        self.assertEqual(ti.detect_format(t), "tradovate_orders")
        parsed = ti.parse(t, "tradovate_orders", pc_offset=pc_offset)
        self.assertEqual(parsed.problems, [])
        return [f.at for f in parsed.fills]

    def test_one_fixed_offset_for_a_file_that_crosses_the_october_change(self):
        """Downloaded in summer (PC on +11), so every row is UTC+11, also the ones from before 4 October."""
        at = self.orders(["1,A,1, Buy,MNQZ6,MNQ,25000.0,1,10/03/2026 12:00:00, Filled",     # 01:00 UTC, Sydney +10
                          "2,A,2, Sell,MNQZ6,MNQ,25010.0,1,10/04/2026 12:00:00, Filled"],   # 01:00 UTC, Sydney +11
                         pc_offset=660)
        self.assertEqual(at, [D("2026-10-03 11:00:00"), D("2026-10-04 12:00:00")])

    def test_one_fixed_offset_for_a_file_that_crosses_the_april_change(self):
        """Downloaded in winter (PC on +10), so every row is UTC+10, also the ones from before 5 April."""
        at = self.orders(["1,A,1, Buy,MNQM6,MNQ,25000.0,1,04/04/2026 12:00:00, Filled",     # 02:00 UTC, Sydney +11
                          "2,A,2, Sell,MNQM6,MNQ,25010.0,1,04/06/2026 12:00:00, Filled"],   # 02:00 UTC, Sydney +10
                         pc_offset=600)
        self.assertEqual(at, [D("2026-04-04 13:00:00"), D("2026-04-06 12:00:00")])

    def test_tradovate_dates_are_month_first(self):
        at = self.orders(["1,A,1, Buy,MNQZ6,MNQ,25000.0,1,12/01/2026 01:35:10, Filled",
                          "2,A,2, Sell,MNQZ6,MNQ,25010.0,1,12/04/2026 01:40:00, Filled"], pc_offset=660)
        self.assertEqual(at, [D("2026-12-01 01:35:10"), D("2026-12-04 01:40:00")])


def sydney_pc(moment: float | None = None) -> int:
    """Stands in for ti.pc_offset_minutes on a PC set to Sydney time, whatever the PC running the tests is set to."""
    zone = ZoneInfo("Australia/Sydney")
    at = datetime.fromtimestamp(moment, zone) if moment is not None else datetime.now(zone)
    return at.utcoffset() // timedelta(minutes=1)


def chicago_pc(moment: float | None = None) -> int:
    zone = ZoneInfo("America/Chicago")
    at = datetime.fromtimestamp(moment, zone) if moment is not None else datetime.now(zone)
    return at.utcoffset() // timedelta(minutes=1)


def downloaded(text: str, when: str | None) -> ti.Table:
    """The table of a file downloaded at `when` (UTC); None for one whose date isn't known."""
    t = table(text)
    t.modified = datetime.fromisoformat(when + "+00:00").timestamp() if when else None
    return t


PERFORMANCE_HEAD = "symbol,buyFillId,sellFillId,qty,buyPrice,sellPrice,pnl,boughtTimestamp,soldTimestamp\n"
POSITIONS_HEAD = ("Account,Contract,Buy Fill ID,Sell Fill ID,Paired Qty,Buy Price,Sell Price,P/L,Bought Timestamp,"
                  "Sold Timestamp\n")
FILLS_HEAD = "Fill ID,Order ID,_timestamp,Timestamp,Account,B/S,Quantity,Price,Contract\n"


class TradovateDaylightSaving(unittest.TestCase):
    """FIXED BUG (trade_import.py _tradovate_zone): Orders, Performance and Position History are written on the
    PC's clock, each time with the offset of its own day. The whole file was read with the one offset the PC had
    on the day of the download, so a September trade in a file downloaded in December came in an hour early.
    A PC on Sydney time now gets Sydney time by name, and every row is read with the offset of its own day."""

    SUMMER, WINTER = "2026-12-03 02:00:00", "2026-06-15 02:00:00"     # when the file was downloaded (UTC)

    # Sydney's clocks went forward on 4 October 2026 (2:00 am -> 3:00 am) and back on 5 April (3:00 am -> 2:00 am).
    # Times as a Sydney PC writes them, month first; read back they are the same clock times.
    OCTOBER = ("10/02/2026 12:00:00", "10/04/2026 01:59:59", "10/04/2026 03:00:00", "10/05/2026 12:00:00")
    APRIL = ("04/03/2026 12:00:00", "04/05/2026 01:59:59", "04/05/2026 03:00:00", "04/06/2026 12:00:00")
    DECEMBER = ("12/01/2026 01:35:10", "12/01/2026 01:52:40")

    def setUp(self):
        patcher = mock.patch.object(ti, "pc_offset_minutes", sydney_pc)
        patcher.start()
        self.addCleanup(patcher.stop)

    @staticmethod
    def written(text: str) -> datetime:
        return datetime.strptime(text, "%m/%d/%Y %H:%M:%S")

    @staticmethod
    def orders_text(stamps) -> str:
        return ORDERS_HEAD + "".join(f"{i + 1},A,{i + 1}, {'Sell' if i % 2 else 'Buy'},MNQZ6,MNQ,25000.0,1,{at}, Filled\n"
                                     for i, at in enumerate(stamps))

    @staticmethod
    def pairs_text(stamps, positions: bool) -> str:
        """One row per two times: bought at the first, sold at the second."""
        rows = []
        for i in range(0, len(stamps), 2):
            ids = f"{7000 + i},{7001 + i}"
            rows.append(f"A,MNQZ6,{ids},1,25000.00,25010.00,20.00,{stamps[i]},{stamps[i + 1]}\n" if positions else
                        f"MNQZ6,{ids},1,25000.00,25010.00,$20.00,{stamps[i]},{stamps[i + 1]}\n")
        return (POSITIONS_HEAD if positions else PERFORMANCE_HEAD) + "".join(rows)

    def files(self, stamps):
        """The same times in each of the three local-time reports: (format, text)."""
        return (("tradovate_orders", self.orders_text(stamps)),
                ("tradovate_performance", self.pairs_text(stamps, positions=False)),
                ("tradovate_positions", self.pairs_text(stamps, positions=True)))

    def read(self, fmt: str, text: str, when: str | None, **kw) -> list[datetime]:
        t = downloaded(text, when)
        self.assertEqual(ti.detect_format(t), fmt)
        parsed = ti.parse(t, fmt, **kw)
        self.assertEqual(parsed.problems, [])
        return [f.at for f in parsed.fills]

    def test_which_clock_the_file_is_read_on(self):
        text = self.orders_text(self.DECEMBER)
        for label, pc, when, name, minutes in (
                ("Sydney PC, summer download", sydney_pc, self.SUMMER, "Australia/Sydney", 0),
                ("Sydney PC, winter download", sydney_pc, self.WINTER, "Australia/Sydney", 0),
                ("Sydney PC, a file with no date", sydney_pc, None, "Australia/Sydney", 0),
                # Brisbane agrees with Sydney all winter but never changes its clocks: not Sydney time
                ("Brisbane PC, winter download", lambda moment=None: 600, self.WINTER, "", 600),
                ("Brisbane PC, summer download", lambda moment=None: 600, self.SUMMER, "", 600),
                ("a PC always on +11", lambda moment=None: 660, self.SUMMER, "", 660),
                ("Chicago PC, winter there", chicago_pc, self.SUMMER, "", -360),
                ("Chicago PC, summer there", chicago_pc, self.WINTER, "", -300),
                ("a PC on UTC", lambda moment=None: 0, self.SUMMER, "", 0)):
            with self.subTest(label), mock.patch.object(ti, "pc_offset_minutes", pc):
                zone = ti.parse(downloaded(text, when), "tradovate_orders").zone
                self.assertEqual((zone.name, zone.minutes), (name, minutes))
                self.assertFalse(zone.assumed)
                self.assertIn("clock of the PC that downloads the file", zone.why)
                self.assertEqual("this PC is on Sydney time" in zone.why, bool(name))
                self.assertEqual("as it was that day" in zone.why, not name)

    def test_pc_keeps_local_time(self):
        winter = datetime.fromisoformat(self.WINTER + "+00:00").timestamp()
        self.assertTrue(ti.pc_keeps_local_time(winter))
        self.assertTrue(ti.pc_keeps_local_time())
        for pc in (lambda moment=None: 600, lambda moment=None: 660, chicago_pc):
            with mock.patch.object(ti, "pc_offset_minutes", pc):
                self.assertFalse(ti.pc_keeps_local_time(winter))
                self.assertFalse(ti.pc_keeps_local_time())

    def test_what_the_preview_says_about_it(self):
        for fmt, text in self.files(self.DECEMBER):
            with self.subTest(fmt):
                parsed = ti.parse(downloaded(text, self.SUMMER), fmt)
                self.assertEqual(parsed.zone.label, "Sydney time")
                self.assertEqual(parsed.zone.why, "Tradovate writes these times on the clock of the PC that downloads "
                                                  "the file, and this PC is on Sydney time (daylight saving included)")
                self.assertFalse(parsed.zone_fixed, "the PC's clock is still a guess the user can change")
                # the box offers it once, first, and every other zone after it
                choices = ti.zone_choices(parsed.zone)
                self.assertIs(choices[0], parsed.zone)
                self.assertEqual([z.key for z in choices].count("Australia/Sydney"), 1)

    def test_rows_on_both_sides_of_a_change_keep_their_own_clock_time(self):
        for change, stamps in (("October", self.OCTOBER), ("April", self.APRIL)):
            for fmt, text in self.files(stamps):
                for when in (self.SUMMER, self.WINTER, None):
                    with self.subTest(change=change, fmt=fmt, downloaded=when):
                        self.assertEqual(self.read(fmt, text, when), [self.written(x) for x in stamps])

    def test_the_september_trade_in_a_file_downloaded_in_december(self):
        """The reported case: Fill Time 09/15/2026 10:00:00 is 10:00 in Sydney, not 09:00."""
        stamps = ("09/15/2026 10:00:00", "09/15/2026 10:20:00", "12/01/2026 10:00:00", "12/01/2026 10:20:00")
        for fmt, text in self.files(stamps):
            with self.subTest(fmt):
                pv = ti.preview(downloaded(text, self.SUMMER), fmt)
                self.assertEqual(sorted(times(pv)), [("2026-09-15", "10:00", "10:20"), ("2026-12-01", "10:00", "10:20")])

    def test_the_hour_that_never_was_and_the_hour_that_came_twice(self):
        """4 October, 2:00 to 3:00 am doesn't exist in Sydney, and 5 April, 2:00 to 3:00 am happens twice (the file
        can't say which one). The journal keeps Sydney clock times, so both stay exactly as the file has them.
        (Futures are shut both times: it is Saturday in Chicago.)"""
        stamps = ("10/04/2026 02:30:00", "10/04/2026 02:59:59", "04/05/2026 02:00:00", "04/05/2026 02:30:00")
        for fmt, text in self.files(stamps):
            for when in (self.SUMMER, self.WINTER):
                with self.subTest(fmt, downloaded=when):
                    self.assertEqual(self.read(fmt, text, when), [self.written(x) for x in stamps])

    def test_a_pc_offset_handed_in_is_that_offset_for_every_row(self):
        """pc_offset says how many minutes the file's clock is from UTC and nothing about daylight saving, so it
        stays one fixed offset even when it is what a Sydney PC has that day."""
        for fmt, text in self.files(self.OCTOBER):
            with self.subTest(fmt):
                parsed = ti.parse(downloaded(text, self.SUMMER), fmt, pc_offset=660)
                self.assertEqual((parsed.zone.name, parsed.zone.minutes, parsed.zone.label), ("", 660, "UTC+11:00"))
                # the two times from before the change were written on +10: read as +11 they are an hour early
                self.assertEqual([f.at for f in parsed.fills],
                                 [D("2026-10-02 11:00:00"), D("2026-10-04 00:59:59"), D("2026-10-04 03:00:00"),
                                  D("2026-10-05 12:00:00")])

    def test_a_chosen_zone_still_wins(self):
        for fmt, text in self.files(self.DECEMBER):
            with self.subTest(fmt):
                parsed = ti.parse(downloaded(text, self.SUMMER), fmt, zone=CHICAGO)
                self.assertEqual(parsed.zone, CHICAGO)
                # Chicago is UTC-6 in December: 01:35:10 there is 18:35:10 in Sydney
                self.assertEqual([f.at for f in parsed.fills], [D("2026-12-01 18:35:10"), D("2026-12-01 18:52:40")])
                again = ti.parse(downloaded(text, self.SUMMER), fmt, zone=ti.Zone("", 660))
                self.assertEqual([f.at for f in again.fills], [self.written(x) for x in self.DECEMBER])

    def test_a_pc_elsewhere_keeps_one_fixed_offset(self):
        with mock.patch.object(ti, "pc_offset_minutes", chicago_pc):
            at = self.read("tradovate_orders", self.orders_text(self.OCTOBER), self.SUMMER)
        # every row read as UTC-6, the PC's offset on the day of the download: 12:00 there is 18:00 UTC
        self.assertEqual(at, [D("2026-10-03 04:00:00"), D("2026-10-04 18:59:59"), D("2026-10-04 20:00:00"),
                              D("2026-10-06 05:00:00")])

    def test_a_fills_row_without_its_utc_time_falls_back_to_the_pc_clock(self):
        """A Fills row whose _timestamp is unreadable is read from its Timestamp column, which is on the PC's
        clock like the other reports: with the offset of its own day on a Sydney PC."""
        text = (FILLS_HEAD + "1,11,2026-12-01 01:00:00.000Z,12/01/2026 12:00:00,A, Buy,1,25000.00,MNQZ6\n"
                             "2,12,,09/15/2026 10:00:00,A, Sell,1,25010.00,MNQZ6\n"
                             "3,13,,12/02/2026 10:00:00,A, Buy,1,25000.00,MNQZ6\n")
        t = downloaded(text, self.SUMMER)
        self.assertEqual(ti.detect_format(t), "tradovate_fills")
        parsed = ti.parse(t, "tradovate_fills")
        self.assertEqual(parsed.problems, [])
        self.assertEqual((parsed.zone.label, parsed.zone_fixed), ("UTC", True))
        self.assertEqual([f.at for f in parsed.fills],
                         [D("2026-12-01 12:00:00"), D("2026-09-15 10:00:00"), D("2026-12-02 10:00:00")])
        fixed = ti.parse(t, "tradovate_fills", pc_offset=660)      # September read on +11: an hour early
        self.assertEqual([f.at for f in fixed.fills],
                         [D("2026-12-01 12:00:00"), D("2026-09-15 09:00:00"), D("2026-12-02 10:00:00")])


class NoTimeZoneData(unittest.TestCase):
    """FIXED BUG (trade_import.py to_local and Zone.tzinfo): when Sydney's rules couldn't be loaded the time was
    kept as written, and an unknown zone was read as UTC, both without a word. Every time imported was then
    wrong by hours. The import now stops with a message instead."""

    def without(self, *missing: str):
        """Zone data that lacks these zones (all of them when none is named)."""
        def lookup(name):
            if not missing or name in missing:
                raise ZoneInfoNotFoundError(f"No time zone found with key {name}")
            return ZoneInfo(name)
        patcher = mock.patch.object(ti, "ZoneInfo", lookup)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_an_unknown_zone_is_an_error_not_utc(self):
        for name in ("Mars/Olympus_Mons", "Sydney", "australia sydney", "../UTC", "/etc/passwd"):
            with self.subTest(name):
                with self.assertRaises(ti.CsvError) as caught:
                    ti.Zone(name).tzinfo()
                self.assertIn(f"the time zone “{name}” can’t be loaded", str(caught.exception))
                with self.assertRaises(ti.CsvError):
                    local("2026-12-01 01:35:10", ti.Zone(name))
        # a zone that exists, and a fixed offset, are what they always were
        self.assertEqual(ti.Zone("America/Chicago").tzinfo(), ZoneInfo("America/Chicago"))
        self.assertEqual(ti.Zone("", 660).tzinfo().utcoffset(None), timedelta(hours=11))

    def test_without_the_files_zone_no_time_is_converted(self):
        self.without("America/Chicago")
        with self.assertRaises(ti.CsvError) as caught:
            local("2026-12-01 01:35:10", CHICAGO)
        self.assertIn("“Chicago time (CME)”", str(caught.exception))
        # a time that states its own offset doesn't need the file's zone
        self.assertEqual(local("2026-11-30 14:35:10", CHICAGO, offset=0), D("2026-12-01 01:35:10"))

    def test_no_sample_gets_wrong_times(self):
        """Times that state their own offset are still right; every other file stops with the message. (The journal's own
        zone is there, or it wouldn't have opened.)"""
        def times(name) -> list:
            t = ti.read_table(SAMPLES / name)
            pv = ti.preview(t, SPECS[name]["fmt"], pc_offset=None, mapping=mapping_for(name, t))
            return [(f.at, f.price) for c in pv.candidates for f in c.fills]
        right = {name: times(name) for name in SPECS}
        self.without()
        stopped = set()
        for name in SPECS:
            with self.subTest(name=name):
                try:
                    self.assertEqual(times(name), right[name])
                except ti.CsvError as e:
                    self.assertIn("time-zone data is missing", str(e))
                    stopped.add(name)
        self.assertTrue(stopped)
        self.assertLess(stopped, set(SPECS))


# ================================================================================================================
# 5. which export is it?
# ================================================================================================================

class DetectFormat(unittest.TestCase):

    SAMPLE_FORMATS = {
        "tradovate_fills.csv": "tradovate_fills",
        "tradovate_fills_first_two_days.csv": "tradovate_fills",
        "tradovate_orders.csv": "tradovate_orders",
        "tradovate_performance.csv": "tradovate_performance",
        "tradovate_position_history.csv": "tradovate_positions",
        "deepcharts.csv": "deepcharts",
        "deepcharts_old_layout.csv": None,          # never seen as a real file: must be mapped, not guessed
        "generic_trades.csv": None,
        "generic_fills_semicolon.csv": None,
        "wrong_format_bank_statement.csv": None,
        "tradovate_cash_history.csv": None,
    }

    def test_every_sample(self):
        for name, fmt in self.SAMPLE_FORMATS.items():
            with self.subTest(name):
                self.assertEqual(ti.detect_format(ti.read_table(SAMPLES / name)), fmt)

    def test_every_sample_file_is_covered(self):
        refused = {"empty.csv", "only_blank_lines.csv", "header_only.csv", "one_column.csv", "not_a_csv.csv"}
        on_disk = {p.name for p in SAMPLES.glob("*.csv")}
        self.assertEqual(on_disk - refused - set(self.SAMPLE_FORMATS), set(), "a sample this file doesn't test")
        self.assertEqual(set(self.SAMPLE_FORMATS) - on_disk, set(), "a sample is missing: run tests/make_samples.py")

    def test_every_known_format_has_a_source_and_a_label(self):
        for fmt in {f for f in self.SAMPLE_FORMATS.values() if f} | {"generic"}:
            with self.subTest(fmt):
                source, label = ti.FORMATS[fmt]
                self.assertIn(source, ti.SOURCES)
                self.assertTrue(label)

    def test_the_file_name_does_not_matter(self):
        data = (SAMPLES / "tradovate_orders.csv").read_bytes()
        path = TMP / "deepcharts fills performance.csv"
        path.write_bytes(data)
        self.assertEqual(ti.detect_format(ti.read_table(path)), "tradovate_orders")

    def test_the_order_and_case_of_the_columns_do_not_matter(self):
        for name, fmt in self.SAMPLE_FORMATS.items():
            if fmt is None:
                continue
            t = ti.read_table(SAMPLES / name)
            with self.subTest(name):
                self.assertEqual(ti.detect_format(ti.Table(t.headers[::-1], [])), fmt)
                self.assertEqual(ti.detect_format(ti.Table(sorted(t.headers), [])), fmt)
                self.assertEqual(ti.detect_format(ti.Table([h.upper() for h in t.headers], [])), fmt)
                self.assertEqual(ti.detect_format(ti.Table(t.headers + ["Extra column"], [])), fmt)

    def test_a_missing_key_column_means_it_is_not_that_export(self):
        t = ti.read_table(SAMPLES / "deepcharts.csv")
        for gone in ("Symbol", "Quantity", "Entry DT", "Entry Price", "Exit DT", "Exit Price", "ProfitLoss"):
            with self.subTest(without=gone):
                self.assertIsNone(ti.detect_format(ti.Table([h for h in t.headers if h != gone], [])))
        t = ti.read_table(SAMPLES / "tradovate_fills.csv")
        self.assertIsNone(ti.detect_format(ti.Table([h for h in t.headers if h != "_timestamp"], [])))

    def test_cash_history_holds_no_trades_and_says_what_to_download_instead(self):
        t = ti.read_table(SAMPLES / "tradovate_cash_history.csv")
        reason = ti.not_trades_reason(t)
        self.assertIn("cash history", reason.lower())
        self.assertIn("fills", reason.lower(), "it names the report to download instead")

    def test_other_files_are_not_mistaken_for_cash_history(self):
        for name in self.SAMPLE_FORMATS:
            if name == "tradovate_cash_history.csv":
                continue
            with self.subTest(name):
                self.assertEqual(ti.not_trades_reason(ti.read_table(SAMPLES / name)), "")

    def test_an_unknown_format_name_is_refused(self):
        with self.assertRaises(ti.CsvError):
            ti.parse(ti.read_table(SAMPLES / "deepcharts.csv"), "ninjatrader")


# ================================================================================================================
# 6. every sample file -> the trades in make_samples.EXPECTED
# ================================================================================================================

class SampleFiles(unittest.TestCase):
    maxDiff = None

    def check(self, name: str, data: bytes, text: str):
        """`data` is the file's bytes, `text` the same content as text (to find the malformed lines in)."""
        spec = SPECS[name]
        t = ti.read_table(data)
        if spec["fmt"] == "generic":
            self.assertIsNone(ti.detect_format(t))
        else:
            self.assertEqual(ti.detect_format(t), spec["fmt"])
        pv = ti.preview(t, spec["fmt"], pc_offset=PC_OFFSET, mapping=mapping_for(name, t))

        closed = [c for c in pv.candidates if c.status != ti.OPEN]
        self.assertEqual(sorted(cand_tuple(c) for c in closed),
                         expected_rows(spec["accounts"], spec["roots_only"]))
        self.assertTrue(all(c.status == ti.NEW and c.include for c in closed), "no journal to compare with: all new")

        still_open = pv.still_open
        self.assertEqual(len(still_open), spec["open"])
        for c in still_open:   # the MGCG7 buy at 2026-12-04 01:00 UTC = 12:00 in Sydney, never closed
            self.assertEqual((c.account, c.symbol, c.root, c.direction, c.contracts, c.entry_price, c.trade_date,
                              c.trade_time), (A1, "MGCG7", "MGC", "long", 1.0, 3680.0, "2026-12-04", "12:00"))
            self.assertEqual(c.exits, [])
            self.assertFalse(c.include, "an open position can't be imported")
            self.assertTrue(c.reason)

        problems = pv.parsed.problems
        want_lines = sorted(line_of(text, marker) for marker, _words in spec["bad"])
        self.assertEqual([p.line for p in problems], want_lines)
        for marker, words in spec["bad"]:
            p = next(p for p in problems if p.line == line_of(text, marker))
            self.assertTrue(any(w in p.reason.lower() for w in words), f"{p.reason!r} should mention one of {words}")
            self.assertIn(marker, p.text, "the row itself is shown beside the reason")
        self.assertEqual(pv.parsed.skipped, spec["skipped"])
        return pv

    def test_samples_as_written(self):
        for name in SPECS:
            with self.subTest(name):
                data = (SAMPLES / name).read_bytes()
                self.check(name, data, data.decode("utf-8-sig"))

    def test_samples_read_from_their_path(self):
        for name, spec in SPECS.items():
            with self.subTest(name):
                t = ti.read_table(SAMPLES / name)
                pv = ti.preview(t, spec["fmt"], pc_offset=PC_OFFSET, mapping=mapping_for(name, t))
                self.assertEqual(sorted(cand_tuple(c) for c in pv.candidates if c.status != ti.OPEN),
                                 expected_rows(spec["accounts"], spec["roots_only"]))
                self.assertEqual(t.name, name)

    def test_what_the_files_look_like(self):
        """The samples are laid out like the real exports: check the reader saw them that way."""
        for name, delim, bom in (("tradovate_fills.csv", ",", False), ("tradovate_orders.csv", ",", False),
                                 ("tradovate_performance.csv", ",", False),
                                 ("tradovate_position_history.csv", ",", False), ("deepcharts.csv", ";", False),
                                 ("generic_trades.csv", ",", True), ("generic_fills_semicolon.csv", ";", False)):
            with self.subTest(name):
                t = ti.read_table(SAMPLES / name)
                self.assertEqual((t.delimiter, t.bom), (delim, bom))
        self.assertEqual(len(ti.read_table(SAMPLES / "tradovate_fills.csv").headers), 25)
        self.assertEqual(len(ti.read_table(SAMPLES / "tradovate_orders.csv").headers), 32)
        self.assertEqual(len(ti.read_table(SAMPLES / "tradovate_performance.csv").headers), 13)
        self.assertEqual(len(ti.read_table(SAMPLES / "tradovate_position_history.csv").headers), 26)
        self.assertEqual(len(ti.read_table(SAMPLES / "deepcharts.csv").headers), 7)

    def test_samples_in_other_encodings_and_line_endings(self):
        for name in SPECS:
            text = sample_text(name)
            unix = text.replace("\r\n", "\n")
            for label, variant, data in (
                    ("utf-16 with BOM", text, text.encode("utf-16")),
                    ("utf-16 big endian", text, b"\xfe\xff" + text.encode("utf-16-be")),
                    ("utf-8 with BOM", text, b"\xef\xbb\xbf" + text.encode("utf-8")),
                    ("LF line ends", unix, unix.encode("utf-8")),
                    ("CRLF line ends", unix.replace("\n", "\r\n"), unix.replace("\n", "\r\n").encode("utf-8")),
                    ("CR line ends", unix.replace("\n", "\r"), unix.replace("\n", "\r").encode("utf-8"))):
                with self.subTest(name=name, variant=label):
                    self.check(name, data, variant)

    def rewritten(self, name: str, change, delimiter: str | None = None) -> str:
        """The sample written again with `change` applied to every full row (the header too)."""
        delim = SPECS[name]["delim"]
        rows = list(csv.reader(io.StringIO(sample_text(name).replace("\r\n", "\n")), delimiter=delim))
        width = len(rows[0])
        out = io.StringIO()
        writer = csv.writer(out, delimiter=delimiter or delim, lineterminator="\r\n")
        for i, row in enumerate(rows):
            writer.writerow(change(i, row) if len(row) == width else row)
        return out.getvalue()

    def test_samples_with_the_columns_in_another_order(self):
        """Columns are found by their header, never by their position."""
        for name in SPECS:
            with self.subTest(name=name, order="reversed"):
                text = self.rewritten(name, lambda i, row: row[::-1])
                self.check(name, text.encode("utf-8"), text)
            with self.subTest(name=name, order="rotated"):
                text = self.rewritten(name, lambda i, row: row[3:] + row[:3])
                self.check(name, text.encode("utf-8"), text)

    def test_samples_with_headers_in_capitals(self):
        for name in SPECS:
            with self.subTest(name):
                text = self.rewritten(name, lambda i, row: [c.upper() for c in row] if i == 0 else row)
                self.check(name, text.encode("utf-8"), text)

    def test_samples_saved_as_tab_separated_unicode_text(self):
        for name in SPECS:
            with self.subTest(name):
                text = self.rewritten(name, lambda i, row: row, delimiter="\t")
                self.assertEqual(ti.read_table(text.encode("utf-16")).delimiter, "\t")
                self.check(name, text.encode("utf-16"), text)

    def test_every_fill_remembers_the_line_it_came_from(self):
        for name, fmt in (("tradovate_fills.csv", "tradovate_fills"), ("tradovate_orders.csv", "tradovate_orders")):
            with self.subTest(name):
                lines = physical_lines(sample_text(name))
                parsed = ti.parse(ti.read_table(SAMPLES / name), fmt, pc_offset=PC_OFFSET)
                self.assertEqual(len(parsed.fills), 22)
                for f in parsed.fills:
                    number = f.key.rsplit(":", 1)[1]     # the fill number (Fills) or the order number (Orders)
                    self.assertTrue(number.isdigit(), f.key)
                    self.assertIn(number, lines[f.line - 1])
                    self.assertIn(f.symbol, lines[f.line - 1])
        with self.subTest("generic_fills_semicolon.csv"):
            lines = physical_lines(sample_text("generic_fills_semicolon.csv"))
            parsed = ti.parse(ti.read_table(SAMPLES / "generic_fills_semicolon.csv"), "generic", mapping=FILLS_MAPPING)
            self.assertEqual(len(parsed.fills), 22)
            for f in parsed.fills:
                self.assertTrue(f.order_id.isdigit())
                self.assertTrue(lines[f.line - 1].endswith(";" + f.order_id))

    def test_every_trade_remembers_its_lines(self):
        # one finished trade per row: the row holds that trade's entry time, written day first
        lines = physical_lines(sample_text("generic_trades.csv"))
        t = ti.read_table(SAMPLES / "generic_trades.csv")
        pv = ti.preview(t, "generic", mapping=ti.guess_mapping(t))
        self.assertEqual(len(pv.candidates), 9)
        for c in pv.candidates:
            self.assertEqual(len(c.lines), 1)
            year, month, day = c.trade_date.split("-")
            self.assertIn(f",{day}/{month}/{year} {c.trade_time}:", lines[c.lines[0] - 1])
            self.assertIn(f"{c.account},{c.symbol},", lines[c.lines[0] - 1])

    def test_the_zone_shown_for_each_sample(self):
        want = {"tradovate_fills.csv": ("UTC", True), "tradovate_orders.csv": ("UTC+11:00", False),
                "tradovate_performance.csv": ("UTC+11:00", False),
                "tradovate_position_history.csv": ("UTC+11:00", False),
                "deepcharts.csv": ("Sydney time", False), "generic_trades.csv": ("Sydney time", False),
                "generic_fills_semicolon.csv": ("Sydney time", False)}
        for name, (label, fixed) in want.items():
            with self.subTest(name):
                t = ti.read_table(SAMPLES / name)
                parsed = ti.parse(t, SPECS[name]["fmt"], pc_offset=PC_OFFSET, mapping=mapping_for(name, t))
                self.assertEqual(parsed.zone.label, label)
                self.assertEqual(parsed.zone_fixed, fixed)
                self.assertTrue(parsed.zone.why, "the preview says how the journal knows")

    def test_the_first_two_days_file_holds_the_first_four_trades(self):
        t = ti.read_table(SAMPLES / "tradovate_fills_first_two_days.csv")
        pv = ti.preview(t, "tradovate_fills", pc_offset=PC_OFFSET)
        self.assertEqual(pv.parsed.problems, [])
        self.assertEqual(sorted(cand_tuple(c) for c in pv.candidates),
                         expected_rows(True, False, only=("T1", "T9", "T2", "T3")))
        self.assertEqual(len(pv.candidates), 4)
        self.assertEqual({c.account for c in pv.candidates}, {A1, A2})

    def test_the_inactive_fill_and_the_cancelled_order_are_left_out_quietly(self):
        fills = ti.parse(ti.read_table(SAMPLES / "tradovate_fills.csv"), "tradovate_fills", pc_offset=PC_OFFSET)
        self.assertNotIn("csv:tradovate:fill:700000009999", {f.key for f in fills.fills})
        self.assertFalse(any("700000009999" in p.text for p in fills.problems), "inactive is not a problem row")
        orders = ti.parse(ti.read_table(SAMPLES / "tradovate_orders.csv"), "tradovate_orders", pc_offset=PC_OFFSET)
        self.assertNotIn("csv:tradovate:order:700000000050", {f.key for f in orders.fills})
        self.assertFalse(any("700000000050" in p.text for p in orders.problems), "cancelled is not a problem row")

    def test_the_malformed_rows_add_no_fills(self):
        for name, spec in SPECS.items():
            with self.subTest(name):
                t = ti.read_table(SAMPLES / name)
                parsed = ti.parse(t, spec["fmt"], pc_offset=PC_OFFSET, mapping=mapping_for(name, t))
                bad = {p.line for p in parsed.problems}
                self.assertEqual(len(bad), len(spec["bad"]))
                self.assertEqual({f.line for f in parsed.fills} & bad, set())

    # ---- the Generic CSV mapping ---------------------------------------------------------------------------------

    def test_generic_trades_columns_are_guessed_from_their_names(self):
        t = ti.read_table(SAMPLES / "generic_trades.csv")
        m = ti.guess_mapping(t)
        self.assertEqual(m["kind"], ti.KIND_TRADES)
        self.assertEqual(m["cols"], {"account": "Account", "symbol": "Instrument", "side": "Direction", "qty": "Size",
                                     "date": "Opened", "exit_date": "Closed", "entry_price": "Entry Price",
                                     "exit_price": "Exit Price", "pnl": "Net P/L"})
        self.assertEqual(ti.missing_fields(m), [])

    def test_generic_trades_read_month_first_when_the_mapping_says_so(self):
        t = ti.read_table(SAMPLES / "generic_trades.csv")
        pv = ti.preview(t, "generic", mapping=dict(ti.guess_mapping(t), day_first=False))
        # "01/12/2026 01:35:10" is then 12 January, "04/12/2026 ..." 12 April
        self.assertEqual({c.trade_date for c in pv.candidates}, {"2026-01-12", "2026-02-12", "2026-04-12"})
        first = min(pv.candidates, key=lambda c: (c.entry_at, c.account))
        self.assertEqual((first.trade_date, first.trade_time, first.exit_time), ("2026-01-12", "01:35", "01:52"))

    def test_generic_trades_keep_the_money_as_the_file_states_it(self):
        t = ti.read_table(SAMPLES / "generic_trades.csv")
        rows = {r.line: r for r in t.rows}
        self.assertEqual(rows[2].cells["entry price"], "25,600.0000")      # quoted, with a thousands comma
        self.assertEqual(rows[2].cells["net p/l"], "$122.00")
        self.assertEqual(rows[4].cells["net p/l"], "($126.00)")
        pv = ti.preview(t, "generic", mapping=ti.guess_mapping(t))
        self.assertTrue(all(c.file_pnl is not None for c in pv.candidates))

    def test_german_headers_need_the_mapping_step(self):
        t = ti.read_table(SAMPLES / "generic_fills_semicolon.csv")
        guess = ti.guess_mapping(t)
        self.assertNotEqual(ti.missing_fields(guess), [], "the journal can't know what Menge and Kurs are")
        with self.assertRaises(ti.CsvError) as ctx:
            ti.parse(t, "generic", mapping=guess)
        self.assertGreater(len(str(ctx.exception)), 15)
        self.assertEqual(ti.missing_fields(FILLS_MAPPING), [])

    def test_bank_statement_can_not_be_read_as_trades_without_a_mapping(self):
        t = ti.read_table(SAMPLES / "wrong_format_bank_statement.csv")
        guess = ti.guess_mapping(t)
        self.assertNotEqual(ti.missing_fields(guess), [])
        with self.assertRaises(ti.CsvError):
            ti.preview(t, "generic", mapping=guess)


# ================================================================================================================
# 7. DeepCharts rows
# ================================================================================================================

DEEP_HEAD = "Symbol;Quantity;Entry DT;Entry Price;Exit DT;Exit Price;ProfitLoss\n"


def deepcharts(rows: list[str]):
    t = table(DEEP_HEAD + "".join(r + "\n" for r in rows))
    assert ti.detect_format(t) == "deepcharts"
    return ti.preview(t, "deepcharts")


class DeepChartsRows(unittest.TestCase):
    maxDiff = None

    def test_signed_quantity_gives_the_direction(self):
        pv = deepcharts(["MNQ;2;2026-12-01 01:35:10;25600;2026-12-01 01:52:40.411;25630.5;122",
                         "MGC;-3;2026-12-01 10:05:00;3650;2026-12-01 10:20:30.685;3654.2;-126"])
        self.assertEqual(pv.parsed.problems, [])
        self.assertEqual([cand_tuple(c) for c in pv.candidates],
                         [("", "MNQ", "MNQ", "long", 2.0, 25600.0, 25630.5, 122.0, "2026-12-01", "01:35", "01:52"),
                          ("", "MGC", "MGC", "short", 3.0, 3650.0, 3654.2, -126.0, "2026-12-01", "10:05", "10:20")])

    def test_times_are_taken_as_sydney_wall_clock_unless_another_zone_is_chosen(self):
        rows = DEEP_HEAD + "MNQ;2;2026-11-30 08:35:10;25600;2026-11-30 08:52:40.411;25630.5;122\n"
        pv = ti.preview(table(rows), "deepcharts")
        self.assertEqual(times(pv), [("2026-11-30", "08:35", "08:52")])
        pv = ti.preview(table(rows), "deepcharts", zone=CHICAGO)
        self.assertEqual(times(pv), [("2026-12-01", "01:35", "01:52")])

    def test_decimal_commas(self):
        """A PC with a comma-decimal locale (the delimiter is a semicolon either way)."""
        pv = deepcharts(["MNQ;2;2026-12-01 01:35:10;25600,25;2026-12-01 01:52:40.411;25630,75;122",   # 30.5 x 2 x $2
                         "MGC;-3;2026-12-01 10:05:00;3650;2026-12-01 10:20:30.685;3654,2;-126",       # -4.2 x 3 x $10
                         "MNQ;1;2026-12-02 01:31:02;25700,25;2026-12-02 01:40:00.000;25712;23,5"])    # 11.75 x 1 x $2
        self.assertEqual(pv.parsed.problems, [])
        self.assertEqual([cand_tuple(c) for c in pv.candidates],
                         [("", "MNQ", "MNQ", "long", 2.0, 25600.25, 25630.75, 122.0, "2026-12-01", "01:35", "01:52"),
                          ("", "MGC", "MGC", "short", 3.0, 3650.0, 3654.2, -126.0, "2026-12-01", "10:05", "10:20"),
                          ("", "MNQ", "MNQ", "long", 1.0, 25700.25, 25712.0, 23.5, "2026-12-02", "01:31", "01:40")])

    def test_in_and_out_in_the_same_second_keeps_its_direction(self):
        """The entry has no milliseconds and the exit does: an exit in the same second is still the exit."""
        pv = deepcharts(["MNQ;1;2026-12-01 01:35:10;25600;2026-12-01 01:35:10.900;25601;2",
                         "MGC;-1;2026-12-01 10:05:00;3650;2026-12-01 10:05:00.250;3649;10"])
        self.assertEqual(pv.parsed.problems, [])
        self.assertEqual([(c.symbol, c.direction, c.entry_price, c.exit_price, c.pnl) for c in pv.candidates],
                         [("MNQ", "long", 25600.0, 25601.0, 2.0), ("MGC", "short", 3650.0, 3649.0, 10.0)])

    def test_unreadable_rows_say_which_line_and_why(self):
        pv = deepcharts(["MNQ;two;2026-12-01 01:35:10;25600;2026-12-01 01:52:40.411;25630.5;122",     # line 2
                         "MNQ;2;not a time;25600;2026-12-01 01:52:40.411;25630.5;122",                # line 3
                         "MNQ;2;2026-12-01 01:35:10;25600;2026-12-41 01:52:40.411;25630.5;122",       # line 4
                         "MNQ;2;2026-12-01 01:35:10;;2026-12-01 01:52:40.411;25630.5;122",            # line 5
                         "MNQ;2;2026-12-01 01:35:10;25600;2026-12-01 01:52:40.411;abc;122",           # line 6
                         ";2;2026-12-01 01:35:10;25600;2026-12-01 01:52:40.411;25630.5;122",          # line 7
                         "MNQ;0;2026-12-01 01:35:10;25600;2026-12-01 01:52:40.411;25630.5;122",       # line 8
                         "MNQ;2;2026-12-01 02:35:10;25600;2026-12-01 02:52:40.411;25630.5;122"])      # line 9: fine
        got = {p.line: p.reason.lower() for p in pv.parsed.problems}
        self.assertEqual(sorted(got), [2, 3, 4, 5, 6, 7, 8])
        for line, word in ((2, "quantity"), (3, "time"), (4, "time"), (5, "price"), (6, "price"), (7, "symbol"),
                           (8, "quantity")):
            with self.subTest(line=line):
                self.assertIn(word, got[line])
        self.assertIn("entry", got[3])
        self.assertIn("exit", got[4])
        self.assertIn("entry", got[5])
        self.assertIn("exit", got[6])
        self.assertEqual(times(pv), [("2026-12-01", "02:35", "02:52")])

    def test_an_exit_before_its_entry_is_flagged_not_turned_into_the_opposite_trade(self):
        """FIXED BUG (was trade_import.py:691-727, _parse_deepcharts): a row whose Exit DT is earlier than its Entry DT is not
        checked (the Generic parser reports "the exit is before the entry"). The two fills are then put in time
        order, so this long from 25600 to 25630.5 is offered as a SHORT from 25630.5 to 25600."""
        pv = deepcharts(["MNQ;2;2026-12-01 01:40:00;25600;2026-12-01 01:35:00.000;25630.5;122"])
        self.assertEqual([p.line for p in pv.parsed.problems], [2])
        self.assertEqual(pv.candidates, [])


# ================================================================================================================
# 8. what the review round changed
# ================================================================================================================

class ReadTableAfterReview(unittest.TestCase):
    maxDiff = None

    def test_a_csv_error_is_refused_in_words(self):
        """A cell longer than the csv module's limit (131,072 characters) makes csv.reader raise _csv.Error: the user
        must get a CsvError that says which line, never a traceback."""
        with self.assertRaises(ti.CsvError) as caught:
            ti.read_table(b"A,B\n1,2\n" + b"x" * 200_000 + b",2\n")
        self.assertIn("line 3", str(caught.exception))

    def test_only_cr_and_lf_end_a_line(self):
        """U+2028, U+2029, U+0085, vertical tab, form feed and the file / group / record separators can sit inside a
        cell; str.splitlines() cuts at every one of them."""
        for ch in "  \x85\x0b\x0c\x1c\x1d\x1e":
            with self.subTest(character=f"U+{ord(ch):04X}"):
                t = table(f"Comment,Qty\nfirst part{ch}second part,2\n3,4\n")
                self.assertEqual(t.problems, [])
                self.assertEqual([(r.line, r.cells["qty"]) for r in t.rows], [(2, "2"), (3, "4")])
                self.assertEqual(t.rows[0].cells["comment"], f"first part{ch}second part")

    def test_title_lines_above_the_header_are_skipped(self):
        body = "Symbol,Qty,Price\nMNQZ6,2,25600.25\nMGCG7,1,3650.0\n"
        cells = [{"symbol": "MNQZ6", "qty": "2", "price": "25600.25"}, {"symbol": "MGCG7", "qty": "1", "price": "3650.0"}]
        for label, top, first_row_line in (
                ("a title and a blank line", "Trade History Report\n\n", 4),
                ("a title padded with separators", "Account 12345 - Trades,,,,,,\n", 3),
                ("a title with a comma in it", "Trades, October 2026\n", 3),
                ("two title lines", "Trade History Report\nGenerated 2026-12-05 by SomeBroker\n", 4)):
            with self.subTest(label):
                t = table(top + body)
                self.assertEqual(t.headers, ["Symbol", "Qty", "Price"])
                self.assertEqual(t.problems, [], "a title line is not a row that couldn't be read")
                # line numbers stay those of the file, title lines included
                self.assertEqual([(r.line, r.cells) for r in t.rows], [(first_row_line, cells[0]),
                                                                       (first_row_line + 1, cells[1])])

    def test_a_title_line_above_a_semicolon_file(self):
        t = table("Trade History Report\nSymbol;Qty;Price\nMNQZ6;2;25600,25\nMGCG7;1;3650,0\n")
        self.assertEqual((t.headers, t.delimiter), (["Symbol", "Qty", "Price"], ";"))
        self.assertEqual([(r.line, r.cells["price"]) for r in t.rows], [(3, "25600,25"), (4, "3650,0")])

    def test_a_title_above_a_real_export_is_still_that_export(self):
        for name, spec in SPECS.items():
            if spec["fmt"] == "generic":
                continue
            with self.subTest(name):
                plain = ti.read_table(SAMPLES / name)
                titled = table("Exported by a helpful tool\n" + sample_text(name))
                self.assertEqual(titled.headers, plain.headers)
                self.assertEqual(ti.detect_format(titled), spec["fmt"])
                self.assertEqual([(r.line, r.cells) for r in titled.rows], [(r.line + 1, r.cells) for r in plain.rows])
                self.assertEqual([p.line for p in titled.problems], [p.line + 1 for p in plain.problems])

    def test_the_first_line_stays_the_header_unless_a_header_and_a_row_follow(self):
        # one wide row under a narrow header: nothing says line 2 is a header, so it is a malformed row of line 1
        t = table("A,B\n1,2,3\n")
        self.assertEqual(t.headers, ["A", "B"])
        self.assertEqual([(p.line, p.reason) for p in t.problems], [(2, "has 3 columns, the header has 2")])
        # a title and a header with nothing under it: no row of the usual width follows, so nothing is skipped
        with self.assertRaises(ti.CsvError):
            table("Trade History Report\nSymbol,Qty,Price\n")
        # the header is the widest line: short rows under it are never a reason to move the header. Rows that only
        # leave out their empty last cells are rows of it; rows of one cell under three columns are malformed
        t = table("A,B,C\n1,2\n3,4\n5,6\n")
        self.assertEqual(t.headers, ["A", "B", "C"])
        self.assertEqual(([r.line for r in t.rows], t.problems), ([2, 3, 4], []))
        self.assertEqual(t.rows[0].cells, {"a": "1", "b": "2", "c": ""})
        t = table("A,B,C\n1\n3\n5\n")
        self.assertEqual(t.headers, ["A", "B", "C"])
        self.assertEqual([p.line for p in t.problems], [2, 3, 4])

    def test_a_row_of_numbers_is_never_taken_for_the_header(self):
        """FIXED BUG (trade_import.py read_table, "start = next((i for i, w in enumerate(widths[:10]) ..."):
        when every row is one cell wider than the header (a stray extra value on each line), the real header was
        taken for a title and the first row of data became the header: headers ['MNQZ6', '2', '25600.25'], and
        that fill disappeared without a word. A line with a number or a date in it can't be a header, so both rows
        are listed as "has 3 columns, the header has 2"."""
        t = table("Symbol,Qty\nMNQZ6,2,25600.25\nMGCG7,1,3650.0\n")
        self.assertNotIn("25600.25", t.headers)
        self.assertEqual(len(t.rows) + len(t.problems), 2, "both rows of data are still accounted for")
        self.assertEqual(shape(t), (["Symbol", "Qty"], [], [(2, "has 3 columns, the header has 2"),
                                                            (3, "has 3 columns, the header has 2")]))
        # a date gives a row of data away just as a number does
        t = table("Symbol,Side\nMNQZ6,Buy,2026-12-01 10:00:00\nMGCG7,Sell,2026-12-01 10:05:00\n")
        self.assertEqual((t.headers, t.rows, [p.line for p in t.problems]), (["Symbol", "Side"], [], [2, 3]))
        # and a real title line is still skipped when the header under it holds only names
        t = table("Trades 2026\nSymbol,Qty,Price\nMNQZ6,2,25600.25\nMGCG7,1,3650.0\n")
        self.assertEqual((t.headers, [r.line for r in t.rows], t.problems), (["Symbol", "Qty", "Price"], [3, 4], []))

    def test_repeated_header_names_get_a_number(self):
        t = table("Symbol,Side,Qty,Time,Price,Time,Price\n"
                  "MNQZ6,Long,1,2026-12-01 10:00:00,21000,2026-12-01 10:05:00,21010\n")
        self.assertEqual(t.headers, ["Symbol", "Side", "Qty", "Time", "Price", "Time (2)", "Price (2)"])
        self.assertEqual(t.rows[0].cells, {"symbol": "MNQZ6", "side": "Long", "qty": "1", "time": "2026-12-01 10:00:00",
                                           "price": "21000", "time (2)": "2026-12-01 10:05:00", "price (2)": "21010"})
        # whatever their case, and without colliding with a column that is already called "Price (2)"
        self.assertEqual(table("Price,price,PRICE\n1,2,3\n").headers, ["Price", "price (2)", "PRICE (3)"])
        t = table("Price,Price (2),Price\n1,2,3\n")
        self.assertEqual(t.headers, ["Price", "Price (2)", "Price (3)"])
        self.assertEqual(t.rows[0].cells, {"price": "1", "price (2)": "2", "price (3)": "3"})

    def test_the_second_column_of_a_repeated_name_can_be_mapped(self):
        """Review finding 6: entry and exit both under "Time" / "Price". Long 1 MNQ 21000 -> 21010 = 10 points x $2."""
        t = table("Symbol,Side,Qty,Time,Price,Time,Price\n"
                  "MNQZ6,Long,1,2026-12-01 10:00:00,21000,2026-12-01 10:05:00,21010\n")
        mapping = {"kind": ti.KIND_TRADES, "day_first": None, "zone": "",
                   "cols": {"symbol": "Symbol", "side": "Side", "qty": "Qty", "date": "Time", "entry_price": "Price",
                            "exit_date": "Time (2)", "exit_price": "Price (2)"}}
        pv = ti.preview(t, "generic", mapping=mapping)
        self.assertEqual(pv.parsed.problems, [])
        self.assertEqual([(c.direction, c.contracts, c.entry_price, c.exit_price, c.pnl, c.trade_time, c.exit_time)
                          for c in pv.candidates], [("long", 1.0, 21000.0, 21010.0, 20.0, "10:00", "10:05")])


class NumbersAndSidesAfterReview(unittest.TestCase):

    def test_cells_that_could_be_thousands_or_decimals_settle_nothing(self):
        """1.250 and 47,123 are one-and-a-quarter or twelve hundred and fifty, forty-seven or forty-seven thousand:
        only cells with 1, 2 or 4+ digits after the mark say which way the file writes its decimals."""
        for label, text, want in (
                ("only ambiguous cells", "A;B\n1.250;47,123\n", False),
                ("a thousands comma in a semicolon file", "A;B\n47,123;5\n", False),
                ("a clear decimal comma beside a thousands dot", "A;B\n21000,25;1.250\n", True),
                ("thousands dot and decimal comma", "A;B\n21.010,25;21.000\n", True),
                ("a clear decimal dot beside a thousands comma", "A;B\n21000.25;1,250\n", False),
                ("a clear dot and a clear comma: not a comma file", "A;B\n21000.25;21000,25\n", False)):
            with self.subTest(label):
                self.assertIs(ti.uses_decimal_comma(table(text)), want)
        self.assertEqual(ti.parse_number("47,123"), 47123.0)
        self.assertEqual(ti.parse_number("1.250", decimal_comma=True), 1250.0)
        self.assertEqual(ti.parse_number("21.000", decimal_comma=True), 21000.0)
        self.assertEqual(ti.parse_number("21.010,25", decimal_comma=True), 21010.25)

    HEAD = "Symbol;Side;Qty;Entry Price;Exit Price;Entry Time;Exit Time;P/L\n"

    def one(self, row: str) -> ti.Candidate:
        t = table(self.HEAD + row + "\n")
        mapping = ti.guess_mapping(t)
        self.assertEqual(mapping["cols"].get("pnl"), "P/L")
        pv = ti.preview(t, "generic", mapping=mapping)
        self.assertEqual(pv.parsed.problems, [])
        self.assertEqual(len(pv.candidates), 1)
        return pv.candidates[0]

    def test_a_thousands_dot_does_not_switch_off_the_decimal_comma(self):
        """Review finding 3, E1: long 1 MNQ 21000,25 -> 21625,25 is 625 points x $2 = $1,250, written "1.250"."""
        c = self.one("MNQZ6;Long;1;21000,25;21625,25;2026-12-01 10:00:00;2026-12-01 10:05:00;1.250")
        self.assertEqual((c.entry_price, c.exit_price, c.file_pnl, c.price_pnl), (21000.25, 21625.25, 1250.0, 1250.0))

    def test_a_whole_number_price_with_a_thousands_dot(self):
        """E2: "21.000" beside "21.010,25" is twenty-one thousand. 10.25 points x $2 = $20.50."""
        c = self.one("MNQZ6;Long;1;21.000;21.010,25;2026-12-01 10:00:00;2026-12-01 10:05:00;20,50")
        self.assertEqual((c.entry_price, c.exit_price, c.file_pnl, c.price_pnl), (21000.0, 21010.25, 20.5, 20.5))

    def test_a_thousands_comma_in_a_semicolon_file_is_not_a_decimal(self):
        """E4: US numbers without decimals. Long 10 NQ 21000 -> 21235 is 235 points x $20 x 10 = $47,000."""
        c = self.one("NQZ6;Long;10;21000;21235;2026-12-01 10:00:00;2026-12-01 10:05:00;47,000")
        self.assertEqual((c.file_pnl, c.price_pnl), (47000.0, 47000.0))

    def test_closing_words_turn_the_side_around(self):
        for text, want in (("Buy", "buy"), ("Sell", "sell"), ("Long", "buy"), ("Short", "sell"), (" Buy", "buy"),
                           ("B", "buy"), ("S", "sell"), ("Sell Short", "sell"), ("Buy Long", "buy"),
                           ("Open Long", "buy"), ("Open Short", "sell"), ("Buy to open", "buy"),
                           ("Sell to open", "sell"), ("Buy to close", "buy"), ("Sell to close", "sell"),
                           ("Close Long", "sell"), ("close long", "sell"), ("CLOSE_LONG", "sell"),
                           ("Exit Long", "sell"), ("Sell to close long", "sell"), ("Closing long", "sell"),
                           ("Close Short", "buy"), ("Exit Short", "buy"), ("Cover", "buy"), ("Cover Short", "buy"),
                           ("Short Cover", "buy"), ("Buy to cover", "buy"), ("close-short", "buy"),
                           ("Buy/Sell", None), ("Long/Short", None), ("buy sell", None), ("Bought and sold", None),
                           ("", None), ("Hold", None), ("Close", None)):
            with self.subTest(text):
                self.assertEqual(ti.parse_side(text), want)

    def test_open_and_close_words_in_a_fills_file(self):
        """Review finding 9: a long 21000 -> 21010 (10 points x $2 = $20), then a short 21020 -> 21000 ($40)."""
        t = table("Symbol,Side,Qty,Price,Time\n"
                  "MNQZ6,Open Long,1,21000,2026-12-01 10:00:00\n"
                  "MNQZ6,Close Long,1,21010,2026-12-01 10:05:00\n"
                  "MNQZ6,Open Short,1,21020,2026-12-01 10:10:00\n"
                  "MNQZ6,Close Short,1,21000,2026-12-01 10:15:00\n")
        mapping = ti.guess_mapping(t)
        self.assertEqual(mapping["kind"], ti.KIND_FILLS)
        pv = ti.preview(t, "generic", mapping=mapping)
        self.assertEqual(pv.parsed.problems, [])
        self.assertEqual([(c.direction, c.contracts, c.entry_price, c.exit_price, c.pnl, c.status)
                          for c in pv.candidates],
                         [("long", 1.0, 21000.0, 21010.0, 20.0, ti.NEW), ("short", 1.0, 21020.0, 21000.0, 40.0, ti.NEW)])


class DatesAfterReview(unittest.TestCase):

    def test_years_that_are_placeholders_are_not_dates(self):
        for text in ("0001-01-01 00:00:00", "9999-12-31 23:59:59", "1989-12-31 10:00:00",
                     "2101-01-01 10:00:00", "1900-01-01", "31 Dec 1989", "January 1, 2101 10:00", "18991230"):
            with self.subTest(text):
                self.assertIsNone(ti.parse_datetime(text))
        self.assertEqual(stamp("1990-01-01 00:00:00"), (D("1990-01-01 00:00:00"), None, True, True))
        self.assertEqual(stamp("2100-12-31 23:59:59"), (D("2100-12-31 23:59:59"), None, True, True))

    def test_the_dotnet_empty_date_is_not_the_first_of_january_2001(self):
        """FIXED BUG (trade_import.py parse_datetime, the _DMY branch): "01/01/0001 00:00:00" is what .NET programs
        write for "no date". Its four-digit year 0001 was read as the two-digit year 01, so the cell became
        1 January 2001, inside the allowed years, and the row was imported with that date instead of being
        flagged. Only a year written with two digits gets 2000 added."""
        for text in ("01/01/0001 00:00:00", "1/1/0001", "01-Jan-0001", "01.01.0099", "1 Jan 0026 10:00"):
            with self.subTest(text):
                self.assertIsNone(ti.parse_datetime(text))
        # a year written with two digits still is this century's
        self.assertEqual(stamp("01/01/01 00:00:00"), (datetime(2001, 1, 1), None, True, True))
        self.assertEqual(stamp("01-Jan-01"), (datetime(2001, 1, 1), None, False, False))

    def test_epoch_numbers_outside_those_years_are_not_dates_either(self):
        """FIXED BUG (trade_import.py parse_datetime, the "seconds / milliseconds since 1970" branch): it returned
        before the 1990-2100 check, so a 10- or 13-digit number far outside it was still a date (the year 2286,
        or 1970) and the row was given that date instead of being flagged."""
        # 4133980800 = 2101-01-01 00:00 UTC; 9999999999 is the year 2286 and so is 9999999999999 ms
        for text in ("4133980800", "9999999999", "9999999999999", "0000000001", "0000000000001", "4133980800000"):
            with self.subTest(text):
                self.assertIsNone(ti.parse_datetime(text))
        # the last second of 2100 and the first of 1990 are still dates
        self.assertEqual(stamp("4133980799"), (datetime(2100, 12, 31, 23, 59, 59), 0, True, True))
        self.assertEqual(stamp("4133980799999"), (datetime(2100, 12, 31, 23, 59, 59), 0, True, True))
        self.assertEqual(stamp("0631152000"), (datetime(1990, 1, 1), 0, True, True))
        self.assertIsNone(ti.parse_datetime("0631151999"))

    def test_no_utc_offset_is_further_than_14_hours(self):
        self.assertEqual(ti.parse_clock("10:00:00+14:00"), (10, 0, 0, 840, True))
        self.assertEqual(ti.parse_clock("10:00:00-12:00"), (10, 0, 0, -720, True))
        self.assertEqual(ti.parse_clock("10:00:00+05:45"), (10, 0, 0, 345, True))
        for text in ("10:00:00+15:00", "10:00:00-15:00", "10:00:00+25:00", "10:00:00+99", "10:00:00+11:60",
                     "10:00:00-23:59"):
            with self.subTest(text):
                self.assertIsNone(ti.parse_clock(text))
                self.assertIsNone(ti.parse_datetime("2026-12-01T" + text))

    def test_fourteen_and_a_half_hours_is_beyond_14_too(self):
        """FIXED BUG (trade_import.py parse_clock): only the hour was compared with 14, so +14:30 and -14:59 still
        passed although no place on earth is further than 14 hours from UTC."""
        for text in ("10:00:00+14:30", "10:00:00-14:59", "10:00:00+1459", "10:00:00+14:01", "10:00:00-1401"):
            with self.subTest(text):
                self.assertIsNone(ti.parse_clock(text))
                self.assertIsNone(ti.parse_datetime("2026-12-01T" + text))
        self.assertEqual(ti.parse_clock("10:00:00+1400"), (10, 0, 0, 840, True))
        self.assertEqual(ti.parse_clock("10:00:00-14:00"), (10, 0, 0, -840, True))
        self.assertEqual(ti.parse_clock("10:00:00+13:59"), (10, 0, 0, 839, True))


def day_month_notes(pv) -> list[str]:
    return [n for n in pv.parsed.notes if "day/month/year" in n or "month/day/year" in n]


class GenericAfterReview(unittest.TestCase):
    """Review findings 4-11: the Generic CSV cases that imported wrongly, each with the right answer worked out
    by hand. MNQ is $2 a point, MGC $10 (config.CONTRACT_SPECS)."""
    maxDiff = None

    ROW = "MNQZ6,Long,1,21000,21010,{},{}"

    def test_tradingviews_own_list_of_orders(self):
        t = table("Symbol,Side,Type,Qty,Limit Price,Stop Price,Fill Price,Status,Placing Time,Closing Time,Order ID\n"
                  "CME_MINI:MNQZ2026,Sell,Stop Loss,2,,25580,,Cancelled,2026-12-03 09:31:05,2026-12-03 09:45:10,3\n"
                  "CME_MINI:MNQZ2026,Sell,Take Profit,2,25610,,25610,Filled,2026-12-03 09:31:05,2026-12-03 09:45:10,2\n"
                  "CME_MINI:MNQZ2026,Buy,Market,2,,,25600,Filled,2026-12-03 09:31:05,2026-12-03 09:31:05,1\n")
        pv = ti.preview(t, "generic", mapping=ti.guess_mapping(t))
        self.assertEqual((times(pv), pv.candidates[0].status, pv.candidates[0].pnl, pv.parsed.skipped),
                         ([("2026-12-03", "09:31", "09:45")], ti.NEW, 40.0, 1))

    # ---- which way round day and month are (finding 8) ------------------------------------------------------

    def test_the_day_month_note_shows_whenever_the_file_does_not_settle_it(self):
        t = table(GENERIC_HEAD + self.ROW.format("12/02/2026 9:31:05 AM", "12/02/2026 9:40:00 AM") + "\n")
        guessed = ti.guess_mapping(t)
        self.assertIsNone(guessed["day_first"])
        for chosen, words, day in ((True, "day/month/year", "2026-02-12"), (False, "month/day/year", "2026-12-02"),
                                   (None, "day/month/year", "2026-02-12")):
            with self.subTest(day_first=chosen):
                pv = ti.preview(t, "generic", mapping=dict(guessed, day_first=chosen))
                self.assertEqual(times(pv), [(day, "09:31", "09:40")])
                notes = day_month_notes(pv)
                self.assertEqual(len(notes), 1, "said once, whoever chose the order")
                self.assertIn(words, notes[0])
                self.assertIn("check a date you know", notes[0])

    def test_no_day_month_note_when_the_file_settles_it_or_has_no_such_dates(self):
        settled = [self.ROW.format("12/02/2026 9:31:05", "12/02/2026 9:40:00"),
                   self.ROW.format("25/02/2026 9:31:05", "25/02/2026 9:40:00")]      # a 25 can only be a day
        t = table(GENERIC_HEAD + "".join(r + "\n" for r in settled))
        for chosen in (True, False, None):
            with self.subTest(day_first=chosen):
                pv = ti.preview(t, "generic", mapping=dict(ti.guess_mapping(t), day_first=chosen))
                self.assertEqual(day_month_notes(pv), [])
                self.assertEqual(sorted(times(pv)), [("2026-02-12", "09:31", "09:40"), ("2026-02-25", "09:31", "09:40")])
        pv = generic([self.ROW.format("2026-02-12 09:31:05", "2026-02-12 09:40:00")])
        self.assertEqual(day_month_notes(pv), [])
        pv = generic([self.ROW.format("12 Feb 2026 09:31:05", "12 Feb 2026 09:40:00")])
        self.assertEqual(day_month_notes(pv), [])

    def test_the_sample_with_unsettled_dates_carries_the_note(self):
        # generic_trades.csv: every date is 1 to 4 December written 01/12/2026: read day first, and it says so
        t = ti.read_table(SAMPLES / "generic_trades.csv")
        pv = ti.preview(t, "generic", mapping=ti.guess_mapping(t))
        self.assertEqual(len(day_month_notes(pv)), 1)
        self.assertIn("day/month/year", day_month_notes(pv)[0])
        t = ti.read_table(SAMPLES / "generic_fills_semicolon.csv")      # 01.12.2026 as well
        self.assertEqual(len(day_month_notes(ti.preview(t, "generic", mapping=FILLS_MAPPING))), 1)

    def test_a_file_with_dates_both_ways_round_is_refused(self):
        """FIXED BUG (trade_import.py _parse_generic): with a 25/04/2026 and a 04/26/2026 in one file, nothing
        settled which way round 03/04/2026 was, and yet every row was read: the clear ones each their own way and
        the rest day first. A file like that can't be read reliably, so it is refused, with one date of each kind."""
        rows = [self.ROW.format("03/04/2026 10:00:00", "03/04/2026 10:05:00"),
                self.ROW.format("25/04/2026 10:00:00", "25/04/2026 10:05:00"),
                self.ROW.format("04/26/2026 10:00:00", "04/26/2026 10:05:00"),
                self.ROW.format("04/27/2026 10:00:00", "28/04/2026 10:05:00")]
        t = table(GENERIC_HEAD + "".join(r + "\n" for r in rows))
        for chosen in (True, False, None):
            with self.subTest(day_first=chosen):
                with self.assertRaises(ti.CsvError) as caught:
                    ti.preview(t, "generic", mapping=dict(ti.guess_mapping(t), day_first=chosen))
                self.assertEqual(str(caught.exception),
                                 "This file mixes day/month/year and month/day/year dates, so its dates can’t be read "
                                 "reliably: row 3 has “25/04/2026 10:00:00” (day first) and row 4 has "
                                 "“04/26/2026 10:00:00” (month first). Export it again with every date written the "
                                 "same way.")
        self.assertIsNone(ti.guess_mapping(t)["day_first"], "the mapping step still opens, with nothing settled")

    def test_the_two_ways_round_can_be_in_different_columns_or_shapes(self):
        for label, rows, day_row, month_row in (
                ("entry one way, exit the other",
                 [self.ROW.format("25/04/2026 10:00:00", "04/25/2026 10:05:00")], 2, 2),
                ("month first comes first",
                 [self.ROW.format("04/26/2026 10:00:00", "04/26/2026 10:05:00"),
                  self.ROW.format("2026-04-27 10:00:00", "2026-04-27 10:05:00"),
                  self.ROW.format("27.04.2026 10:00:00", "27.04.2026 10:05:00")], 4, 2),
                ("two-digit years", [self.ROW.format("25/04/26", "25/04/26"), self.ROW.format("4/26/26", "4/26/26")],
                 2, 3)):
            with self.subTest(label):
                with self.assertRaises(ti.CsvError) as caught:
                    generic(rows)
                message = str(caught.exception)
                self.assertIn("mixes day/month/year and month/day/year dates", message)
                self.assertRegex(message, rf"row {day_row} has “[^”]+” \(day first\)")
                self.assertRegex(message, rf"row {month_row} has “[^”]+” \(month first\)")

    def test_a_file_of_fills_with_dates_both_ways_round_is_refused_too(self):
        t = table("Symbol,Side,Qty,Price,Date,Time\n"
                  "MNQZ6,Buy,1,21000,25/04/2026,10:00:00\n"
                  "MNQZ6,Sell,1,21010,04/26/2026,10:05:00\n")
        mapping = {"kind": ti.KIND_FILLS, "day_first": None, "zone": "",
                   "cols": {"symbol": "Symbol", "side": "Side", "qty": "Qty", "price": "Price", "date": "Date",
                            "time": "Time"}}
        with self.assertRaises(ti.CsvError) as caught:
            ti.parse(t, "generic", mapping=mapping)
        self.assertIn("row 2 has “25/04/2026” (day first) and row 3 has “04/26/2026” (month first)",
                      str(caught.exception))

    def test_dates_that_only_look_mixed_are_read_as_before(self):
        # a date that can't be either way round (13/13, 32/01) settles nothing and is one row that can't be read
        pv = generic([self.ROW.format("25/04/2026 10:00:00", "25/04/2026 10:05:00"),
                      self.ROW.format("13/13/2026 10:00:00", "13/13/2026 10:05:00"),
                      self.ROW.format("03/04/2026 11:00:00", "03/04/2026 11:05:00")])
        self.assertEqual([p.line for p in pv.parsed.problems], [3])
        self.assertEqual(sorted(times(pv)), [("2026-04-03", "11:00", "11:05"), ("2026-04-25", "10:00", "10:05")])
        # year-month-day and named months say nothing about which way round the others are
        pv = generic([self.ROW.format("04/26/2026 10:00:00", "04/26/2026 10:05:00"),
                      self.ROW.format("2026-04-27 10:00:00", "2026-04-27 10:05:00"),
                      self.ROW.format("28 Apr 2026 10:00:00", "28 Apr 2026 10:05:00")])
        self.assertEqual(pv.parsed.problems, [])
        self.assertEqual(len(pv.candidates), 3)

    # ---- a date column that says 00:00:00 beside a time column (finding 7) ----------------------------------

    def test_a_midnight_date_column_and_a_time_column_are_put_together(self):
        t = table("Symbol,Side,Qty,Date,Time,Entry,Exit,Exit Date,Exit Time\n"
                  "MNQZ6,Long,1,2026-10-15 00:00:00,10:00:00,21000,21010,2026-10-15 00:00:00,10:05:00\n"
                  "MNQZ6,Short,1,2026-10-15 00:00:00,11:00:00,21010,21000,2026-10-16 00:00:00,00:30:00\n")
        mapping = {"kind": ti.KIND_TRADES, "day_first": None, "zone": "",
                   "cols": {"symbol": "Symbol", "side": "Side", "qty": "Qty", "date": "Date", "time": "Time",
                            "entry_price": "Entry", "exit_price": "Exit", "exit_date": "Exit Date",
                            "exit_time": "Exit Time"}}
        pv = ti.preview(t, "generic", mapping=mapping)
        self.assertEqual(pv.parsed.problems, [])
        self.assertEqual(times(pv), [("2026-10-15", "10:00", "10:05"), ("2026-10-15", "11:00", "00:30")])
        self.assertEqual([c.days_later for c in pv.candidates], [0, 1])

    def test_the_same_in_a_file_of_fills(self):
        t = table("Symbol,Side,Qty,Price,Date,Time\n"
                  "MNQZ6,Buy,1,21000,2026-10-15 00:00:00,10:00:00\n"
                  "MNQZ6,Sell,1,21010,2026-10-15 00:00:00,10:05:00\n")
        mapping = {"kind": ti.KIND_FILLS, "day_first": None, "zone": "",
                   "cols": {"symbol": "Symbol", "side": "Side", "qty": "Qty", "price": "Price", "date": "Date",
                            "time": "Time"}}
        pv = ti.preview(t, "generic", mapping=mapping)
        self.assertEqual([f.at for f in pv.parsed.fills], [D("2026-10-15 10:00:00"), D("2026-10-15 10:05:00")])
        self.assertEqual([(c.direction, c.pnl) for c in pv.candidates], [("long", 20.0)])
        self.assertEqual(times(pv), [("2026-10-15", "10:00", "10:05")])

    def test_a_date_column_with_a_real_time_is_not_overwritten_by_the_time_column(self):
        t = table("Symbol,Side,Qty,Price,Date,Time\n"
                  "MNQZ6,Buy,1,21000,2026-10-15 09:30:00,10:00:00\n"
                  "MNQZ6,Sell,1,21010,2026-10-15 09:45:00,10:05:00\n")
        mapping = {"kind": ti.KIND_FILLS, "day_first": None, "zone": "",
                   "cols": {"symbol": "Symbol", "side": "Side", "qty": "Qty", "price": "Price", "date": "Date",
                            "time": "Time"}}
        pv = ti.preview(t, "generic", mapping=mapping)
        self.assertEqual(times(pv), [("2026-10-15", "09:30", "09:45")])

    # ---- an exit that is a date only (finding 11) --------------------------------------------------------------

    def test_an_exit_date_without_a_time_is_compared_by_day(self):
        pv = generic([self.ROW.format("2026-10-15 10:00:00", "2026-10-15"),       # line 2: the same day
                      self.ROW.format("2026-10-16 23:50:00", "2026-10-17"),       # line 3: the next day
                      self.ROW.format("2026-10-18 10:00:00", "2026-10-17")])      # line 4: the day before
        self.assertEqual([(p.line, p.reason) for p in pv.parsed.problems], [(4, "the exit is before the entry")])
        # the exit's time isn't known, so none is shown
        self.assertEqual(times(pv), [("2026-10-15", "10:00", ""), ("2026-10-16", "23:50", "")])
        self.assertEqual([c.days_later for c in pv.candidates], [0, 1])
        self.assertEqual([c.pnl for c in pv.candidates], [20.0, 20.0])

    def test_an_exit_time_before_the_entry_on_the_same_day_is_still_flagged(self):
        pv = generic([self.ROW.format("2026-10-15 10:00:00", "2026-10-15 09:59:59")])
        self.assertEqual([(p.line, p.reason) for p in pv.parsed.problems], [(2, "the exit is before the entry")])
        self.assertEqual(pv.candidates, [])

    # ---- long or short from the quantity's sign (finding 4) --------------------------------------------------

    OLD_DC_HEAD = "Symbol;DT;Quantity;Entry;Exit;ProfitLoss\n"

    def old_layout(self, rows: list[str], pnl: bool = True):
        t = table(self.OLD_DC_HEAD + "".join(r + "\n" for r in rows))
        self.assertIsNone(ti.detect_format(t))
        cols = {"symbol": "Symbol", "date": "DT", "qty": "Quantity", "entry_price": "Entry", "exit_price": "Exit"}
        if pnl:
            cols["pnl"] = "ProfitLoss"
        return ti.preview(t, "generic", mapping={"kind": ti.KIND_TRADES, "day_first": None, "zone": "", "cols": cols})

    ROWS_SIGNED = ["MNQ;2026-12-01 10:00:00;2;25629.25;25629.5;-1.08",      # a long, +$1 before commission
                   "MNQ;2026-12-01 10:10:00;-1;25650;25640;18.96",          # a short, +$20 before commission
                   "MNQ;2026-12-01 10:20:00;1;25629.25;25629.25;-1.04"]     # a scratch long

    def test_when_shorts_carry_a_minus_a_plain_quantity_is_a_long_whatever_the_pnl_says(self):
        pv = self.old_layout(self.ROWS_SIGNED)
        self.assertEqual(pv.parsed.problems, [])
        self.assertEqual([(c.direction, c.contracts, c.entry_price, c.exit_price, c.file_pnl) for c in pv.candidates],
                         [("long", 2.0, 25629.25, 25629.5, -1.08), ("short", 1.0, 25650.0, 25640.0, 18.96),
                          ("long", 1.0, 25629.25, 25629.25, -1.04)])
        # the prices alone: 0.25 x 2 x $2 = 1.00, 10 x 1 x $2 = 20.00, nothing
        self.assertEqual([c.price_pnl for c in pv.candidates], [1.0, 20.0, 0.0])

    def test_the_same_without_a_pnl_column(self):
        pv = self.old_layout(self.ROWS_SIGNED, pnl=False)
        self.assertEqual(pv.parsed.problems, [])
        self.assertEqual([(c.direction, c.contracts, c.pnl) for c in pv.candidates],
                         [("long", 2.0, 1.0), ("short", 1.0, 20.0), ("long", 1.0, 0.0)])

    def test_with_no_minus_anywhere_the_direction_is_not_invented(self):
        rows = [r for r in self.ROWS_SIGNED if ";-1;" not in r]
        pv = self.old_layout(rows, pnl=False)
        self.assertEqual(pv.candidates, [])
        self.assertEqual([p.line for p in pv.parsed.problems], [2, 3])
        for p in pv.parsed.problems:
            self.assertIn("can’t tell long from short", p.reason)

    def test_the_sample_in_the_old_deepcharts_layout(self):
        # one row, quantity 2, 25600 -> 25630.5, P/L 122 = 30.5 x 2 x $2: only the P/L's sign can say it was a long
        t = ti.read_table(SAMPLES / "deepcharts_old_layout.csv")
        cols = {"symbol": "Symbol", "date": "DT", "qty": "Quantity", "entry_price": "Entry", "exit_price": "Exit",
                "pnl": "ProfitLoss"}
        pv = ti.preview(t, "generic", mapping={"kind": ti.KIND_TRADES, "day_first": None, "zone": "", "cols": cols})
        self.assertEqual([(c.direction, c.contracts, c.pnl, c.trade_date, c.trade_time) for c in pv.candidates],
                         [("long", 2.0, 122.0, "2026-12-01", "01:35")])

    # ---- files listed newest first (finding 5) ----------------------------------------------------------------

    FILLS_HEAD = "Symbol,Side,Qty,Price,Time\n"

    def fills(self, rows: list[str]):
        t = table(self.FILLS_HEAD + "".join(r + "\n" for r in rows))
        mapping = ti.guess_mapping(t)
        self.assertEqual((mapping["kind"], ti.missing_fields(mapping)), (ti.KIND_FILLS, []))
        pv = ti.preview(t, "generic", mapping=mapping)
        self.assertEqual(pv.parsed.problems, [])
        return pv

    def test_fills_listed_newest_first_with_times_to_the_minute(self):
        """Two longs: bought 20980 and sold 20990 at 10:00, bought 21000 and sold 21005 at 10:31. With only the
        minute to go by, the rows' order in the file is the only clue, and in this file it runs backwards."""
        oldest_first = ["MNQZ6,Buy,1,20980,2026-12-01 10:00", "MNQZ6,Sell,1,20990,2026-12-01 10:00",
                        "MNQZ6,Buy,1,21000,2026-12-01 10:31", "MNQZ6,Sell,1,21005,2026-12-01 10:31"]
        want = [("long", 1.0, 20980.0, 20990.0, 20.0, "10:00"), ("long", 1.0, 21000.0, 21005.0, 10.0, "10:31")]
        for label, rows in (("oldest first", oldest_first), ("newest first", oldest_first[::-1])):
            with self.subTest(label):
                pv = self.fills(rows)
                self.assertEqual(pv.still_open, [])
                self.assertEqual([(c.direction, c.contracts, c.entry_price, c.exit_price, c.pnl, c.trade_time)
                                  for c in pv.candidates], want)

    def test_fills_listed_newest_first_with_dates_only(self):
        oldest_first = ["MNQZ6,Buy,1,20980,2026-12-01", "MNQZ6,Sell,1,20990,2026-12-01",
                        "MNQZ6,Buy,1,21000,2026-12-02", "MNQZ6,Sell,1,21005,2026-12-02"]
        want = [("long", 20980.0, 20990.0, "2026-12-01", ""), ("long", 21000.0, 21005.0, "2026-12-02", "")]
        for label, rows in (("oldest first", oldest_first), ("newest first", oldest_first[::-1])):
            with self.subTest(label):
                pv = self.fills(rows)
                self.assertEqual([(c.direction, c.entry_price, c.exit_price, c.trade_date, c.trade_time)
                                  for c in pv.candidates], want)

    def test_trades_that_only_touch_stay_two_trades_when_listed_newest_first(self):
        """10:00 -> 10:05 (21000 -> 21010) and 10:05 -> 10:09 (21010 -> 21015), one contract each. Read in file
        order, the second trade's entry came before the first one's exit and they became one trade of 2."""
        oldest_first = ["MNQZ6,Long,1,21000,21010,2026-12-01 10:00,2026-12-01 10:05",
                        "MNQZ6,Long,1,21010,21015,2026-12-01 10:05,2026-12-01 10:09"]
        want = [("long", 1.0, 21000.0, 21010.0, 20.0, "10:00", "10:05"),
                ("long", 1.0, 21010.0, 21015.0, 10.0, "10:05", "10:09")]
        for label, rows in (("oldest first", oldest_first), ("newest first", oldest_first[::-1])):
            with self.subTest(label):
                pv = generic(rows)
                self.assertEqual(pv.parsed.problems, [])
                self.assertEqual([(c.direction, c.contracts, c.entry_price, c.exit_price, c.pnl, c.trade_time,
                                   c.exit_time) for c in pv.candidates], want)

    def test_deepcharts_rows_that_only_touch_listed_newest_first(self):
        oldest_first = ["MNQ;1;2026-12-01 10:00:00;21000;2026-12-01 10:05:00.000;21010;20",
                        "MNQ;1;2026-12-01 10:05:00;21010;2026-12-01 10:09:00.000;21015;10"]
        for label, rows in (("oldest first", oldest_first), ("newest first", oldest_first[::-1])):
            with self.subTest(label):
                pv = deepcharts(rows)
                self.assertEqual([(c.direction, c.contracts, c.entry_price, c.exit_price, c.pnl) for c in pv.candidates],
                                 [("long", 1.0, 21000.0, 21010.0, 20.0), ("long", 1.0, 21010.0, 21015.0, 10.0)])

    # ---- how other platforms write a contract (finding 10) ------------------------------------------------------

    def test_contracts_as_other_platforms_write_them(self):
        for text, plain, root in (("/MNQZ26", "MNQZ26", "MNQ"), ("@MNQZ6", "MNQZ6", "MNQ"),
                                  ("MNQ 12-26", "MNQZ26", "MNQ"), ("MNQ 12/2026", "MNQZ2026", "MNQ"),
                                  ("MNQ DEC26", "MNQZ26", "MNQ"), ("MNQ Dec 2026", "MNQZ2026", "MNQ"),
                                  ("MNQZ6.CME", "MNQZ6", "MNQ"), ("MNQZ26_FUT_CME", "MNQZ26", "MNQ"),
                                  ("F.US.MGCZ26", "MGCZ26", "MGC"), ("CME_MINI:MNQZ2026", "MNQZ2026", "MNQ"),
                                  ("mgc 02-27", "MGCG27", "MGC"), ("MGC FEB27", "MGCG27", "MGC"),
                                  ("MNQZ6", "MNQZ6", "MNQ"), ("ESH7", "ESH7", "ES")):
            with self.subTest(text):
                self.assertEqual(ti.clean_symbol(text), plain)
                self.assertEqual(ti.split_contract(text, 2026), (root, plain))

    def test_things_that_are_not_contracts_are_left_whole(self):
        for text in ("HK50", "EU50", "SQ3", "DEU40", "EURUSD", "XAUUSD", "US30", "NAS100", "AAPL", "BTCUSDT"):
            with self.subTest(text):
                self.assertEqual(ti.clean_symbol(text), text)
                self.assertEqual(ti.split_contract(text, 2026), (text, ""))
        self.assertEqual(ti.clean_symbol("eurusd"), "EURUSD")
        self.assertEqual(ti.split_contract("BINANCE:BTCUSDT", 2026), ("BTCUSDT", ""))
        self.assertEqual(ti.split_contract("MNQ", 2026), ("MNQ", ""))
        self.assertEqual(ti.split_contract("MNQ1!", 2026), ("MNQ", ""))

    def test_index_names_with_three_digits_are_left_whole_too(self):
        """FIXED BUG (trade_import.py split_contract, last line "return symbol_root(s), ''"): when
        contracts.parse() says it isn't a contract (three digits are no contract year), fill_review.symbol_root still
        cut at a letter that happens to be a month code: UK100 -> 'U', JPN225 -> 'JP', SPX500 -> 'SP'. These are
        how OANDA, IG and most CFD brokers name the FTSE, the Nikkei and the S&P; save() then filed the trade under
        journal_symbol('U')."""
        for text in ("UK100", "JPN225", "SPX500", "HK500", "OANDA:UK100", "uk100"):
            with self.subTest(text):
                whole = text.split(":")[-1].upper()
                self.assertEqual(ti.split_contract(text, 2026), (whole, ""))
        pv = generic(["UK100,Long,1,8000,8010,2026-12-01 10:00:00,2026-12-01 10:05:00"])
        self.assertEqual([(c.symbol, c.root) for c in pv.candidates], [("UK100", "UK100")])
        # what is not a contract either, but never was cut wrongly, comes back as before
        self.assertEqual(ti.split_contract("MNQ1!", 2026), ("MNQ", ""))
        self.assertEqual(ti.split_contract("6EZ6", 2026), ("6E", ""))
        self.assertEqual(ti.split_contract("6EZ2026", 2026), ("6E", ""))
        self.assertEqual(ti.split_contract("EURUSD", 2026), ("EURUSD", ""))

    def test_a_trade_in_a_contract_written_another_way_gets_its_market_and_its_dollars(self):
        for text, plain in (("/MNQZ26", "MNQZ26"), ("MNQ 12-26", "MNQZ26"), ("MNQ DEC26", "MNQZ26"),
                            ("MNQZ6.CME", "MNQZ6"), ("@MNQZ6", "MNQZ6"), ("MNQZ26_FUT_CME", "MNQZ26")):
            with self.subTest(text):
                pv = generic([f"{text},Long,1,21000,21010,2026-12-01 10:00:00,2026-12-01 10:05:00"])
                self.assertEqual(pv.parsed.problems, [])
                self.assertEqual([(c.symbol, c.root, c.direction, c.price_pnl, c.result) for c in pv.candidates],
                                 [(plain, "MNQ", "long", 20.0, "win")])      # 10 points x $2
        pv = generic(["F.US.MGCZ26,Short,2,3650.0,3651.5,2026-12-01 10:00:00,2026-12-01 10:05:00"])
        self.assertEqual([(c.symbol, c.root, c.direction, c.price_pnl, c.result) for c in pv.candidates],
                         [("MGCZ26", "MGC", "short", -30.0, "loss")])        # 1.5 x 2 x $10 the wrong way

    def test_a_trade_in_something_that_is_not_a_contract_keeps_its_name(self):
        for text in ("HK50", "EU50", "SQ3", "EURUSD"):
            with self.subTest(text):
                pv = generic([f"{text},Long,1,21000,21010,2026-12-01 10:00:00,2026-12-01 10:05:00"])
                self.assertEqual([(c.symbol, c.root, c.price_pnl, c.result) for c in pv.candidates],
                                 [(text, text, None, "win")])


# ---- Tradovate files a spreadsheet saved again -------------------------------------------------------------------

TV_FILLS_HEAD = ("_id,_orderId,_contractId,_timestamp,_tradeDate,_action,_qty,_price,_active,_accountId,Fill ID,"
                 "Order ID,Timestamp,Date,Account,B/S,Quantity,Price,_priceFormat,_priceFormatType,_tickSize,Contract,"
                 "Product,Product Description,commission\n")


def tv_fill(fill_id: str, order_id: str, utc: str, side: str, qty: int, price: float, contract: str = "MNQZ6") -> str:
    """One row of a Tradovate Fills report (the 25 columns of the real export); `utc` like 2026-11-30 14:35:10."""
    return (f"{fill_id},{order_id},4470324,{utc}.000Z,{utc[:10]},{0 if side == 'Buy' else 1},{qty},{price},true,"
            f"1000001,{fill_id},{order_id},12/01/2026 01:35:10,12/1/26,DEMO-25K-01, {side},{qty},{price:.2f},-2,0,0.25,"
            f"{contract},MNQ,Micro E-mini NASDAQ-100,0.52")


def spreadsheet_number(text: str) -> str:
    """What a spreadsheet leaves of a 12-digit id: 691644310011 -> 6.91644E+11."""
    return f"{int(text):.5E}"


def spreadsheet_time(text: str) -> str:
    """12/01/2026 01:35:10 -> 12/1/2026 1:35, the way a spreadsheet writes a time back (no seconds)."""
    return re.sub(r"\b0?(\d{1,2})/0?(\d{1,2})/(\d{4}) 0?(\d{1,2}):(\d{2}):\d{2}\b", r"\1/\2/\3 \4:\5", text)


def rewrite(text: str, change) -> str:
    """The CSV `text` with change(header name, cell) applied to every cell under the header."""
    rows = list(csv.reader(io.StringIO(text)))
    header = rows[0]
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(header)
    for row in rows[1:]:
        writer.writerow([change(h, c) for h, c in zip(header, row)] + row[len(header):])
    return out.getvalue()


def trades(pv) -> list[tuple]:
    return [(c.account, c.symbol, c.direction, c.contracts, c.entry_price, c.exit_price, c.pnl, c.trade_date,
             c.trade_time, c.exit_time, c.status) for c in pv.candidates]


class ResavedTradovateFiles(unittest.TestCase):
    maxDiff = None

    def test_the_spreadsheet_helpers(self):
        self.assertEqual(spreadsheet_number("691644310011"), "6.91644E+11")
        self.assertEqual(spreadsheet_time("12/01/2026 01:35:10"), "12/1/2026 1:35")
        self.assertEqual(spreadsheet_time("06/12/2026 16:00:05"), "6/12/2026 16:00")

    # ---- Fills --------------------------------------------------------------------------------------------------

    TWINS = [("691644310011", "691644310001", "2026-11-30 14:35:10", "Buy", 1, 25600.0),
             ("691644310012", "691644310002", "2026-11-30 14:35:10", "Buy", 1, 25600.0),      # the same, again
             ("691644310020", "691644310003", "2026-11-30 14:40:00", "Sell", 2, 25601.5)]

    def fills_file(self, mangled: bool) -> ti.Preview:
        m = spreadsheet_number if mangled else str
        t = table(TV_FILLS_HEAD + "".join(tv_fill(m(f), m(o), *rest) + "\n" for f, o, *rest in self.TWINS))
        self.assertEqual(ti.detect_format(t), "tradovate_fills")
        return ti.preview(t, "tradovate_fills", pc_offset=PC_OFFSET)

    def test_two_identical_fills_in_the_same_second_are_both_kept_after_a_resave(self):
        """Review finding 2: bought 1 + 1 at 25600 in the same second, sold 2 at 25601.5: long 2, 1.5 x 2 x $2 = $6.
        With the ids rounded to 6.91644E+11 the second buy looked like "the same fill listed twice" and was dropped,
        leaving long 1 ($3) and a phantom open short."""
        want = [("DEMO-25K-01", "MNQZ6", "long", 2.0, 25600.0, 25601.5, 6.0, "2026-12-01", "01:35", "01:40", ti.NEW)]
        for mangled in (False, True):
            with self.subTest(mangled=mangled):
                pv = self.fills_file(mangled)
                self.assertEqual(pv.parsed.problems, [])
                self.assertEqual(pv.parsed.skipped, 0)
                self.assertEqual(len(pv.parsed.fills), 3)
                self.assertEqual(len({f.key for f in pv.parsed.fills}), 3, "every fill has a key of its own")
                self.assertEqual(trades(pv), want)
                self.assertEqual(pv.still_open, [])

    def test_a_resaved_fills_file_imports_with_a_warning_and_keeps_no_rounded_order_numbers(self):
        pv = self.fills_file(mangled=True)
        self.assertIn(ti._RESAVED, pv.parsed.notes)
        self.assertEqual(pv.parsed.notes.count(ti._RESAVED), 1)
        self.assertIn("saved again in a spreadsheet", ti._RESAVED)
        self.assertEqual([f.order_id for f in pv.parsed.fills], ["", "", ""], "6.91644E+11 is nobody's order number")
        for f in pv.parsed.fills:
            self.assertNotIn("E+11", f.key)
        untouched = self.fills_file(mangled=False)
        self.assertNotIn(ti._RESAVED, untouched.parsed.notes)
        self.assertEqual([f.order_id for f in untouched.parsed.fills], ["691644310001", "691644310002", "691644310003"])
        self.assertEqual([f.key for f in untouched.parsed.fills],
                         ["csv:tradovate:fill:691644310011", "csv:tradovate:fill:691644310012",
                          "csv:tradovate:fill:691644310020"])

    def test_a_fill_number_that_really_repeats_is_still_one_fill(self):
        rows = [self.TWINS[0], self.TWINS[0], ("691644310020", "691644310003", "2026-11-30 14:40:00", "Sell", 1, 25601.5)]
        t = table(TV_FILLS_HEAD + "".join(tv_fill(*r) + "\n" for r in rows))
        pv = ti.preview(t, "tradovate_fills", pc_offset=PC_OFFSET)
        self.assertEqual((len(pv.parsed.fills), pv.parsed.skipped), (2, 1))
        self.assertEqual([(c.direction, c.contracts, c.pnl) for c in pv.candidates], [("long", 1.0, 3.0)])

    def test_the_fills_sample_after_a_resave_gives_the_same_trades(self):
        text = sample_text("tradovate_fills.csv")

        def change(header, cell):
            return spreadsheet_number(cell) if header in ("_id", "_orderId", "Fill ID", "Order ID") and cell.isdigit() \
                else spreadsheet_time(cell)

        plain = ti.preview(table(text), "tradovate_fills", pc_offset=PC_OFFSET)
        resaved = ti.preview(table(rewrite(text, change)), "tradovate_fills", pc_offset=PC_OFFSET)
        self.assertEqual(trades(resaved), trades(plain))
        self.assertEqual(sorted(cand_tuple(c) for c in resaved.candidates if c.status != ti.OPEN),
                         expected_rows(accounts=True, roots_only=False))
        self.assertIn(ti._RESAVED, resaved.parsed.notes)
        self.assertNotIn(ti._RESAVED, plain.parsed.notes)
        self.assertTrue(all(f.order_id == "" for f in resaved.parsed.fills))

    # ---- Orders -------------------------------------------------------------------------------------------------

    def test_a_resaved_orders_file_imports_with_a_warning(self):
        text = sample_text("tradovate_orders.csv")

        def change(header, cell):
            return spreadsheet_number(cell) if header in ("orderId", "Order ID") and cell.isdigit() \
                else spreadsheet_time(cell)

        plain = ti.preview(table(text), "tradovate_orders", pc_offset=PC_OFFSET)
        self.assertNotIn(ti._RESAVED, plain.parsed.notes)
        resaved = ti.preview(table(rewrite(text, change)), "tradovate_orders", pc_offset=PC_OFFSET)
        self.assertIn(ti._RESAVED, resaved.parsed.notes)
        self.assertTrue(all(f.order_id == "" for f in resaved.parsed.fills))
        self.assertTrue(all(f.at.second == 0 for f in resaved.parsed.fills))
        self.assertEqual(sorted(cand_tuple(c) for c in resaved.candidates if c.status != ti.OPEN),
                         expected_rows(accounts=True, roots_only=False))

    # ---- Performance and Position History ---------------------------------------------------------------------

    PAIRED = (("tradovate_performance.csv", "tradovate_performance", ("buyFillId", "sellFillId"), False),
              ("tradovate_position_history.csv", "tradovate_positions", ("Buy Fill ID", "Sell Fill ID"), True))

    def test_paired_reports_with_rounded_fill_numbers_are_refused(self):
        """Review finding 1: without the fill numbers every row is its own buy + sell and longs and shorts get mixed
        up while the total still looks right, so the file is refused rather than imported wrongly."""
        for name, fmt, id_columns, _accounts in self.PAIRED:
            text = sample_text(name)
            every = rewrite(text, lambda h, c: spreadsheet_number(c) if h in id_columns and c.isdigit()
                            else spreadsheet_time(c))
            ids_only = rewrite(text, lambda h, c: spreadsheet_number(c) if h in id_columns and c.isdigit() else c)
            lines = text.split("\n")
            first = next(csv.reader([lines[1]]))[next(csv.reader([lines[0]])).index(id_columns[0])]
            self.assertRegex(first, r"^\d{12}$")
            one_cell = "\n".join([lines[0], lines[1].replace(first, spreadsheet_number(first), 1)] + lines[2:])
            for label, data in (("ids and times", every), ("ids only", ids_only), ("a single id", one_cell)):
                with self.subTest(name=name, what=label):
                    t = table(data)
                    self.assertEqual(ti.detect_format(t), fmt)
                    for call in (ti.parse, ti.preview):
                        with self.assertRaises(ti.CsvError) as caught:
                            call(t, fmt, pc_offset=PC_OFFSET)
                        self.assertEqual(str(caught.exception), ti._RESAVED_PAIRS)
        self.assertIn("Download the report again", ti._RESAVED_PAIRS)
        self.assertNotIn("can still be imported", ti._RESAVED_PAIRS.lower())

    def test_paired_reports_that_only_lost_their_seconds_import_with_a_warning(self):
        for name, fmt, _id_columns, accounts in self.PAIRED:
            with self.subTest(name):
                text = sample_text(name)
                plain = ti.preview(table(text), fmt, pc_offset=PC_OFFSET)
                self.assertNotIn(ti._RESAVED, plain.parsed.notes)
                resaved = ti.preview(table(rewrite(text, lambda h, c: spreadsheet_time(c))), fmt, pc_offset=PC_OFFSET)
                self.assertEqual(resaved.parsed.notes.count(ti._RESAVED), 1)
                self.assertTrue(all(f.at.second == 0 for f in resaved.parsed.fills), "the seconds really are gone")
                self.assertEqual({f.key for f in resaved.parsed.fills}, {f.key for f in plain.parsed.fills})
                self.assertEqual(trades(resaved), trades(plain))      # times are shown to the minute anyway
                self.assertEqual(sorted(cand_tuple(c) for c in resaved.candidates),
                                 expected_rows(accounts=accounts, roots_only=False))
                self.assertEqual([p.line for p in resaved.parsed.problems], [p.line for p in plain.parsed.problems])


# ---- what the parsers report about the file -------------------------------------------------------------------------

def flat_notes(pv) -> list[str]:
    return [n for n in pv.parsed.notes if "doesn’t end flat in this file" in n]


class WhatTheFileReports(unittest.TestCase):
    maxDiff = None

    def test_rows_counts_every_row_under_the_header(self):
        """Parsed.rows is what the preview's summary counts from: rows with the wrong number of columns belong in it."""
        for name, spec in SPECS.items():
            with self.subTest(name):
                text = sample_text(name)
                under_header = sum(1 for line in physical_lines(text) if line.strip(" \t,;")) - 1
                t = table(text)
                parsed = ti.parse(t, spec["fmt"], pc_offset=PC_OFFSET, mapping=mapping_for(name, t))
                self.assertEqual(parsed.rows, under_header)
        # the Fills sample: 27 lines = the header, an empty line, 24 rows that have its 25 columns and the one
        # that is cut short
        t = ti.read_table(SAMPLES / "tradovate_fills.csv")
        self.assertEqual(len(physical_lines(sample_text("tradovate_fills.csv").strip())), 27)
        self.assertEqual((len(t.rows), len(t.problems)), (24, 1))
        self.assertEqual(ti.parse(t, "tradovate_fills", pc_offset=PC_OFFSET).rows, 25)

    def test_rows_in_a_file_where_nothing_has_the_right_number_of_columns(self):
        t = table("Symbol,Side,Qty,Price,Time\nMNQZ6,Buy\nMNQZ6,Sell,1\n")
        parsed = ti.parse(t, "generic", mapping=ti.guess_mapping(t))
        self.assertEqual((parsed.rows, len(parsed.fills), [p.line for p in parsed.problems]), (2, 0, [2, 3]))

    def test_an_unreadable_fill_says_whose_it_was_which_contract_and_when(self):
        # Fills: line 26 has no quantity; 2026-12-04 02:00 UTC is 13:00 in Sydney (UTC+11 in December)
        t = ti.read_table(SAMPLES / "tradovate_fills.csv")
        problems = {p.line: p for p in ti.parse(t, "tradovate_fills", pc_offset=PC_OFFSET).problems}
        text = sample_text("tradovate_fills.csv")
        p = problems[line_of(text, "700000008888")]
        self.assertEqual((p.account, p.symbol, p.at), (A1, "MNQZ6", D("2026-12-04 13:00:00")))
        p = problems[line_of(text, "is cut short")]      # not even the right columns: nothing can be said about it
        self.assertEqual((p.account, p.symbol, p.at), ("", "", None))

        # Orders: the "Hold" row was filled at 12/04/2026 13:00:00 on the PC's clock (UTC+11 = Sydney in December)
        t = ti.read_table(SAMPLES / "tradovate_orders.csv")
        (p,) = ti.parse(t, "tradovate_orders", pc_offset=PC_OFFSET).problems
        self.assertEqual((p.account, p.symbol, p.at), (A1, "MNQZ6", D("2026-12-04 13:00:00")))
        (p,) = ti.parse(t, "tradovate_orders", pc_offset=0).problems      # the same clock time, read as UTC
        self.assertEqual(p.at, D("2026-12-05 00:00:00"))

        # Generic fills: 04.12.2026 13:00:00, taken as Sydney time
        t = ti.read_table(SAMPLES / "generic_fills_semicolon.csv")
        (p,) = ti.parse(t, "generic", mapping=FILLS_MAPPING).problems
        self.assertEqual((p.account, p.symbol, p.at), (A1, "MNQZ6", D("2026-12-04 13:00:00")))

    def test_a_fill_whose_time_cannot_be_read_has_no_time(self):
        t = table("Account,Symbol,Side,Qty,Price,Time\nA1,MNQZ6,Buy,1,21000,soon\n"
                  "A1,MNQZ6,Buy,1,21000,2026-12-01 10:00:00\nA1,MNQZ6,Sell,1,21010,2026-12-01 10:05:00\n")
        parsed = ti.parse(t, "generic", mapping=ti.guess_mapping(t))
        (p,) = parsed.problems
        self.assertEqual((p.line, p.account, p.symbol, p.at), (2, "A1", "MNQZ6", None))
        self.assertIn("soon", p.reason)

    def test_a_plain_problem_has_empty_fields(self):
        p = ti.Problem(3, "why")
        self.assertEqual((p.text, p.account, p.symbol, p.at), ("", "", "", None))

    FILLS_HEAD = "Symbol,Side,Qty,Price,Time\n"

    def fills(self, rows: list[str]):
        t = table(self.FILLS_HEAD + "".join(r + "\n" for r in rows))
        return ti.preview(t, "generic", mapping=ti.guess_mapping(t))

    def test_a_contract_that_does_not_end_flat_gets_a_warning(self):
        pv = self.fills(["MNQZ6,Buy,1,21000,2026-12-01 10:00:00", "MNQZ6,Sell,1,21010,2026-12-01 10:05:00",
                         "MNQZ6,Buy,1,21020,2026-12-01 10:10:00",
                         "MGCG7,Sell,1,3650,2026-12-01 10:01:00", "MGCG7,Buy,1,3649,2026-12-01 10:06:00"])
        notes = flat_notes(pv)
        self.assertEqual(len(notes), 1)
        self.assertTrue(notes[0].startswith("MNQZ6 doesn’t end flat in this file"), notes[0])
        self.assertIn("part-way", notes[0], "it says the file may start in the middle of a position")
        self.assertEqual([(c.symbol, c.status) for c in pv.candidates],
                         [("MNQZ6", ti.NEW), ("MGCG7", ti.NEW), ("MNQZ6", ti.OPEN)])

    def test_one_warning_for_each_contract_that_does_not_end_flat(self):
        pv = self.fills(["MNQZ6,Buy,1,21000,2026-12-01 10:00:00", "MGCG7,Sell,2,3650,2026-12-01 10:00:00",
                         "MGCG7,Buy,1,3649,2026-12-01 10:05:00"])
        self.assertEqual(sorted(n.split(" ")[0] for n in flat_notes(pv)), ["MGCG7", "MNQZ6"])

    def test_no_warning_when_everything_ends_flat(self):
        pv = self.fills(["MNQZ6,Buy,1,21000,2026-12-01 10:00:00", "MNQZ6,Sell,1,21010,2026-12-01 10:05:00"])
        self.assertEqual(flat_notes(pv), [])
        for name in ("tradovate_performance.csv", "tradovate_position_history.csv", "deepcharts.csv",
                     "generic_trades.csv"):
            with self.subTest(name):
                t = ti.read_table(SAMPLES / name)
                pv = ti.preview(t, SPECS[name]["fmt"], pc_offset=PC_OFFSET, mapping=mapping_for(name, t))
                self.assertEqual(flat_notes(pv), [])

    def test_the_samples_with_a_position_left_open_say_so_once(self):
        # the MGCG7 buy of 4 December is never closed; the unreadable rows are MNQZ6, which does end flat
        for name in ("tradovate_fills.csv", "tradovate_orders.csv", "generic_fills_semicolon.csv"):
            with self.subTest(name):
                t = ti.read_table(SAMPLES / name)
                pv = ti.preview(t, SPECS[name]["fmt"], pc_offset=PC_OFFSET, mapping=mapping_for(name, t))
                notes = flat_notes(pv)
                self.assertEqual(len(notes), 1)
                self.assertTrue(notes[0].startswith("MGCG7 doesn’t end flat in this file"), notes[0])
                self.assertEqual(pv.doubtful, [])

    def test_an_unreadable_row_of_that_contract_explains_it_instead(self):
        """When a fill of the contract couldn't be read, that is why it doesn't add up: the trades after it are
        marked to be checked (DOUBT) and the "doesn’t end flat" sentence is not added on top."""
        pv = self.fills(["MNQZ6,Buy,1,21000,2026-12-01 10:00:00", "MNQZ6,Hold,1,21005,2026-12-01 10:02:00",
                         "MNQZ6,Sell,1,21010,2026-12-01 10:05:00", "MNQZ6,Buy,1,21020,2026-12-01 10:10:00"])
        self.assertEqual([p.line for p in pv.parsed.problems], [3])
        self.assertEqual(flat_notes(pv), [])
        self.assertEqual([(c.status, c.include) for c in pv.candidates], [(ti.DOUBT, False), (ti.OPEN, False)])
        self.assertEqual(len(pv.doubtful), 1)


# ================================================================================================================
# 9. a trade short of a row, rows out of time order, long or short, prices of zero
# ================================================================================================================

def previewed(head: str, rows: list[str], fmt: str, mapping: dict | None = None):
    t = table(head + "".join(r + "\n" for r in rows))
    if fmt != "generic":
        assert ti.detect_format(t) == fmt, ti.detect_format(t)
    return ti.preview(t, fmt, pc_offset=PC_OFFSET, mapping=mapping)


def states(pv) -> list[tuple]:
    return [(c.symbol, c.trade_time, c.direction, c.contracts, c.status, c.include) for c in pv.candidates]


WITHIN = ("{} couldn’t be read and falls within this trade, so this trade may be wrong (too few contracts, too "
          "little P/L): check it before ticking it")
NO_TIME = ("{} couldn’t be read, its time included, so this trade may be wrong (it could be short of a part): check "
           "it before ticking it")
NO_ACCOUNT = ("Tradovate’s Performance report doesn’t say which account each trade was on. Download it for one "
              "account at a time: the trades of two accounts in one file can’t be told apart.")
FROM_PNL = ("This file has no long / short column, so each trade’s direction was worked out from its P/L and its "
            "prices. Check a trade you know.")


class ATradeShortOfARow(unittest.TestCase):
    """A row that can't be read leaves the trade it was a part of looking complete (in a paired report it takes its
    buy and its sell with it): that trade is offered to be checked, unticked, and never as new."""
    maxDiff = None

    def test_performance_report(self):
        # long 3 in rows of 2 and 1; the row of 1 has no quantity. 10 points x 2 x $2 = $40 is what is left of it
        pv = previewed(PERFORMANCE_HEAD, [
            "MNQZ6,11,13,2,25600.00,25610.00,$40.00,12/01/2026 10:00:00,12/01/2026 10:05:00",
            "MNQZ6,12,13,,25600.00,25610.00,$20.00,12/01/2026 10:00:01,12/01/2026 10:05:00",       # line 3
            "MNQZ6,21,22,1,25700.00,25705.00,$10.00,12/01/2026 11:00:00,12/01/2026 11:05:00"], "tradovate_performance")
        (bad,) = pv.parsed.problems
        self.assertEqual((bad.line, bad.reason, bad.account, bad.symbol, bad.at, bad.until),
                         (3, "no quantity", "", "MNQZ6", D("2026-12-01 10:00:01"), D("2026-12-01 10:05:00")))
        self.assertEqual(states(pv), [("MNQZ6", "10:00", "long", 2.0, ti.DOUBT, False),
                                      ("MNQZ6", "11:00", "long", 1.0, ti.NEW, True)])
        short, whole = pv.candidates
        self.assertEqual(short.reason, WITHIN.format("MNQZ6 row 3"))
        self.assertEqual((short.pnl, whole.pnl), (40.0, 10.0))
        self.assertEqual((pv.doubtful, pv.new), ([short], [whole]))

    def test_position_history_report(self):
        pv = previewed(POSITIONS_HEAD, [
            "A1,MNQZ6,11,13,2,25600.00,25610.00,40.00,12/01/2026 10:00:00,12/01/2026 10:05:00",
            "A1,MNQZ6,12,13,x,25600.00,25610.00,20.00,12/01/2026 10:00:01,12/01/2026 10:05:00",    # line 3
            "A2,MNQZ6,31,32,1,25600.00,25610.00,20.00,12/01/2026 10:00:00,12/01/2026 10:05:00",    # another account
            "A1,MGCG7,41,42,1,3650.0,3651.0,10.00,12/01/2026 10:00:00,12/01/2026 10:05:00",        # another contract
            "A1,MNQZ6,51,52,1,25700.00,25705.00,10.00,12/01/2026 11:00:00,12/01/2026 11:05:00"],   # another time
            "tradovate_positions")
        (bad,) = pv.parsed.problems
        self.assertEqual((bad.line, bad.reason, bad.account, bad.symbol, bad.at, bad.until),
                         (3, "no quantity", "A1", "MNQZ6", D("2026-12-01 10:00:01"), D("2026-12-01 10:05:00")))
        self.assertEqual(sorted((c.account, c.symbol, c.trade_time, c.contracts, c.status, c.include)
                                for c in pv.candidates),
                         [("A1", "MGCG7", "10:00", 1.0, ti.NEW, True), ("A1", "MNQZ6", "10:00", 2.0, ti.DOUBT, False),
                          ("A1", "MNQZ6", "11:00", 1.0, ti.NEW, True), ("A2", "MNQZ6", "10:00", 1.0, ti.NEW, True)])
        self.assertEqual(pv.doubtful[0].reason, WITHIN.format("MNQZ6 row 3"))
        self.assertEqual(pv.parsed.notes, [])

    def test_a_paired_row_with_only_one_of_its_times_says_nothing_about_how_far_it_reached(self):
        # the sale at 10:05 is known, when it was bought is not: any MNQZ6 trade may have been a part of it
        pv = previewed(PERFORMANCE_HEAD, [
            "MNQZ6,11,13,2,25600.00,25610.00,$40.00,12/01/2026 10:00:00,12/01/2026 10:05:00",
            "MNQZ6,12,13,1,25600.00,25610.00,$20.00,soon,12/01/2026 10:05:00",                     # line 3
            "MNQZ6,21,22,1,25700.00,25705.00,$10.00,12/01/2026 11:00:00,12/01/2026 11:05:00",
            "MGCG7,41,42,1,3650.0,3651.0,$10.00,12/01/2026 10:00:00,12/01/2026 10:05:00"], "tradovate_performance")
        (bad,) = pv.parsed.problems
        self.assertEqual((bad.line, bad.reason, bad.symbol, bad.at, bad.until),
                         (3, "can’t read the bought time “soon”", "MNQZ6", None, None))
        self.assertEqual(sorted((c.symbol, c.trade_time, c.status, c.include) for c in pv.candidates),
                         [("MGCG7", "10:00", ti.NEW, True), ("MNQZ6", "10:00", ti.DOUBT, False),
                          ("MNQZ6", "11:00", ti.DOUBT, False)])
        self.assertEqual({c.reason for c in pv.doubtful}, {NO_TIME.format("MNQZ6 row 3")})

    def test_deepcharts_and_generic_rows_carry_their_times_too(self):
        pv = deepcharts(["MNQ;2;2026-12-01 10:00:00;25600;2026-12-01 10:05:00.000;25610;40",
                         "MNQ;one;2026-12-01 10:00:01;25600;2026-12-01 10:05:00.000;25610;20",          # line 3
                         "MNQ;1;2026-12-01 11:00:00;25700;2026-12-01 11:05:00.000;25705;10"])
        (bad,) = pv.parsed.problems
        self.assertEqual((bad.line, bad.account, bad.symbol, bad.at, bad.until),
                         (3, "", "MNQ", D("2026-12-01 10:00:01"), D("2026-12-01 10:05:00")))
        self.assertEqual(states(pv), [("MNQ", "10:00", "long", 2.0, ti.DOUBT, False),
                                      ("MNQ", "11:00", "long", 1.0, ti.NEW, True)])
        self.assertEqual(pv.candidates[0].reason, WITHIN.format("MNQ row 3"))

        pv = generic(["MNQZ6,Long,2,21000,21010,2026-12-01 10:00:00,2026-12-01 10:05:00",
                      "MNQZ6,Long,1,n/a,21010,2026-12-01 10:00:01,2026-12-01 10:05:00",                 # line 3
                      "MNQZ6,Long,1,21100,21105,2026-12-01 11:00:00,2026-12-01 11:05:00"])
        (bad,) = pv.parsed.problems
        self.assertEqual((bad.line, bad.reason, bad.symbol, bad.at, bad.until),
                         (3, "no entry price", "MNQZ6", D("2026-12-01 10:00:01"), D("2026-12-01 10:05:00")))
        self.assertEqual(states(pv), [("MNQZ6", "10:00", "long", 2.0, ti.DOUBT, False),
                                      ("MNQZ6", "11:00", "long", 1.0, ti.NEW, True)])

    def test_a_generic_row_with_an_exit_that_cannot_be_read_has_no_times(self):
        pv = generic(["MNQZ6,Long,2,21000,21010,2026-12-01 10:00:00,2026-12-01 10:05:00",
                      "MNQZ6,Long,1,21000,21010,2026-12-01 10:00:01,later"])
        (bad,) = pv.parsed.problems
        self.assertEqual((bad.line, bad.symbol, bad.at, bad.until), (3, "MNQZ6", None, None))
        self.assertEqual(states(pv), [("MNQZ6", "10:00", "long", 2.0, ti.DOUBT, False)])
        self.assertEqual(pv.candidates[0].reason, NO_TIME.format("MNQZ6 row 3"))

    FILLS = "Symbol,Side,Qty,Price,Time\n"

    def fills(self, rows: list[str]):
        t = table(self.FILLS + "".join(r + "\n" for r in rows))
        return ti.preview(t, "generic", mapping=ti.guess_mapping(t))

    def test_one_fill_per_row_a_bad_row_inside_a_trade_that_still_ends_flat(self):
        """Was only caught when the contract ended lopsided: a row that isn't a buy or a sell in the middle of a
        trade whose other fills add up left that trade new and ticked."""
        pv = self.fills(["MNQZ6,Buy,2,21000,2026-12-01 10:00:00", "MNQZ6,Hold,1,21005,2026-12-01 10:02:00",   # line 3
                         "MNQZ6,Sell,2,21010,2026-12-01 10:05:00",
                         "MNQZ6,Buy,1,21100,2026-12-01 11:00:00", "MNQZ6,Sell,1,21105,2026-12-01 11:05:00"])
        (bad,) = pv.parsed.problems
        self.assertEqual((bad.line, bad.symbol, bad.at, bad.until), (3, "MNQZ6", D("2026-12-01 10:02:00"), None))
        self.assertEqual(states(pv), [("MNQZ6", "10:00", "long", 2.0, ti.DOUBT, False),
                                      ("MNQZ6", "11:00", "long", 1.0, ti.NEW, True)])
        self.assertEqual(pv.candidates[0].reason, WITHIN.format("MNQZ6 row 3"))
        self.assertEqual(flat_notes(pv), [])

    def test_the_same_in_a_tradovate_orders_report(self):
        pv = previewed(ORDERS_HEAD, ["1,A1,1, Buy,MNQZ6,MNQ,25600.0,2,12/01/2026 10:00:00, Filled",
                                     "2,A1,2, Hold,MNQZ6,MNQ,25605.0,1,12/01/2026 10:02:00, Filled",        # line 3
                                     "3,A1,3, Sell,MNQZ6,MNQ,25610.0,2,12/01/2026 10:05:00, Filled",
                                     "4,A2,4, Buy,MNQZ6,MNQ,25600.0,1,12/01/2026 10:00:00, Filled",
                                     "5,A2,5, Sell,MNQZ6,MNQ,25610.0,1,12/01/2026 10:05:00, Filled"],
                       "tradovate_orders")
        self.assertEqual([(p.line, p.account, p.symbol, p.at) for p in pv.parsed.problems],
                         [(3, "A1", "MNQZ6", D("2026-12-01 10:02:00"))])
        self.assertEqual(sorted((c.account, c.contracts, c.status, c.include) for c in pv.candidates),
                         [("A1", 2.0, ti.DOUBT, False), ("A2", 1.0, ti.NEW, True)])

    def test_two_fills_that_cannot_be_read_and_the_trade_between_them(self):
        # a buy before and a sell after the trade: without them it looks like a whole trade of 2
        pv = self.fills(["MNQZ6,Buy,1,,2026-12-01 09:59:00",                                              # line 2
                         "MNQZ6,Buy,2,21000,2026-12-01 10:00:00", "MNQZ6,Sell,2,21010,2026-12-01 10:05:00",
                         "MNQZ6,Sell,1,,2026-12-01 10:07:00",                                             # line 5
                         "MNQZ6,Buy,1,21100,2026-12-01 11:00:00", "MNQZ6,Sell,1,21105,2026-12-01 11:05:00"])
        self.assertEqual([(p.line, p.reason) for p in pv.parsed.problems], [(2, "no price"), (5, "no price")])
        self.assertEqual(states(pv), [("MNQZ6", "10:00", "long", 2.0, ti.DOUBT, False),
                                      ("MNQZ6", "11:00", "long", 1.0, ti.NEW, True)])
        self.assertEqual(pv.candidates[0].reason,
                         "MNQZ6 rows 2 and 5 couldn’t be read and this trade lies between them, so this trade may be "
                         "wrong (it could be short of a part): check it before ticking it")

    def test_a_row_that_does_not_name_its_contract_gets_a_note(self):
        pv = self.fills(["MNQZ6,Buy,2,21000,2026-12-01 10:00:00", ",Buy,1,21005,2026-12-01 10:02:00",       # line 3
                         "MNQZ6,Sell,2,21010,2026-12-01 10:05:00"])
        self.assertEqual([(p.line, p.reason, p.symbol) for p in pv.parsed.problems], [(3, "no symbol", "")])
        self.assertEqual(states(pv), [("MNQZ6", "10:00", "long", 2.0, ti.NEW, True)])
        self.assertEqual(pv.parsed.notes,
                         ["Row 3 couldn’t be read well enough to tell which contract it belongs to, so if it was part "
                          "of a trade, that trade is short of it. Check the trades near that row against what you "
                          "remember."])

    def test_a_row_with_the_wrong_number_of_columns_gets_that_note_too(self):
        t = ti.read_table(SAMPLES / "tradovate_fills.csv")
        pv = ti.preview(t, "tradovate_fills", pc_offset=PC_OFFSET)
        cut = line_of(sample_text("tradovate_fills.csv"), "is cut short")
        notes = [n for n in pv.parsed.notes if "which contract" in n]
        self.assertEqual(len(notes), 1, pv.parsed.notes)
        self.assertTrue(notes[0].startswith(f"Row {cut} couldn’t be read well enough"), notes[0])
        self.assertEqual(pv.doubtful, [], "the other bad row (MNQZ6, 4 December 13:00) lies within no trade")

    def test_the_stray_rows_of_the_samples_put_nothing_in_doubt(self):
        for name, spec in SPECS.items():
            with self.subTest(name):
                t = ti.read_table(SAMPLES / name)
                pv = ti.preview(t, spec["fmt"], pc_offset=PC_OFFSET, mapping=mapping_for(name, t))
                self.assertEqual(pv.doubtful, [])
                self.assertEqual(len([p for p in pv.parsed.problems if p.symbol]), 1, "the row that names a contract")


class RowsOutOfTimeOrder(unittest.TestCase):
    """One row per finished trade, not sorted by time: the trade that ends in the very minute (or second) the next
    one starts is still its own trade, wherever its row stands in the file."""
    maxDiff = None

    HEAD = "Symbol,Side,Qty,Entry Time,Exit Time,Entry Price,Exit Price,P/L\n"
    ROWS = ["MNQ,Long,1,2026-12-01 10:05,2026-12-01 10:09,25610,25620,19",
            "MNQ,Long,1,2026-12-01 10:00,2026-12-01 10:05,25600,25610,20",
            "MES,Long,1,2026-12-01 12:00,2026-12-01 12:05,6000,6001,5"]
    WANT = [("MES", "long", 1.0, 6000.0, 6001.0, 5.0, "12:00", "12:05"),
            ("MNQ", "long", 1.0, 25600.0, 25610.0, 20.0, "10:00", "10:05"),
            ("MNQ", "long", 1.0, 25610.0, 25620.0, 19.0, "10:05", "10:09")]

    def got(self, pv):
        self.assertEqual(pv.parsed.problems, [])
        self.assertTrue(all(c.status == ti.NEW for c in pv.candidates))
        return sorted((c.symbol, c.direction, c.contracts, c.entry_price, c.exit_price, c.file_pnl, c.trade_time,
                       c.exit_time) for c in pv.candidates)

    def test_generic_rows_in_any_order(self):
        """Was a bug: listed like ROWS (the later trade first, then another market) the two MNQ trades came out as
        one trade of 2 contracts from 10:00 to 10:09."""
        for rows in itertools.permutations(self.ROWS):
            with self.subTest(rows=rows):
                t = table(self.HEAD + "".join(r + "\n" for r in rows))
                mapping = ti.guess_mapping(t)
                self.assertEqual((mapping["kind"], ti.missing_fields(mapping)), (ti.KIND_TRADES, []))
                self.assertEqual(self.got(ti.preview(t, "generic", mapping=mapping)), self.WANT)

    DEEP = ["MNQ;1;2026-12-01 10:05:00;25610;2026-12-01 10:09:00;25620;19",
            "MNQ;1;2026-12-01 10:00:00;25600;2026-12-01 10:05:00;25610;20",
            "MES;1;2026-12-01 12:00:00;6000;2026-12-01 12:05:00;6001;5"]

    def test_deepcharts_rows_in_any_order(self):
        for rows in itertools.permutations(self.DEEP):
            with self.subTest(rows=rows):
                self.assertEqual(self.got(deepcharts(list(rows))), self.WANT)

    def test_a_scalp_within_the_second_one_trade_ends_and_the_next_begins(self):
        rows = ["MNQ;1;2026-12-01 10:05:00;25611;2026-12-01 10:09:00;25620;18",       # the third trade
                "MNQ;-1;2026-12-01 10:05:00;25610;2026-12-01 10:05:00;25609;2",       # in and out within 10:05:00
                "MNQ;1;2026-12-01 10:00:00;25600;2026-12-01 10:05:00;25610;20"]       # the first
        for order in itertools.permutations(rows):
            with self.subTest(order=order):
                pv = deepcharts(list(order))
                self.assertEqual([(c.direction, c.contracts, c.entry_price, c.exit_price, c.file_pnl)
                                  for c in pv.candidates],
                                 [("long", 1.0, 25600.0, 25610.0, 20.0), ("short", 1.0, 25610.0, 25609.0, 2.0),
                                  ("long", 1.0, 25611.0, 25620.0, 18.0)])

    def test_rows_that_overlap_are_still_one_trade(self):
        # in 1 at 10:00 and 1 more at 10:02, both out at 10:05: scaled in, whichever row comes first
        rows = ["MNQ;1;2026-12-01 10:02:00;25604;2026-12-01 10:05:00;25610;12",
                "MNQ;1;2026-12-01 10:00:00;25600;2026-12-01 10:05:00;25610;20"]
        for order in (rows, rows[::-1]):
            pv = deepcharts(order)
            self.assertEqual([(c.direction, c.contracts, c.entry_price, c.exit_price, c.file_pnl)
                              for c in pv.candidates], [("long", 2.0, 25602.0, 25610.0, 32.0)])

    def test_the_fills_keep_the_keys_they_always_had(self):
        """A file imported before this is still recognised: only the order within one instant changed."""
        t = table(DEEP_HEAD + "MNQ;1;2026-12-01 10:05:00;25610;2026-12-01 10:06:00.250;25612.5;5\n"
                              "MNQ;1;2026-12-01 10:00:00;25600;2026-12-01 10:05:00.000;25610;20\n"
                              "MGC;-2;2026-12-01 12:00:00;3650.1;2026-12-01 12:05:00.000;3649;22\n")
        self.assertEqual(sorted(f.key for f in ti.parse(t, "deepcharts").fills),
                         ["csv:deepcharts:MGC|buy|3649|2026-12-01 12:05:00.000|out",
                          "csv:deepcharts:MGC|sell|3650.1|2026-12-01 12:00:00|in",
                          "csv:deepcharts:MNQ|buy|25600|2026-12-01 10:00:00|in",
                          "csv:deepcharts:MNQ|buy|25610|2026-12-01 10:05:00|in",
                          "csv:deepcharts:MNQ|sell|25610|2026-12-01 10:05:00.000|out",
                          "csv:deepcharts:MNQ|sell|25612.5|2026-12-01 10:06:00.250|out"])
        t = table("Account,Symbol,Side,Qty,Entry Time,Exit Time,Entry Price,Exit Price,P/L\n"
                  "A1,MNQ,Long,1,2026-12-01 10:05,2026-12-01 10:09,25610,25620,20\n"
                  "A1,MNQ,Long,1,2026-12-01 10:00,2026-12-01 10:05,25600,25610,20\n"
                  "A1,MNQ,Long,1,2026-12-01 10:00,2026-12-01 10:05,25600,25610,20\n"
                  "A1,MESZ6,Short,2,2026-12-01 12:00,2026-12-01 12:05,6000.25,6001,-7.5\n")
        self.assertEqual(sorted(f.key for f in ti.parse(t, "generic", mapping=ti.guess_mapping(t)).fills),
                         ["csv:generic:A1|MESZ6|2|6000.25|6001|2026-12-01 12:00#1|in",
                          "csv:generic:A1|MESZ6|2|6000.25|6001|2026-12-01 12:00#1|out",
                          "csv:generic:A1|MNQ|1|25600|25610|2026-12-01 10:00#1|in",
                          "csv:generic:A1|MNQ|1|25600|25610|2026-12-01 10:00#1|out",
                          "csv:generic:A1|MNQ|1|25600|25610|2026-12-01 10:00#2|in",
                          "csv:generic:A1|MNQ|1|25600|25610|2026-12-01 10:00#2|out",
                          "csv:generic:A1|MNQ|1|25610|25620|2026-12-01 10:05#1|in",
                          "csv:generic:A1|MNQ|1|25610|25620|2026-12-01 10:05#1|out"])

    def test_generic_fills_still_go_by_their_place_in_the_file(self):
        # one fill per row has nothing but the file's order to go by within a minute: newest first is read backwards
        head = "Symbol,Side,Qty,Price,Time\n"
        rows = ["MNQZ6,Buy,1,20980,2026-12-01 10:00", "MNQZ6,Sell,1,20990,2026-12-01 10:00",
                "MNQZ6,Sell,1,21000,2026-12-01 10:31", "MNQZ6,Buy,1,20995,2026-12-01 10:31"]
        for order in (rows, rows[::-1]):
            t = table(head + "".join(r + "\n" for r in order))
            pv = ti.preview(t, "generic", mapping=ti.guess_mapping(t))
            self.assertEqual([(c.direction, c.entry_price, c.exit_price, c.trade_time) for c in pv.candidates],
                             [("long", 20980.0, 20990.0, "10:00"), ("short", 21000.0, 20995.0, "10:31")])


class LongOrShort(unittest.TestCase):
    """A file that doesn't say long or short. MNQ is $2 a point: a tick (0.25) is 50 cents a contract."""
    maxDiff = None

    HEAD = "Symbol,Qty,Entry Price,Exit Price,Entry Time,Exit Time,P/L\n"

    def trades(self, rows: list[str]):
        t = table(self.HEAD + "".join(r + "\n" for r in rows))
        mapping = ti.guess_mapping(t)
        self.assertEqual((mapping["kind"], ti.missing_fields(mapping), mapping["cols"].get("side")),
                         (ti.KIND_TRADES, [], None))
        return ti.preview(t, "generic", mapping=mapping)

    def row(self, symbol, qty, entry, exit_, pnl, hour=10):
        return f"{symbol},{qty},{entry},{exit_},2026-12-01 {hour}:00:00,2026-12-01 {hour}:05:00,{pnl}"

    def test_a_profit_or_a_loss_as_big_as_the_move_gives_the_direction(self):
        pv = self.trades([self.row("MNQZ6", 1, 25600, 25610, 18.96, 10),       # up 10 points, made money: long
                          self.row("MNQZ6", 1, 25610, 25600, 18.96, 11),       # down 10 points, made money: short
                          self.row("MNQZ6", 1, 25600, 25590, -21.04, 12),      # down, lost the $20 and fees: long
                          self.row("MNQZ6", 1, 25590, 25600, -21.04, 13),      # up, lost: short
                          self.row("MNQZ6", 1, 25600, 25610, 0.5, 14),         # a profit, however small: long
                          self.row("MNQZ6", 2, 25600, 25590, -40, 15)])        # exactly the move, no fees: long
        self.assertEqual(pv.parsed.problems, [])
        self.assertEqual([(c.direction, c.trade_time, c.file_pnl) for c in pv.candidates],
                         [("long", "10:00", 18.96), ("short", "11:00", 18.96), ("long", "12:00", -21.04),
                          ("short", "13:00", -21.04), ("long", "14:00", 0.5), ("long", "15:00", -40.0)])
        self.assertTrue(all(c.status == ti.NEW for c in pv.candidates))
        self.assertEqual(pv.parsed.notes.count(FROM_PNL), 1, "said once for the file")

    def test_a_small_winner_that_fees_turned_into_a_loss_is_not_called_a_losing_short(self):
        """Was a bug: long 2 from 25629.25 to 25629.50 is +$1.00 before fees and -$1.08 after them; the minus made it
        a losing short. A short that lost that dollar (and 8 cents of fees) reads the same: it can't be told."""
        pv = self.trades([self.row("MNQZ6", 2, 25629.25, 25629.5, -1.08, 10),
                          self.row("MNQZ6", 1, 25600, 25610, 18.96, 11)])
        (bad,) = pv.parsed.problems
        self.assertEqual(bad.line, 2)
        self.assertEqual(bad.reason, "can’t tell long from short: no direction column, and the P/L doesn’t settle it "
                                     "(the price move is so small that commissions and fees alone could have turned "
                                     "a winner into this loss)")
        self.assertEqual([(c.direction, c.trade_time) for c in pv.candidates], [("long", "11:00")])
        self.assertEqual(pv.parsed.notes.count(FROM_PNL), 1)

    def test_a_loss_smaller_than_the_move_was_a_winner_when_fees_can_explain_it(self):
        # up 2 ticks = +$1.00, P/L -$0.04: $1.04 of fees. A loser would have lost the dollar at least.
        pv = self.trades([self.row("MNQZ6", 1, 25629.25, 25629.75, -0.04)])
        self.assertEqual(pv.parsed.problems, [])
        self.assertEqual([(c.direction, c.file_pnl) for c in pv.candidates], [("long", -0.04)])

    def test_a_loss_smaller_than_the_move_that_no_fees_explain_is_not_guessed(self):
        # up 100 points = $200 and a P/L of -$50: not a loser (it would have lost $200), nor a winner with $250 of fees
        pv = self.trades([self.row("MNQZ6", 1, 25600, 25700, -50)])
        self.assertEqual(pv.candidates, [])
        self.assertEqual([p.reason for p in pv.parsed.problems],
                         ["can’t tell long from short: no direction column, and the P/L doesn’t settle it (the loss "
                          "is smaller than the price move, and no fees are big enough to explain that)"])
        self.assertNotIn(FROM_PNL, pv.parsed.notes, "nothing was worked out from a P/L")

    def test_the_limit_is_five_dollars_of_fees_a_contract(self):
        self.assertEqual(ti.FEES_PER_CONTRACT, 5.0)
        # down 1 point = $2 a contract. Lost $2.99: as a winner that is $4.99 of fees (possible), so it can't be told.
        # Lost $3.01: $5.01 of fees for a winner, more than anyone charges, so it lost: a long.
        pv = self.trades([self.row("MNQZ6", 1, 25600, 25599, -2.99, 10), self.row("MNQZ6", 1, 25600, 25599, -3.01, 11),
                          self.row("MNQZ6", 3, 25600, 25599, -8.97, 12), self.row("MNQZ6", 3, 25600, 25599, -9.03, 13)])
        self.assertEqual([p.line for p in pv.parsed.problems], [2, 4])
        self.assertEqual([(c.direction, c.trade_time) for c in pv.candidates], [("long", "11:00"), ("long", "13:00")])

    def test_a_contract_without_a_dollar_value_goes_by_the_sign(self):
        pv = self.trades([self.row("XYZ", 1, 100, 105, -3, 10), self.row("XYZ", 1, 100, 105, 3, 11)])
        self.assertEqual(pv.parsed.problems, [])
        self.assertEqual([(c.direction, c.file_pnl) for c in pv.candidates], [("short", -3.0), ("long", 3.0)])
        self.assertEqual(pv.parsed.notes.count(FROM_PNL), 1)

    def test_a_loss_on_a_contract_without_a_dollar_value_is_left_for_you_to_check(self):
        """Was a bug: AAPL up a tick with a P/L of -1.50 (a winner, less fees) came in New and ticked as a losing
        short. With no dollar value the journal can't tell that from a real loss, so it doesn't tick it."""
        pv = self.trades([self.row("AAPL", 1, "6000.00", "6000.25", -1.5, 10),     # a loss by its sign: a short?
                          self.row("AAPL", 1, 100, 105, 3, 11),                    # a profit only says one thing
                          self.row("MNQZ6", 1, 25600, 25590, -21.04, 12)])         # a known contract is judged
        self.assertEqual(pv.parsed.problems, [])
        self.assertEqual([(c.symbol, c.direction, c.status, c.include) for c in pv.candidates],
                         [("AAPL", "short", ti.DOUBT, False), ("AAPL", "long", ti.NEW, True),
                          ("MNQZ6", "long", ti.NEW, True)])
        self.assertEqual(pv.candidates[0].reason,
                         "AAPL row 2 doesn’t say long or short, and the journal has no dollar value for AAPL to tell "
                         "a loss from a small winner eaten by fees, so short was taken from the sign of the P/L "
                         "alone: check it before ticking it")
        self.assertIn("1 to check", pv.summary())
        self.assertEqual([p.unsure for p in pv.parsed.pairs], [True, False, False])

    def test_a_trade_of_several_such_rows_names_them_all(self):
        pv = self.trades(["XYZ,1,100,105,2026-12-01 10:00:00,2026-12-01 10:05:00,-3",
                          "XYZ,1,101,105,2026-12-01 10:01:00,2026-12-01 10:05:00,-2"])
        (c,) = pv.candidates
        self.assertEqual((c.status, c.include, c.direction, c.contracts), (ti.DOUBT, False, "short", 2.0))
        self.assertTrue(c.reason.startswith("XYZ rows 2 and 3 don’t say long or short, and the journal has no dollar "
                                            "value for XYZ "), c.reason)

    def test_a_file_that_says_long_or_short_is_never_doubted_for_its_losses(self):
        t = table("Symbol,Side,Qty,Entry Price,Exit Price,Entry Time,Exit Time,P/L\n"
                  "XYZ,Long,1,100,105,2026-12-01 10:00:00,2026-12-01 10:05:00,-3\n"
                  "XYZ,Short,1,100,105,2026-12-01 11:00:00,2026-12-01 11:05:00,-3\n")
        pv = ti.preview(t, "generic", mapping=ti.guess_mapping(t))
        self.assertEqual([(c.direction, c.status, c.include) for c in pv.candidates],
                         [("long", ti.NEW, True), ("short", ti.NEW, True)])
        pv = self.trades([self.row("XYZ", 1, 100, 105, -3, 10), self.row("XYZ", -1, 100, 105, -3, 11)])
        self.assertEqual([(c.direction, c.status) for c in pv.candidates], [("long", ti.NEW), ("short", ti.NEW)])

    def test_no_pnl_a_pnl_of_zero_or_no_price_move_says_nothing(self):
        pv = self.trades([self.row("MNQZ6", 1, 25600, 25610, "", 10), self.row("MNQZ6", 1, 25600, 25610, "0.00", 11),
                          self.row("MNQZ6", 1, 25600, 25600, -1.04, 12), self.row("", 1, 25600, 25610, 5, 13)])
        self.assertEqual(pv.candidates, [])
        quantity = "can’t tell long from short: no direction column, and the quantity isn’t negative for shorts"
        self.assertEqual([(p.line, p.reason) for p in pv.parsed.problems],
                         [(2, quantity), (3, quantity), (4, quantity), (5, "no symbol")])
        self.assertNotIn(FROM_PNL, pv.parsed.notes)

    def test_no_note_when_the_file_says_long_or_short_itself(self):
        pv = self.trades([self.row("MNQZ6", 1, 25600, 25610, 18.96, 10), self.row("MNQZ6", -1, 25610, 25600, 18.96, 11)])
        self.assertEqual([c.direction for c in pv.candidates], ["long", "short"])
        self.assertNotIn(FROM_PNL, pv.parsed.notes)
        pv = generic(["MNQZ6,Long,1,21000,21010,2026-12-01 10:00:00,2026-12-01 10:05:00"])
        self.assertNotIn(FROM_PNL, pv.parsed.notes)

    # ---- one fill per row --------------------------------------------------------------------------------------

    FILLS = "Symbol,Qty,Price,Time\n"
    FILLS_MAP = {"kind": ti.KIND_FILLS, "day_first": None, "zone": "",
                 "cols": {"symbol": "Symbol", "qty": "Qty", "price": "Price", "date": "Time"}}

    def test_fills_with_no_buy_sell_column_and_no_minus_are_refused(self):
        """Was misleading: every row was read as a buy, and the preview spoke of a position still open."""
        t = table(self.FILLS + "MNQZ6,1,21000,2026-12-01 10:00:00\nMNQZ6,1,21010,2026-12-01 10:05:00\n")
        with self.assertRaises(ti.CsvError) as caught:
            ti.preview(t, "generic", mapping=self.FILLS_MAP)
        self.assertEqual(str(caught.exception),
                         "This file’s buys and sells can’t be told apart: no Buy / sell column is chosen and no "
                         "quantity has a minus sign. Choose the Buy / sell column (without one, sells need a "
                         "negative quantity).")

    def test_fills_with_a_minus_for_sells_or_a_buy_sell_column_are_read(self):
        t = table(self.FILLS + "MNQZ6,1,21000,2026-12-01 10:00:00\nMNQZ6,-1,21010,2026-12-01 10:05:00\n")
        pv = ti.preview(t, "generic", mapping=self.FILLS_MAP)
        self.assertEqual([(c.direction, c.contracts, c.pnl, c.status) for c in pv.candidates],
                         [("long", 1.0, 20.0, ti.NEW)])
        t = table("Symbol,Side,Qty,Price,Time\nMNQZ6,Sell,1,21010,2026-12-01 10:00:00\n"
                  "MNQZ6,Buy,1,21000,2026-12-01 10:05:00\n")
        pv = ti.preview(t, "generic", mapping=ti.guess_mapping(t))
        self.assertEqual([(c.direction, c.contracts, c.pnl, c.status) for c in pv.candidates],
                         [("short", 1.0, 20.0, ti.NEW)])

    def test_a_file_of_fills_with_no_readable_quantity_is_not_refused_for_that(self):
        t = table(self.FILLS + "MNQZ6,,21000,2026-12-01 10:00:00\n")
        parsed = ti.parse(t, "generic", mapping=self.FILLS_MAP)
        self.assertEqual([(p.line, p.reason) for p in parsed.problems], [(2, "no quantity")])

    # ---- DeepCharts: the quantity's sign against the P/L -------------------------------------------------------------

    def test_deepcharts_a_pnl_that_contradicts_the_quantitys_sign(self):
        pv = deepcharts(["MNQ;2;2026-12-01 10:00:00;25600;2026-12-01 10:05:00.000;25590;40",       # "long", fell, +$40
                         "MNQ;-2;2026-12-01 11:00:00;25600;2026-12-01 11:05:00.000;25590;-40",     # "short", fell, -$40
                         "MNQ;2;2026-12-01 12:00:00;25600;2026-12-01 12:05:00.000;25610;40"])      # long, rose, +$40
        self.assertEqual([(p.line, p.reason) for p in pv.parsed.problems],
                         [(2, "the P/L doesn’t fit the direction the quantity’s sign gives (long), so long and short "
                              "can’t be told apart"),
                          (3, "the P/L doesn’t fit the direction the quantity’s sign gives (short), so long and short "
                              "can’t be told apart")])
        self.assertEqual([(c.direction, c.trade_time, c.status, c.include) for c in pv.candidates],
                         [("long", "12:00", ti.NEW, True)])
        self.assertEqual([(p.symbol, p.at, p.until) for p in pv.parsed.problems],
                         [("MNQ", D("2026-12-01 10:00:00"), D("2026-12-01 10:05:00")),
                          ("MNQ", D("2026-12-01 11:00:00"), D("2026-12-01 11:05:00"))])

    def test_deepcharts_what_fees_or_an_unknown_contract_can_explain_is_left_alone(self):
        pv = deepcharts(["MNQ;1;2026-12-01 10:00:00;25629.25;2026-12-01 10:05:00.000;25629.75;-0.04",   # +$1, less fees
                         "MNQ;2;2026-12-01 11:00:00;25600;2026-12-01 11:05:00.000;25610;-19.99",        # under half of $40
                         "XYZ;1;2026-12-01 12:00:00;100;2026-12-01 12:05:00.000;90;7",                  # no dollar value
                         "MNQ;1;2026-12-01 13:00:00;25600;2026-12-01 13:05:00.000;25590;",              # no P/L
                         "MNQ;1;2026-12-01 14:00:00;25600;2026-12-01 14:05:00.000;25600;-1.04"])        # no price move
        self.assertEqual(pv.parsed.problems, [])
        self.assertEqual([(c.symbol, c.direction, c.trade_time) for c in pv.candidates],
                         [("MNQ", "long", "10:00"), ("MNQ", "long", "11:00"), ("XYZ", "long", "12:00"),
                          ("MNQ", "long", "13:00"), ("MNQ", "long", "14:00")])

    def test_deepcharts_a_one_tick_winner_that_fees_turned_into_a_loss_is_read(self):
        """Was a bug: one tick up on MNQ is 50 cents, and a P/L after $1.04 of commission is -0.54. That is more
        than half the move with the wrong sign, so the row was refused and the trade around it left unticked."""
        pv = deepcharts(["MNQ;2;2026-12-01 10:00:00;25600;2026-12-01 10:20:00.000;25630.5;120.96",
                         "MNQ;1;2026-12-01 10:05:00;25610;2026-12-01 10:06:00.000;25610.25;-0.54",     # long, +1 tick
                         "MNQ;-1;2026-12-01 11:00:00;25650;2026-12-01 11:02:00.000;25649.75;-0.54"])   # short, +1 tick
        self.assertEqual(pv.parsed.problems, [])
        self.assertEqual([(c.direction, c.contracts, c.file_pnl, c.status, c.include) for c in pv.candidates],
                         [("long", 3.0, 120.42, ti.NEW, True), ("short", 1.0, -0.54, ti.NEW, True)])
        self.assertIn("3 rows → 2 trades  ·  2 new", pv.summary())

    def test_deepcharts_fees_explain_a_loss_up_to_five_dollars_a_contract(self):
        # up 1 point = $2 a contract. -$2.99 is $4.99 of fees for a long: possible. -$3.01 is $5.01: not fees.
        pv = deepcharts(["MNQ;1;2026-12-01 10:00:00;25600;2026-12-01 10:05:00.000;25601;-2.99",
                         "MNQ;1;2026-12-01 11:00:00;25600;2026-12-01 11:05:00.000;25601;-3.01",
                         "MNQ;-1;2026-12-01 12:00:00;25600;2026-12-01 12:05:00.000;25601;1.5"])   # fees never add
        self.assertEqual([p.line for p in pv.parsed.problems], [3, 4])
        self.assertEqual([(c.direction, c.trade_time) for c in pv.candidates], [("long", "10:00")])

    def test_deepcharts_half_the_move_is_where_it_starts(self):
        # long by its quantity, up 10 points x 2 = $40: a P/L of -$20.00 is half of that, and no fees do that
        pv = deepcharts(["MNQ;2;2026-12-01 11:00:00;25600;2026-12-01 11:05:00.000;25610;-20"])
        self.assertEqual([p.line for p in pv.parsed.problems], [2])
        self.assertEqual(pv.candidates, [])


class PricesOfZero(unittest.TestCase):
    """No market the journal imports trades at zero or below: such a price is a row that can't be read."""
    maxDiff = None

    def reasons(self, pv) -> list[tuple]:
        return [(p.line, p.reason) for p in pv.parsed.problems]

    def test_deepcharts(self):
        pv = deepcharts(["MNQ;1;2026-12-01 10:00:00;0;2026-12-01 10:05:00.000;25610;20",
                         "MNQ;1;2026-12-01 11:00:00;25600;2026-12-01 11:05:00.000;-25610;20",
                         "MNQ;1;2026-12-01 12:00:00;25600;2026-12-01 12:05:00.000;0.00;20",
                         "MNQ;1;2026-12-01 13:00:00;25600;2026-12-01 13:05:00.000;25610;20"])
        self.assertEqual(self.reasons(pv), [(2, "the entry price isn’t above zero"), (3, "the exit price isn’t above zero"),
                                            (4, "the exit price isn’t above zero")])
        self.assertEqual([c.trade_time for c in pv.candidates], ["13:00"])

    def test_generic_trades(self):
        pv = generic(["MNQZ6,Long,1,0,21010,2026-12-01 10:00:00,2026-12-01 10:05:00",
                      "MNQZ6,Long,1,21000,-1,2026-12-01 11:00:00,2026-12-01 11:05:00",
                      "MNQZ6,Long,1,(21000),21010,2026-12-01 12:00:00,2026-12-01 12:05:00",
                      "MNQZ6,Long,1,21000,21010,2026-12-01 13:00:00,2026-12-01 13:05:00"])
        self.assertEqual(self.reasons(pv), [(2, "the entry price isn’t above zero"), (3, "the exit price isn’t above zero"),
                                            (4, "the entry price isn’t above zero")])
        self.assertEqual([c.trade_time for c in pv.candidates], ["13:00"])

    def test_generic_fills(self):
        t = table("Symbol,Side,Qty,Price,Time\nMNQZ6,Buy,1,0,2026-12-01 09:00:00\nMNQZ6,Sell,1,-21010,2026-12-01 09:05:00\n"
                  "MNQZ6,Buy,1,21000,2026-12-01 10:00:00\nMNQZ6,Sell,1,21010,2026-12-01 10:05:00\n")
        pv = ti.preview(t, "generic", mapping=ti.guess_mapping(t))
        self.assertEqual(self.reasons(pv), [(2, "the price isn’t above zero"), (3, "the price isn’t above zero")])
        self.assertEqual([(c.trade_time, c.pnl) for c in pv.candidates], [("10:00", 20.0)])

    def test_tradovate_fills(self):
        pv = previewed(TV_FILLS_HEAD, [tv_fill("11", "1", "2026-11-30 14:35:10", "Buy", 1, 0.0),
                                       tv_fill("12", "2", "2026-11-30 14:40:10", "Sell", 1, -25610.0),
                                       tv_fill("13", "3", "2026-11-30 15:35:10", "Buy", 1, 25600.0),
                                       tv_fill("14", "4", "2026-11-30 15:40:10", "Sell", 1, 25610.0)], "tradovate_fills")
        self.assertEqual(self.reasons(pv), [(2, "the price isn’t above zero"), (3, "the price isn’t above zero")])
        self.assertEqual([(c.trade_time, c.pnl) for c in pv.candidates], [("02:35", 20.0)])

    def test_tradovate_orders(self):
        pv = previewed(ORDERS_HEAD, ["1,A1,1, Buy,MNQZ6,MNQ,0,1,12/01/2026 09:00:00, Filled",
                                     "2,A1,2, Sell,MNQZ6,MNQ,-25610.0,1,12/01/2026 09:05:00, Filled",
                                     "3,A1,3, Buy,MNQZ6,MNQ,25600.0,1,12/01/2026 10:00:00, Filled",
                                     "4,A1,4, Sell,MNQZ6,MNQ,25610.0,1,12/01/2026 10:05:00, Filled"], "tradovate_orders")
        self.assertEqual(self.reasons(pv), [(2, "the fill price isn’t above zero"), (3, "the fill price isn’t above zero")])
        self.assertEqual([(c.trade_time, c.pnl) for c in pv.candidates], [("10:00", 20.0)])

    def test_tradovate_performance_and_position_history(self):
        pv = previewed(PERFORMANCE_HEAD, [
            "MNQZ6,11,12,1,0.00,25610.00,$20.00,12/01/2026 09:00:00,12/01/2026 09:05:00",
            "MNQZ6,13,14,1,25600.00,-25610.00,$20.00,12/01/2026 09:30:00,12/01/2026 09:35:00",
            "MNQZ6,21,22,1,25600.00,25610.00,$20.00,12/01/2026 10:00:00,12/01/2026 10:05:00"], "tradovate_performance")
        self.assertEqual(self.reasons(pv), [(2, "the buy price isn’t above zero"), (3, "the sell price isn’t above zero")])
        self.assertEqual([(c.trade_time, c.pnl, c.status) for c in pv.candidates], [("10:00", 20.0, ti.NEW)])
        pv = previewed(POSITIONS_HEAD, [
            "A1,MNQZ6,11,12,1,25600.00,0,20.00,12/01/2026 09:00:00,12/01/2026 09:05:00",
            "A1,MNQZ6,21,22,1,25600.00,25610.00,20.00,12/01/2026 10:00:00,12/01/2026 10:05:00"], "tradovate_positions")
        self.assertEqual(self.reasons(pv), [(2, "the sell price isn’t above zero")])
        self.assertEqual([(c.trade_time, c.pnl, c.status) for c in pv.candidates], [("10:00", 20.0, ti.NEW)])


class PerformanceReportNamesNoAccount(unittest.TestCase):
    ROW = "MNQZ6,11,12,1,25600.00,25610.00,$20.00,12/01/2026 10:00:00,12/01/2026 10:05:00"

    def test_the_file_says_so_once(self):
        pv = previewed(PERFORMANCE_HEAD, [self.ROW, self.ROW.replace("11,12", "21,22").replace("10:0", "11:0")],
                       "tradovate_performance")
        self.assertEqual(pv.parsed.notes, [NO_ACCOUNT])
        self.assertEqual([(c.account, c.status) for c in pv.candidates], [("", ti.NEW), ("", ti.NEW)])
        t = ti.read_table(SAMPLES / "tradovate_performance.csv")
        self.assertEqual(ti.preview(t, "tradovate_performance", pc_offset=PC_OFFSET).parsed.notes.count(NO_ACCOUNT), 1)

    def test_not_when_the_file_does_have_an_account_column(self):
        pv = previewed("Account," + PERFORMANCE_HEAD, ["A1," + self.ROW], "tradovate_performance")
        self.assertEqual(pv.parsed.notes, [])
        self.assertEqual([c.account for c in pv.candidates], ["A1"])

    def test_not_for_the_reports_that_name_it(self):
        for name in ("tradovate_fills.csv", "tradovate_orders.csv", "tradovate_position_history.csv"):
            with self.subTest(name):
                t = ti.read_table(SAMPLES / name)
                pv = ti.preview(t, SPECS[name]["fmt"], pc_offset=PC_OFFSET)
                self.assertNotIn(NO_ACCOUNT, pv.parsed.notes)


if __name__ == "__main__":
    unittest.main()
