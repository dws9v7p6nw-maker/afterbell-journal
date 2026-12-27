"""Writes the sample CSV files the import tests read (tests/samples). Run it again after changing a scenario:

    .venv\\Scripts\\python.exe tests\\make_samples.py

One set of made-up trades is written in every format the import knows, laid out exactly like the real exports
(headers, quoting, number and date styles, line endings), so the same trades must come out of each file.
All times below are UTC; Sydney is UTC+11 on these dates, and the "local time" columns Tradovate writes are
produced for a PC on Sydney time (offset +660 minutes).

The trades (what the import must make of them is in EXPECTED):
  T1  long 2 MNQZ6, one fill in, one out, winner                     +$122.00
  T2  short 3 MGCG7, one fill in, one out, loser                     -$126.00
  T3  long 3 MNQZ6, entry filled in two parts (1 + 2), winner         +$69.50
  T4  long MGCG7 scaled in and out: 2, +2, -2, +1, -3 (max 4, 5 traded) +$260.00
  T5  short 1 MNQZ6, out at the entry price, breakeven                  $0.00
  T6  long 1 MGCG7 held over midnight Sydney time, loser              -$15.00
  T7  long 2 MNQZ6, then one sell of 4 that closes it and opens...     +$40.00
  T8  ...short 2 MNQZ6 (the reversal), winner                          +$60.00
  T9  long 1 MNQZ6 on a second account at the same time as T1           +$8.00   (files with an Account column)
  an MGCG7 buy at the end with no exit: a position still open          (Fills and Orders only)

The stop-loss / take-profit samples (tests/samples_sltp, written by sltp_main below) are SYNTHETIC: made up from
Tradovate's documented Orders columns; no real Orders export has been seen. Which order types and statuses a real
file writes, what its Timestamp column means and whether a cancelled order keeps its price are all assumptions
here, so these files prove what the journal does with such a file, not what Tradovate writes. The trades B1 to
B28 and what must be read for each are in BRACKET_ORDERS and EXPECTED_PROTECTION.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

SYNTHETIC = True         # every file this writes is made up; none is, or is copied from, a real export
OUT = Path(__file__).with_name("samples")
OUT_SLTP = Path(__file__).with_name("samples_sltp")
PC_OFFSET = 660          # minutes: Sydney daylight time
A1, A2 = "DEMO-25K-01", "DEMO-50K-02"
DESC = {"MNQ": "Micro E-mini NASDAQ-100", "MGC": "E-Micro Gold"}
TICK = {"MNQ": ("-2", "0", "0.25"), "MGC": ("-1", "0", "0.1")}
POINT = {"MNQ": 2.0, "MGC": 10.0}


def u(text: str) -> datetime:
    return datetime.fromisoformat(text)


# (trade, account, contract, side, qty, price, UTC time)   in the order they happened
FILLS = [
    ("T1", A1, "MNQZ6", "buy", 2, 25600.00, u("2026-11-30 14:35:10")),
    ("T9", A2, "MNQZ6", "buy", 1, 25601.00, u("2026-11-30 14:36:00")),
    ("T9", A2, "MNQZ6", "sell", 1, 25605.00, u("2026-11-30 14:50:00")),
    ("T1", A1, "MNQZ6", "sell", 2, 25630.50, u("2026-11-30 14:52:40")),
    ("T2", A1, "MGCG7", "sell", 3, 3650.0, u("2026-11-30 23:05:00")),
    ("T2", A1, "MGCG7", "buy", 3, 3654.2, u("2026-11-30 23:20:30")),
    ("T3", A1, "MNQZ6", "buy", 1, 25700.25, u("2026-12-01 14:31:02")),
    ("T3", A1, "MNQZ6", "buy", 2, 25700.50, u("2026-12-01 14:31:03")),
    ("T3", A1, "MNQZ6", "sell", 3, 25712.00, u("2026-12-01 14:40:00")),
    ("T4", A1, "MGCG7", "buy", 2, 3660.0, u("2026-12-01 15:00:00")),
    ("T4", A1, "MGCG7", "buy", 2, 3657.0, u("2026-12-01 15:05:00")),
    ("T4", A1, "MGCG7", "sell", 2, 3662.0, u("2026-12-01 15:10:00")),
    ("T4", A1, "MGCG7", "buy", 1, 3659.0, u("2026-12-01 15:12:00")),
    ("T4", A1, "MGCG7", "sell", 3, 3665.0, u("2026-12-01 15:30:00")),
    ("T5", A1, "MNQZ6", "sell", 1, 25800.00, u("2026-12-02 01:10:00")),
    ("T5", A1, "MNQZ6", "buy", 1, 25800.00, u("2026-12-02 01:25:00")),
    ("T6", A1, "MGCG7", "buy", 1, 3670.0, u("2026-12-02 12:50:00")),
    ("T6", A1, "MGCG7", "sell", 1, 3668.5, u("2026-12-02 13:20:00")),
    ("T7", A1, "MNQZ6", "buy", 2, 25900.00, u("2026-12-03 14:30:00")),
    ("T7+T8", A1, "MNQZ6", "sell", 4, 25910.00, u("2026-12-03 14:40:00")),
    ("T8", A1, "MNQZ6", "buy", 2, 25895.00, u("2026-12-03 14:55:00")),
    ("OPEN", A1, "MGCG7", "buy", 1, 3680.0, u("2026-12-04 01:00:00")),
]

# What every file must produce (Sydney time). contracts = biggest position; prices = size-weighted averages.
EXPECTED = {
    "T1": dict(account=A1, symbol="MNQZ6", direction="long", contracts=2, entry=25600.0, exit=25630.5, pnl=122.0,
               date="2026-12-01", time="01:35", exit_time="01:52"),
    "T9": dict(account=A2, symbol="MNQZ6", direction="long", contracts=1, entry=25601.0, exit=25605.0, pnl=8.0,
               date="2026-12-01", time="01:36", exit_time="01:50"),
    "T2": dict(account=A1, symbol="MGCG7", direction="short", contracts=3, entry=3650.0, exit=3654.2, pnl=-126.0,
               date="2026-12-01", time="10:05", exit_time="10:20"),
    "T3": dict(account=A1, symbol="MNQZ6", direction="long", contracts=3, entry=25700.4167, exit=25712.0, pnl=69.5,
               date="2026-12-02", time="01:31", exit_time="01:40"),
    "T4": dict(account=A1, symbol="MGCG7", direction="long", contracts=4, entry=3658.6, exit=3663.8, pnl=260.0,
               date="2026-12-02", time="02:00", exit_time="02:30"),
    "T5": dict(account=A1, symbol="MNQZ6", direction="short", contracts=1, entry=25800.0, exit=25800.0, pnl=0.0,
               date="2026-12-02", time="12:10", exit_time="12:25"),
    "T6": dict(account=A1, symbol="MGCG7", direction="long", contracts=1, entry=3670.0, exit=3668.5, pnl=-15.0,
               date="2026-12-02", time="23:50", exit_time="00:20"),
    "T7": dict(account=A1, symbol="MNQZ6", direction="long", contracts=2, entry=25900.0, exit=25910.0, pnl=40.0,
               date="2026-12-04", time="01:30", exit_time="01:40"),
    "T8": dict(account=A1, symbol="MNQZ6", direction="short", contracts=2, entry=25910.0, exit=25895.0, pnl=60.0,
               date="2026-12-04", time="01:40", exit_time="01:55"),
}


def root(contract: str) -> str:
    return contract[:-2]


def local(t: datetime) -> str:
    return (t + timedelta(minutes=PC_OFFSET)).strftime("%m/%d/%Y %H:%M:%S")


def short_date(t: datetime) -> str:
    d = t + timedelta(minutes=PC_OFFSET)
    return f"{d.month}/{d.day}/{d:%y}"


def price(contract: str, p: float) -> str:
    """The display form Tradovate uses: 2 decimals for MNQ, 1 for gold."""
    return f"{p:.2f}" if root(contract) == "MNQ" else f"{p:.1f}"


def raw(p: float) -> str:
    return repr(float(p))


def money_tv(v: float) -> str:
    """Tradovate's Performance P/L: $22.50, $(400.00), and quoted with a comma from $1,000."""
    text = f"${abs(v):,.2f}"
    text = f"$({abs(v):,.2f})" if v < 0 else text
    return f'"{text}"' if "," in text else text


def write(name: str, lines: list[str], newline: str = "\r\n", bom: bool = False, final: bool = True,
          folder: Path = OUT):
    data = newline.join(lines) + (newline if final and lines else "")
    (folder / name).write_bytes((b"\xef\xbb\xbf" if bom else b"") + data.encode("utf-8"))


def fifo_pairs(fills, lifo: bool = False):
    """(account, contract, qty, entry fill index, exit fill index) the way a broker pairs fills."""
    open_lots: dict[tuple, list[list]] = {}
    pairs = []
    for i, (_t, account, contract, side, qty, _p, _at) in enumerate(fills):
        lots = open_lots.setdefault((account, contract), [])
        left = qty
        while left and lots and lots[0][1] != side:
            lot = lots[-1] if lifo else lots[0]
            take = min(left, lot[2])
            pairs.append((account, contract, take, lot[0], i))
            lot[2] -= take
            left -= take
            if not lot[2]:
                lots.remove(lot)
        if left:
            lots.append([i, side, left])
    return pairs


# ---- stop loss / take profit: SYNTHETIC Orders reports (tests/samples_sltp) -------------------------------------
#
# One order per line: (trade, account, contract, side, qty, type, status, placed, ended, price, fill price).
# `placed` is when the order was sent and `ended` when it filled or was cancelled (UTC). `price` is the limit
# price of a Limit order and the stop price of a Stop; a Market order has none. A bracket's stop and target are
# placed in the second their entry fills and cancelled in the second the trade ends.
#
# Nobody knows yet which of the two times a real report's Timestamp column shows, so each file is written twice:
#   tradovate_orders_brackets.csv              Timestamp = placed
#   tradovate_orders_brackets_cancel_time.csv  Timestamp = ended (the order's last change)
#
#   B1   long 2 MNQZ6: stop cancelled, target filled
#   B2   short 1 MGCG7: stopped out (0.3 of slippage), target cancelled
#   B3   long 3 MNQZ6: three targets (two filled, one cancelled), the last contract closed at the market
#   B4   long 1 MNQZ6: the stop ended at the entry price (moved to break-even)
#   B5   long 2 MGCG7: the stop was replaced by a tighter one (two stop prices)
#   B6   short 1 MNQZ6: a trailing stop, filled in profit
#   B7   long 1 + 1 MGCG7 (scaled in), one stop for both beyond both entries, target filled
#   B8   long MNQZ6 scaled in and out (2, -1, +1, -2): the stop is known, the dollars at risk are not
#   B9   short 3 MGCG7 with a stop for 1 contract only
#   B10  long 2 MNQZ6, a bracket of two legs: both stops filled with slippage, both targets cancelled
#   B11  long 1 MNQZ6 on the first account and, in the same second,
#   B12  long 1 MNQZ6 on the second account, each with its own stop and target
#   B13  long 1 MNQZ6 (December) and, in the same second,
#   B14  long 1 MNQH7 (March), each with its own stop
#   B15  long 1 MGCG7: its stop, plus a rejected stop and a limit order still working when the file was downloaded
#   B16  long 1 MNQZ6 whose stop has a status the journal doesn't know ("Completed")
#   B17  short 1 MGCG7: its stop, plus an order of a type the journal doesn't know ("MIT")
#   B18  long 1 MNQZ6, closed at the market, and 20 seconds later
#   B19  long 1 MNQZ6 again: its stop is placed while B18 could still own it
#   B20  long 1 MGCG7, reversed by one market sell of 2 into
#   B21  short 1 MGCG7, target filled (each side keeps its own bracket)
#   B22  long 1 MNQZ6, stopped out by a stop order for 2 that also opens
#   B23  short 1 MNQZ6 (no stop of its own)
#   B24  long 1 MGCG7 from a limit order that rested 20 minutes; its bracket is timed when that order was placed,
#        and an unrelated sell stop was placed and cancelled while it rested
#   B25  long 1 MNQZ6 with no stop; 10 seconds after it closed, a new entry order was placed with its bracket and
#        abandoned a minute later (never filled)
#   B26  long 1 MGCG7 with no stop, and 55 seconds after it closed
#   B27  long 1 MGCG7, whose stop is timed a minute after B26 ended: placed for B27, or left over from B26?
#   B28  long 1 MNQZ6: stop and target cancelled, plus a nearer limit placed late ("get me out") and cancelled
#        just before the market exit

def at(text: str) -> datetime:
    """'07 13:00:00' -> that day and time in December 2026, UTC."""
    return datetime.fromisoformat(f"2026-12-{text}")


def _market(trade, account, contract, side, qty, when, fill):
    return (trade, account, contract, side, qty, "Market", "Filled", at(when) - timedelta(seconds=1), at(when),
            None, fill)


def _order(trade, account, contract, side, qty, kind, price, placed, ended, status="Canceled", fill=None):
    return (trade, account, contract, side, qty, kind, status, at(placed), at(ended), price, fill)


Z, G, H = "MNQZ6", "MGCG7", "MNQH7"
BRACKET_ORDERS = [
    _market("B1", A1, Z, "buy", 2, "07 13:00:00", 25600.0),
    _order("B1", A1, Z, "sell", 2, "Stop", 25580.0, "07 13:00:00", "07 13:12:30"),
    _order("B1", A1, Z, "sell", 2, "Limit", 25640.0, "07 13:00:00", "07 13:12:30", "Filled", 25640.0),

    _market("B2", A1, G, "sell", 1, "07 14:00:00", 3650.0),
    _order("B2", A1, G, "buy", 1, "Stop", 3655.0, "07 14:00:00", "07 14:09:10", "Filled", 3655.3),
    _order("B2", A1, G, "buy", 1, "Limit", 3640.0, "07 14:00:00", "07 14:09:10"),

    _market("B3", A1, Z, "buy", 3, "07 15:00:00", 25700.0),
    _order("B3", A1, Z, "sell", 3, "Stop", 25680.0, "07 15:00:00", "07 15:21:00"),
    _order("B3", A1, Z, "sell", 1, "Limit", 25720.0, "07 15:00:00", "07 15:06:00", "Filled", 25720.0),
    _order("B3", A1, Z, "sell", 1, "Limit", 25740.0, "07 15:00:00", "07 15:14:00", "Filled", 25740.0),
    _order("B3", A1, Z, "sell", 1, "Limit", 25760.0, "07 15:00:00", "07 15:21:00"),
    _market("B3", A1, Z, "sell", 1, "07 15:21:00", 25745.0),

    _market("B4", A1, Z, "buy", 1, "07 16:00:00", 25800.0),
    _order("B4", A1, Z, "sell", 1, "Stop", 25800.0, "07 16:00:00", "07 16:15:00"),
    _market("B4", A1, Z, "sell", 1, "07 16:15:00", 25812.0),

    _market("B5", A1, G, "buy", 2, "07 17:00:00", 3660.0),
    _order("B5", A1, G, "sell", 2, "Stop", 3655.0, "07 17:00:00", "07 17:02:00"),
    _order("B5", A1, G, "sell", 2, "Stop", 3658.0, "07 17:02:00", "07 17:10:00"),
    _market("B5", A1, G, "sell", 2, "07 17:10:00", 3664.0),

    _market("B6", A1, Z, "sell", 1, "07 18:00:00", 25900.0),
    _order("B6", A1, Z, "buy", 1, "Trailing Stop", 25890.0, "07 18:00:00", "07 18:20:00", "Filled", 25890.0),

    _market("B7", A1, G, "buy", 1, "07 19:00:00", 3670.0),
    _order("B7", A1, G, "sell", 2, "Stop", 3662.0, "07 19:00:00", "07 19:25:00"),
    _order("B7", A1, G, "sell", 2, "Limit", 3680.0, "07 19:00:00", "07 19:25:00", "Filled", 3680.0),
    _market("B7", A1, G, "buy", 1, "07 19:05:00", 3668.0),

    _market("B8", A1, Z, "buy", 2, "07 20:00:00", 26000.0),
    _order("B8", A1, Z, "sell", 2, "Stop", 25985.0, "07 20:00:00", "07 20:20:00"),
    _order("B8", A1, Z, "sell", 1, "Limit", 26010.0, "07 20:00:00", "07 20:05:00", "Filled", 26010.0),
    _market("B8", A1, Z, "buy", 1, "07 20:08:00", 26004.0),
    _market("B8", A1, Z, "sell", 2, "07 20:20:00", 26015.0),

    _market("B9", A1, G, "sell", 3, "08 13:00:00", 3690.0),
    _order("B9", A1, G, "buy", 1, "Stop", 3695.0, "08 13:00:00", "08 13:15:00"),
    _market("B9", A1, G, "buy", 3, "08 13:15:00", 3686.0),

    _market("B10", A1, Z, "buy", 2, "08 14:00:00", 26100.0),
    _order("B10", A1, Z, "sell", 1, "Stop", 26080.0, "08 14:00:00", "08 14:07:30", "Filled", 26079.5),
    _order("B10", A1, Z, "sell", 1, "Stop", 26080.0, "08 14:00:00", "08 14:07:30", "Filled", 26079.0),
    _order("B10", A1, Z, "sell", 1, "Limit", 26120.0, "08 14:00:00", "08 14:07:30"),
    _order("B10", A1, Z, "sell", 1, "Limit", 26140.0, "08 14:00:00", "08 14:07:30"),

    _market("B11", A1, Z, "buy", 1, "08 15:00:00", 26200.0),
    _market("B12", A2, Z, "buy", 1, "08 15:00:00", 26200.0),
    _order("B11", A1, Z, "sell", 1, "Stop", 26180.0, "08 15:00:00", "08 15:10:00"),
    _order("B12", A2, Z, "sell", 1, "Stop", 26190.0, "08 15:00:00", "08 15:08:00"),
    _order("B11", A1, Z, "sell", 1, "Limit", 26240.0, "08 15:00:00", "08 15:10:00", "Filled", 26240.0),
    _order("B12", A2, Z, "sell", 1, "Limit", 26230.0, "08 15:00:00", "08 15:08:00", "Filled", 26230.0),

    _market("B13", A1, Z, "buy", 1, "08 16:00:00", 26300.0),
    _market("B14", A1, H, "buy", 1, "08 16:00:00", 26500.0),
    _order("B13", A1, Z, "sell", 1, "Stop", 26285.0, "08 16:00:00", "08 16:10:00"),
    _order("B14", A1, H, "sell", 1, "Stop", 26480.0, "08 16:00:00", "08 16:10:00"),
    _market("B13", A1, Z, "sell", 1, "08 16:10:00", 26310.0),
    _market("B14", A1, H, "sell", 1, "08 16:10:00", 26512.0),

    _market("B15", A1, G, "buy", 1, "08 17:00:00", 3700.0),
    _order("B15", A1, G, "sell", 1, "Stop", 3694.0, "08 17:00:00", "08 17:12:00"),
    _order("B15", A1, G, "sell", 1, "Stop", 3690.0, "08 17:00:00", "08 17:00:00", "Rejected"),
    _order("B15", A1, G, "sell", 1, "Limit", 3720.0, "08 17:00:00", "08 17:00:00", "Working"),
    _market("B15", A1, G, "sell", 1, "08 17:12:00", 3705.0),

    _market("B16", A1, Z, "buy", 1, "08 18:00:00", 26400.0),
    _order("B16", A1, Z, "sell", 1, "Stop", 26380.0, "08 18:00:00", "08 18:10:00", "Completed"),
    _market("B16", A1, Z, "sell", 1, "08 18:10:00", 26410.0),

    _market("B17", A1, G, "sell", 1, "08 19:00:00", 3710.0),
    _order("B17", A1, G, "buy", 1, "Stop", 3716.0, "08 19:00:00", "08 19:10:00"),
    _order("B17", A1, G, "buy", 1, "MIT", 3700.0, "08 19:00:00", "08 19:10:00"),
    _market("B17", A1, G, "buy", 1, "08 19:10:00", 3706.0),

    _market("B18", A1, Z, "buy", 1, "09 13:00:00", 26500.0),
    _order("B18", A1, Z, "sell", 1, "Stop", 26480.0, "09 13:00:00", "09 13:05:00"),
    _market("B18", A1, Z, "sell", 1, "09 13:05:00", 26510.0),
    _market("B19", A1, Z, "buy", 1, "09 13:05:20", 26505.0),
    _order("B19", A1, Z, "sell", 1, "Stop", 26485.0, "09 13:05:20", "09 13:10:20"),
    _market("B19", A1, Z, "sell", 1, "09 13:10:20", 26512.0),

    _market("B20", A1, G, "buy", 1, "09 14:00:00", 3720.0),
    _order("B20", A1, G, "sell", 1, "Stop", 3714.0, "09 14:00:00", "09 14:10:00"),
    _order("B20", A1, G, "sell", 1, "Limit", 3732.0, "09 14:00:00", "09 14:10:00"),
    _market("B20+B21", A1, G, "sell", 2, "09 14:10:00", 3726.0),
    _order("B21", A1, G, "buy", 1, "Stop", 3732.0, "09 14:10:00", "09 14:22:00"),
    _order("B21", A1, G, "buy", 1, "Limit", 3714.0, "09 14:10:00", "09 14:22:00", "Filled", 3714.0),

    _market("B22", A1, Z, "buy", 1, "09 15:00:00", 26600.0),
    _order("B22+B23", A1, Z, "sell", 2, "Stop", 26580.0, "09 15:00:00", "09 15:09:00", "Filled", 26580.0),
    _market("B23", A1, Z, "buy", 1, "09 15:15:00", 26570.0),

    _order("B24", A1, G, "buy", 1, "Limit", 3740.0, "09 16:00:00", "09 16:20:00", "Filled", 3740.0),
    _order("B24", A1, G, "sell", 1, "Stop", 3734.0, "09 16:00:00", "09 16:30:00"),
    _order("B24", A1, G, "sell", 1, "Limit", 3752.0, "09 16:00:00", "09 16:30:00", "Filled", 3752.0),
    _order("", A1, G, "sell", 1, "Stop", 3730.0, "09 16:10:00", "09 16:11:00"),

    _market("B25", A1, Z, "buy", 1, "09 17:00:00", 26700.0),
    _market("B25", A1, Z, "sell", 1, "09 17:06:00", 26708.0),
    _order("", A1, Z, "buy", 1, "Limit", 26690.0, "09 17:06:10", "09 17:07:10"),
    _order("", A1, Z, "sell", 1, "Stop", 26670.0, "09 17:06:10", "09 17:07:10"),
    _order("", A1, Z, "sell", 1, "Limit", 26730.0, "09 17:06:10", "09 17:07:10"),

    _market("B26", A1, G, "buy", 1, "09 18:00:00", 3760.0),
    _market("B26", A1, G, "sell", 1, "09 18:05:00", 3763.0),
    _market("B27", A1, G, "buy", 1, "09 18:05:55", 3762.0),
    _order("B27", A1, G, "sell", 1, "Stop", 3756.0, "09 18:06:00", "09 18:18:00"),
    _market("B27", A1, G, "sell", 1, "09 18:18:00", 3766.0),

    _market("B28", A1, Z, "buy", 1, "09 19:00:00", 26800.0),
    _order("B28", A1, Z, "sell", 1, "Stop", 26780.0, "09 19:00:00", "09 19:20:00"),
    _order("B28", A1, Z, "sell", 1, "Limit", 26840.0, "09 19:00:00", "09 19:20:00"),
    _order("B28", A1, Z, "sell", 1, "Limit", 26810.0, "09 19:12:00", "09 19:19:50"),
    _market("B28", A1, Z, "sell", 1, "09 19:20:00", 26806.0),
]


def _protected(account, symbol, direction, entry, state, stop=None, targets=(), hit=(), risk=None, check=False):
    return dict(account=account, symbol=symbol, direction=direction, entry=entry, state=state, stop=stop,
                targets=tuple(targets), hit=tuple(hit), risk=risk, check=check)


# What tradovate_orders_brackets.csv must give each trade, worked out by hand from the list above. `entry` is the
# Sydney time of the first opening fill; `state` is the word order_match uses (found, none, moved, several,
# trailing, unclear); `targets` are nearest to the entry first and `hit` those that filled; `risk` is in dollars
# (MNQ $0.50 per 0.25, MGC $1.00 per 0.1); `check` says the take profit needs a look.
EXPECTED_PROTECTION = {
    "B1": _protected(A1, Z, "long", "2026-12-08 00:00:00", "found", 25580.0, [25640.0], [25640.0], 80.0),
    "B2": _protected(A1, G, "short", "2026-12-08 01:00:00", "found", 3655.0, [3640.0], [], 50.0),
    "B3": _protected(A1, Z, "long", "2026-12-08 02:00:00", "found", 25680.0, [25720.0, 25740.0, 25760.0],
                     [25720.0, 25740.0], 120.0),
    "B4": _protected(A1, Z, "long", "2026-12-08 03:00:00", "moved"),
    "B5": _protected(A1, G, "long", "2026-12-08 04:00:00", "several"),
    "B6": _protected(A1, Z, "short", "2026-12-08 05:00:00", "trailing"),
    "B7": _protected(A1, G, "long", "2026-12-08 06:00:00", "found", 3662.0, [3680.0], [3680.0], 140.0),
    "B8": _protected(A1, Z, "long", "2026-12-08 07:00:00", "found", 25985.0, [26010.0], [26010.0]),
    "B9": _protected(A1, G, "short", "2026-12-09 00:00:00", "found", 3695.0),
    "B10": _protected(A1, Z, "long", "2026-12-09 01:00:00", "found", 26080.0, [26120.0, 26140.0], [], 80.0),
    "B11": _protected(A1, Z, "long", "2026-12-09 02:00:00", "found", 26180.0, [26240.0], [26240.0], 40.0),
    "B12": _protected(A2, Z, "long", "2026-12-09 02:00:00", "found", 26190.0, [26230.0], [26230.0], 20.0),
    "B13": _protected(A1, Z, "long", "2026-12-09 03:00:00", "found", 26285.0, risk=30.0),
    "B14": _protected(A1, H, "long", "2026-12-09 03:00:00", "found", 26480.0, risk=40.0),
    "B15": _protected(A1, G, "long", "2026-12-09 04:00:00", "found", 3694.0, risk=60.0),
    "B16": _protected(A1, Z, "long", "2026-12-09 05:00:00", "unclear"),
    "B17": _protected(A1, G, "short", "2026-12-09 06:00:00", "found", 3716.0, risk=60.0),
    "B18": _protected(A1, Z, "long", "2026-12-10 00:00:00", "unclear"),
    "B19": _protected(A1, Z, "long", "2026-12-10 00:05:20", "unclear"),
    "B20": _protected(A1, G, "long", "2026-12-10 01:00:00", "found", 3714.0, [3732.0], [], 60.0),
    "B21": _protected(A1, G, "short", "2026-12-10 01:10:00", "found", 3732.0, [3714.0], [3714.0], 60.0),
    "B22": _protected(A1, Z, "long", "2026-12-10 02:00:00", "found", 26580.0, risk=40.0),
    "B23": _protected(A1, Z, "short", "2026-12-10 02:09:00", "none"),
    "B24": _protected(A1, G, "long", "2026-12-10 03:20:00", "found", 3734.0, [3752.0], [3752.0], 60.0),
    "B25": _protected(A1, Z, "long", "2026-12-10 04:00:00", "unclear", check=True),
    "B26": _protected(A1, G, "long", "2026-12-10 05:00:00", "none"),
    "B27": _protected(A1, G, "long", "2026-12-10 05:05:55", "unclear"),
    "B28": _protected(A1, Z, "long", "2026-12-10 06:00:00", "found", 26780.0, [26810.0, 26840.0], [], 40.0,
                      check=True),
}
# tradovate_orders_brackets_cancel_time.csv proves that Timestamp is each order's last change, which settles four
# trades the other file has to leave open: the stops of B18, B19 and B27 are then timed when their own trade
# ended, and the abandoned bracket after B25 a minute after it (outside the trade, so B25 simply has no stop).
EXPECTED_LAST_CHANGE = dict(
    EXPECTED_PROTECTION,
    B18=_protected(A1, Z, "long", "2026-12-10 00:00:00", "found", 26480.0, risk=40.0),
    B19=_protected(A1, Z, "long", "2026-12-10 00:05:20", "found", 26485.0, risk=40.0),
    B25=_protected(A1, Z, "long", "2026-12-10 04:00:00", "none"),
    B27=_protected(A1, G, "long", "2026-12-10 05:05:55", "found", 3756.0, risk=60.0),
    B28=_protected(A1, Z, "long", "2026-12-10 06:00:00", "found", 26780.0, [26840.0], [], 40.0),
)
# The same file in numbers, counted by hand from BRACKET_ORDERS (one row per order).
BRACKET_COUNTS = dict(orders=96, stops=30, limits=20, not_understood=2, working=1, resting_filled=15)

# tradovate_orders_versions.csv: a report that lists an order once per change. (order, status, Timestamp, stop or
# limit price, fill price) per row; rows that share an order number are one order.
#   V1  long 1 MNQZ6: the stop was moved twice (25580, 25595, 25599) before it was cancelled
#   V2  long 1 MNQZ6: the stop stayed at 25700 (two rows), the target filled (two rows)
VERSION_ROWS = [
    ("v1-in", "buy", "Market", "Filled", "10 13:00:00", None, 25600.0),
    ("v1-stop", "sell", "Stop", "Working", "10 13:00:00", 25580.0, None),
    ("v1-stop", "sell", "Stop", "Working", "10 13:05:00", 25595.0, None),
    ("v1-stop", "sell", "Stop", "Canceled", "10 13:12:00", 25599.0, None),
    ("v1-out", "sell", "Market", "Filled", "10 13:12:00", None, 25620.0),
    ("v2-in", "buy", "Market", "Filled", "10 14:00:00", None, 25720.0),
    ("v2-stop", "sell", "Stop", "Working", "10 14:00:00", 25700.0, None),
    ("v2-target", "sell", "Limit", "Working", "10 14:00:00", 25750.0, None),
    ("v2-stop", "sell", "Stop", "Canceled", "10 14:09:00", 25700.0, None),
    ("v2-target", "sell", "Limit", "Filled", "10 14:09:00", 25750.0, 25750.0),
]
EXPECTED_VERSIONS = {
    "V1": _protected(A1, Z, "long", "2026-12-11 00:00:00", "several"),
    "V2": _protected(A1, Z, "long", "2026-12-11 01:00:00", "found", 25700.0, [25750.0], [25750.0], 40.0),
}
VERSION_COUNTS = dict(orders=6, rows=10, stops=2, limits=1, not_understood=0, working=0)

# tradovate_fills_dst_weekend.csv + tradovate_orders_dst_weekend.csv: a New York PC whose clock went back an hour on
# Sunday 1 Nov 2026 (Sydney's didn't). An order timed between Friday's last fill and Sunday's first one could be on
# either clock.
#   D1   Friday: long 1 MNQZ6, stop cancelled, target filled
#   D2   long 1 MGCZ6 held over the weekend: its target was placed on Sunday, inside the trade on either clock
#   D3   Sunday: long 1 MNQZ6 from a limit order that rested 2 minutes, its bracket timed when that order was placed:
#        one clock puts the bracket at this trade, the other an hour away from it
#   D4   Monday: short 1 MNQZ6, its stop after Sunday's fills, so on the new clock for sure
def day(text: str) -> datetime:
    """'10-30 14:00:00' -> that moment in 2026, UTC."""
    return datetime.fromisoformat(f"2026-{text}")


def _dst(trade, contract, side, kind, placed, ended, price=None, fill=None):
    return (trade, A1, contract, side, 1, kind, "Canceled" if fill is None else "Filled", day(placed), day(ended), price,
            fill)


DST_ORDERS = [
    _dst("D1", Z, "buy", "Market", "10-30 13:59:59", "10-30 14:00:00", fill=25100.0),
    _dst("D1", Z, "sell", "Stop", "10-30 14:00:00", "10-30 14:20:00", 25080.0),
    _dst("D1", Z, "sell", "Limit", "10-30 14:00:00", "10-30 14:20:00", 25130.0, 25130.0),
    _dst("D2", "MGCZ6", "buy", "Market", "10-30 19:29:59", "10-30 19:30:00", fill=3600.0),
    _dst("D2", "MGCZ6", "sell", "Stop", "10-30 19:30:00", "11-02 02:00:00", 3590.0),
    _dst("D2", "MGCZ6", "sell", "Limit", "11-01 23:05:00", "11-02 02:00:00", 3630.0),
    _dst("D3", Z, "buy", "Limit", "11-01 23:28:00", "11-01 23:30:00", 25200.0, 25200.0),
    _dst("D3", Z, "sell", "Stop", "11-01 23:28:00", "11-01 23:45:00", 25185.0),
    _dst("D3", Z, "sell", "Market", "11-01 23:44:59", "11-01 23:45:00", fill=25212.0),
    _dst("D4", Z, "sell", "Market", "11-02 00:59:59", "11-02 01:00:00", fill=25250.0),
    _dst("D4", Z, "buy", "Stop", "11-02 01:00:00", "11-02 01:10:00", 25262.0),
    _dst("D4", Z, "buy", "Market", "11-02 01:09:59", "11-02 01:10:00", fill=25240.0),
    _dst("D2", "MGCZ6", "sell", "Market", "11-02 01:59:59", "11-02 02:00:00", fill=3615.0),
]
FIRST_DST_ORDER = 740000000100
EXPECTED_DST = {   # Sydney time, UTC+11 all along
    "D1": _protected(A1, Z, "long", "2026-10-31 01:00:00", "found", 25080.0, [25130.0], [25130.0], 40.0),
    "D2": _protected(A1, "MGCZ6", "long", "2026-10-31 06:30:00", "found", 3590.0, [3630.0], [], 100.0),
    "D3": _protected(A1, Z, "long", "2026-11-02 10:30:00", "unclear"),
    "D4": _protected(A1, Z, "short", "2026-11-02 12:00:00", "found", 25262.0, risk=24.0),
}

# generic_trades_sltp.csv and generic_trades_sltp_bad.csv: a file of finished trades with a stop loss column and four
# take profit columns. (contract, direction, size, opened, closed, entry, exit, P/L, SL, TP, TP2, TP3, TP4) per row, in
# Sydney time on 14 Dec 2026, every cell as written.
GENERIC_ROWS = [
    (Z, "Long", 2, "09:00:00", "09:20:00", "25600", "25640", "160", "25580", "25640", "25660", "25700", "25800"),   # G1
    (G, "Short", 1, "10:00:00", "10:10:00", "3650", "3655.3", "-53", "3655", "3640", "", "", ""),  # G2: stopped out
    (Z, "Long", 1, "11:00:00", "11:10:00", "25700", "25710", "20", "", "", "25720", "", ""),       # G3: no stop, TP2 alone
    (Z, "Short", 1, "12:00:00", "12:10:00", "25800", "25790", "20", "0", "0.00", "", "", ""),      # G4: 0 means none
    (Z, "Long", 1, "13:00:00", "13:10:00", "26000", "26020", "40", "25980", "26020", "", "", ""),  # G5: two rows,
    (Z, "Long", 1, "13:00:00", "13:20:00", "26000", "26040", "80", "25980", "26040", "", "", ""),  # one trade of 2
]
GENERIC_BAD_ROWS = [
    (Z, "Long", 1, "09:00:00", "09:20:00", "25600", "25640", "80", "25620", "25640", "", "", ""),      # 2 X1: above a long
    (Z, "Short", 1, "10:00:00", "10:10:00", "25600", "25590", "20", "25580", "25620", "25570", "", ""),   # 3 X2: wrong
    (Z, "Long", 1, "11:00:00", "11:10:00", "25600", "25610", "20", "none", "abc", "25640", "", ""),    # 4 X3: text
    (Z, "Long", 1, "12:00:00", "12:10:00", "25600", "25610", "20", "-25580", "", "", "", ""),          # 5 X4: negative
    (Z, "Long", 1, "13:00:00", "13:10:00", "25600", "25610", "20", "20", "40", "", "", ""),            # 6 X5: distances
    (Z, "Long", 1, "14:00:00", "14:10:00", "25600", "25610", "20", "25580", "", "", "", ""),           # 7 X6: one trade,
    (Z, "Long", 1, "14:00:00", "14:20:00", "25600", "25620", "40", "25590", "", "", "", ""),           # 8 two stops
    (Z, "Long", 1, "15:00:00", "15:10:00", "25600", "25610", "20", "25580", "", "", "", ""),           # 9 X7: one trade,
    (Z, "Long", 1, "15:00:00", "15:20:00", "25600", "25620", "40", "", "", "", "", ""),                # 10 one stop
    (Z, "Long", 1, "16:00:00", "16:30:00", "25600", "25610", "", "25580", "25640", "", "", ""),        # 11 X8 and X9:
    (Z, "Short", 1, "16:10:00", "16:40:00", "25605", "25600", "", "25625", "25580", "", "", ""),       # 12 they overlap
    (Z, "Long", 1, "17:00:00", "17:10:00", "25600", "25610", "20", "25600", "", "", "", ""),           # 13 X10: at entry
]


def _stated(contract, direction, when, state, stop=None, targets=(), risk=None, check=False):
    return _protected(A1, contract, direction, f"2026-12-14 {when}:00", state, stop, targets, (), risk, check)


EXPECTED_GENERIC = {   # worked out by hand, like EXPECTED_PROTECTION
    "G1": _stated(Z, "long", "09:00", "found", 25580.0, [25640.0, 25660.0, 25700.0, 25800.0], 80.0),
    "G2": _stated(G, "short", "10:00", "found", 3655.0, [3640.0], 50.0),
    "G3": _stated(Z, "long", "11:00", "none", targets=[25720.0]),
    "G4": _stated(Z, "short", "12:00", "none"),
    "G5": _stated(Z, "long", "13:00", "found", 25980.0, [26020.0, 26040.0], 80.0),
}
EXPECTED_GENERIC_BAD = {
    "X1": _stated(Z, "long", "09:00", "unclear", targets=[25640.0]),
    "X2": _stated(Z, "short", "10:00", "unclear", targets=[25570.0]),
    "X3": _stated(Z, "long", "11:00", "unclear", targets=[25640.0], check=True),
    "X4": _stated(Z, "long", "12:00", "unclear"),
    "X5": _stated(Z, "long", "13:00", "unclear", check=True),
    "X6": _stated(Z, "long", "14:00", "several"),
    "X7": _stated(Z, "long", "15:00", "found", 25580.0),
    "X8": _stated(Z, "long", "16:00", "unclear"),
    "X9": _stated(Z, "short", "16:30", "unclear"),
    "X10": _stated(Z, "long", "17:00", "unclear"),
}

ORDERS_HEAD = ("orderId,Account,Order ID,B/S,Contract,Product,Product Description,avgPrice,filledQty,Fill Time,"
               "lastCommandId,Status,_priceFormat,_priceFormatType,_tickSize,spreadDefinitionId,Version ID,Timestamp,"
               "Date,Quantity,Text,Type,Limit Price,Stop Price,decimalLimit,decimalStop,Filled Qty,Avg Fill Price,"
               "decimalFillAvg,Venue,Notional Value,Currency")
FILLS_HEAD = ("_id,_orderId,_contractId,_timestamp,_tradeDate,_action,_qty,_price,_active,_accountId,Fill ID,Order ID,"
              "Timestamp,Date,Account,B/S,Quantity,Price,_priceFormat,_priceFormatType,_tickSize,Contract,Product,"
              "Product Description,commission")
FIRST_BRACKET_ORDER = 710000000100   # order numbers go up by 7; an order's fill has its number plus 1


def clock(t: datetime, offset: int) -> str:
    """A UTC time as a PC `offset` minutes ahead of UTC writes it."""
    return (t + timedelta(minutes=offset)).strftime("%m/%d/%Y %H:%M:%S")


def clock_date(t: datetime, offset: int) -> str:
    d = t + timedelta(minutes=offset)
    return f"{d.month}/{d.day}/{d:%y}"


def order_line(number: int, version: int, account, contract, side, qty, kind, status, stamp: datetime,
               filled_at: datetime | None, level, fill, offset: int = PC_OFFSET, stamp_offset: int | None = None):
    """One row of an Orders report. `stamp` goes in Timestamp and `filled_at` in Fill Time (UTC, written on a PC
    `offset` minutes ahead; `stamp_offset` puts the Timestamp column alone on another clock). `level` is the limit
    price of a Limit order and the stop price of anything with "Stop" in its type; what a real report writes for
    other types isn't known, so an MIT order's price is put under Limit Price."""
    r = root(contract)
    stop = level is not None and "Stop" in kind
    limit = level is not None and not stop
    done = fill is not None
    notional = f"{fill * qty * POINT[r]:,.2f}" if done else ""
    return ",".join([
        str(number), account, str(number), " Buy" if side == "buy" else " Sell", contract, r, DESC[r],
        raw(fill) if done else "", str(qty) if done else "", clock(filled_at, offset) if done else "", str(number),
        f" {status}", *TICK[r], "", str(version), clock(stamp, offset if stamp_offset is None else stamp_offset),
        clock_date(stamp, offset), str(qty), "Tradingview", f" {kind}",
        price(contract, level) if limit else "", price(contract, level) if stop else "",
        raw(level) if limit else "", raw(level) if stop else "",
        str(qty) if done else "", price(contract, fill) if done else "", raw(fill) if done else "", "",
        f'"{notional}"' if "," in notional else notional, "USD"])


def bracket_orders(timestamp: str, first: int = FIRST_BRACKET_ORDER, days: int = 0, offset: int = PC_OFFSET,
                   stamp_offset: int | None = None) -> list[str]:
    """BRACKET_ORDERS as an Orders report. `timestamp` says what the Timestamp column shows: "placed" or "ended"."""
    rows = [ORDERS_HEAD]
    for i, (_t, account, contract, side, qty, kind, status, placed, ended, level, fill) in enumerate(BRACKET_ORDERS):
        shift = timedelta(days=days)
        stamp = (placed if timestamp == "placed" else ended) + shift
        rows.append(order_line(first + i * 7, first + i * 7, account, contract, side, qty, kind, status, stamp,
                               ended + shift, level, fill, offset, stamp_offset))
    return rows


def bracket_fills(orders: list | None = None, first: int = FIRST_BRACKET_ORDER) -> list[str]:
    """The fills of `orders` (BRACKET_ORDERS) as a Fills report: one fill per filled order, oldest first."""
    rows = [FILLS_HEAD]
    filled = [(o[8], i, o) for i, o in enumerate(BRACKET_ORDERS if orders is None else orders) if o[10] is not None]
    for n, (when, i, (_t, account, contract, side, qty, _kind, _status, _placed, _ended, _level, fill)) in \
            enumerate(sorted(filled, key=lambda x: (x[0], x[1]))):
        r = root(contract)
        number = first + i * 7
        rows.append(",".join([
            str(number + 1), str(number), "4470324" if contract == Z else "4470911" if r == "MGC" else "4471502",
            when.strftime("%Y-%m-%d %H:%M:%S") + f".{(n * 137) % 1000:03d}Z", when.strftime("%Y-%m-%d"),
            "0" if side == "buy" else "1", str(qty), raw(fill), "true", "1000001" if account == A1 else "1000002",
            str(number + 1), str(number), clock(when, PC_OFFSET), clock_date(when, PC_OFFSET), account,
            " Buy" if side == "buy" else " Sell", str(qty), price(contract, fill), *TICK[r], contract, r, DESC[r],
            raw(0.52 * qty)]))
    return rows


def new_york(t: datetime) -> int:
    """New York's clock at a UTC time around 1 Nov 2026, in minutes: it went from UTC-4 to UTC-5 that Sunday."""
    return -240 if t < datetime(2026, 11, 1, 6) else -300


def dst_orders() -> list[str]:
    """DST_ORDERS as an Orders report downloaded on a New York PC: every time as that PC's clock showed it."""
    rows = [ORDERS_HEAD]
    for i, (_t, account, contract, side, qty, kind, status, placed, ended, level, fill) in enumerate(DST_ORDERS):
        number = FIRST_DST_ORDER + i * 7
        rows.append(order_line(number, number, account, contract, side, qty, kind, status, placed, ended, level, fill,
                               new_york(ended), new_york(placed)))
    return rows


def version_orders() -> list[str]:
    numbers: dict[str, int] = {}
    rows = [ORDERS_HEAD]
    for n, (name, side, kind, status, when, level, fill) in enumerate(VERSION_ROWS):
        number = numbers.setdefault(name, 730000000100 + len(numbers) * 7)
        stamp = at(when) - timedelta(seconds=1 if kind == "Market" else 0)
        rows.append(order_line(number, 730000009000 + n, A1, Z, side, 1, kind, status, stamp, at(when), level, fill))
    return rows


def generic_rows(trades: list) -> list[str]:
    rows = ["Account,Instrument,Direction,Size,Opened,Closed,Entry Price,Exit Price,Net P/L,SL,TP,TP2,TP3,TP4"]
    for contract, direction, size, opened, closed, *cells in trades:
        rows.append(",".join([A1, contract, direction, str(size), f"2026-12-14 {opened}", f"2026-12-14 {closed}", *cells]))
    return rows


def sltp_main():
    """The SYNTHETIC stop-loss / take-profit samples."""
    OUT_SLTP.mkdir(exist_ok=True)

    def save(name: str, rows: list[str]):
        write(name, rows, folder=OUT_SLTP)

    save("tradovate_fills_brackets.csv", bracket_fills())
    save("tradovate_orders_brackets.csv", bracket_orders("placed"))
    save("tradovate_orders_brackets_cancel_time.csv", bracket_orders("ended"))
    save("tradovate_orders_versions.csv", version_orders())
    # the Timestamp column in UTC while Fill Time is on the PC's clock: the report can't be trusted for times
    save("tradovate_orders_utc_timestamp.csv", bracket_orders("placed", stamp_offset=0))
    # the same report downloaded on a PC in UTC-5 (for the two-file import: its clock is worked out from the fills)
    save("tradovate_orders_utc_minus_5.csv", bracket_orders("placed", offset=-300))
    # the same orders a week later under other order numbers: nothing in it belongs to tradovate_fills_brackets.csv
    save("tradovate_orders_other_week.csv", bracket_orders("placed", first=720000000100, days=7))
    save("tradovate_fills_dst_weekend.csv", bracket_fills(DST_ORDERS, FIRST_DST_ORDER))
    save("tradovate_orders_dst_weekend.csv", dst_orders())
    save("generic_trades_sltp.csv", generic_rows(GENERIC_ROWS))
    save("generic_trades_sltp_bad.csv", generic_rows(GENERIC_BAD_ROWS))
    print(f"wrote {len(list(OUT_SLTP.iterdir()))} files to {OUT_SLTP}")


def main():
    OUT.mkdir(exist_ok=True)
    fill_id = {i: 700000000101 + i * 7 for i in range(len(FILLS))}
    order_id = {i: 700000000100 + i * 7 for i in range(len(FILLS))}

    # ---- Tradovate: Fills -----------------------------------------------------------------------------------
    head = ("_id,_orderId,_contractId,_timestamp,_tradeDate,_action,_qty,_price,_active,_accountId,Fill ID,Order ID,"
            "Timestamp,Date,Account,B/S,Quantity,Price,_priceFormat,_priceFormatType,_tickSize,Contract,Product,"
            "Product Description,commission")
    rows = [head]
    for i, (_t, account, contract, side, qty, p, at) in enumerate(FILLS):
        r = root(contract)
        rows.append(",".join([
            str(fill_id[i]), str(order_id[i]), "4470324" if r == "MNQ" else "4470911",
            at.strftime("%Y-%m-%d %H:%M:%S") + f".{(i * 137) % 1000:03d}Z", at.strftime("%Y-%m-%d"),
            "0" if side == "buy" else "1", str(qty), raw(p), "true", "1000001" if account == A1 else "1000002",
            str(fill_id[i]), str(order_id[i]), local(at), short_date(at), account, " Buy" if side == "buy" else " Sell",
            str(qty), price(contract, p), *TICK[r], contract, r, DESC[r], raw(0.52 * qty)]))
    fills_rows = list(rows)
    rows.insert(4, "")                                                      # an empty row
    rows.insert(9, rows[2].replace(str(fill_id[1]), "700000009999").replace(",true,", ",false,"))  # an inactive fill
    rows.append(",".join(["700000008888", "700000008887", "4470324", "2026-12-04 02:00:00.000Z", "2026-12-04", "0", "",
                          "25900.0", "true", "1000001", "700000008888", "700000008887", "12/04/2026 13:00:00",
                          "12/4/26", A1, " Buy", "", "25900.00", "-2", "0", "0.25", "MNQZ6", "MNQ", DESC["MNQ"],
                          "0.0"]))                                          # malformed: no quantity
    rows.append("700000007777,this row,is cut short")                       # malformed: too few columns
    write("tradovate_fills.csv", rows)
    write("tradovate_fills_first_two_days.csv", fills_rows[:10])            # T1, T9, T2, T3: for the "import twice" test

    # ---- Tradovate: Orders (one row per order; unfilled ones are listed too) ------------------------------------
    head = ("orderId,Account,Order ID,B/S,Contract,Product,Product Description,avgPrice,filledQty,Fill Time,"
            "lastCommandId,Status,_priceFormat,_priceFormatType,_tickSize,spreadDefinitionId,Version ID,Timestamp,Date,"
            "Quantity,Text,Type,Limit Price,Stop Price,decimalLimit,decimalStop,Filled Qty,Avg Fill Price,"
            "decimalFillAvg,Venue,Notional Value,Currency")
    rows = [head]
    for i, (_t, account, contract, side, qty, p, at) in enumerate(FILLS):
        r = root(contract)
        oid = str(order_id[i])
        notional = f"{p * qty * POINT[r]:,.2f}"
        rows.append(",".join([
            oid, account, oid, " Buy" if side == "buy" else " Sell", contract, r, DESC[r], raw(p), str(qty), local(at),
            oid, " Filled", *TICK[r], "", oid, local(at - timedelta(seconds=1)), short_date(at), str(qty),
            "Tradingview", " Market", "", "", "", "", str(qty), price(contract, p), raw(p), "",
            f'"{notional}"' if "," in notional else notional, "USD"]))
        if i == 0:   # the bracket's stop, cancelled when the target filled: not an execution
            rows.append(",".join([
                "700000000050", account, "700000000050", " Sell", contract, r, DESC[r], "", "", "", "700000000050",
                " Canceled", *TICK[r], "", "700000000050", local(at), short_date(at), str(qty), "Tradingview", " Stop",
                "", "25580.00", "", "25580.0", "", "", "", "", "", "USD"]))
    rows.append(",".join(["700000008887", A1, "700000008887", " Hold", "MNQZ6", "MNQ", DESC["MNQ"], "25900.0", "1",
                          "12/04/2026 13:00:00", "700000008887", " Filled", "-2", "0", "0.25", "", "700000008887",
                          "12/04/2026 13:00:00", "12/4/26", "1", "Chart", " Market", "", "", "", "", "1", "25900.00",
                          "25900.0", "", '"51,800.00"', "USD"]))           # malformed: side isn't Buy or Sell
    write("tradovate_orders.csv", rows)

    # ---- Tradovate: Performance (FIFO pairs; no account column, so one account per file) -------------------------
    one = [f for f in FILLS if f[1] == A1 and f[0] != "OPEN"]
    ids = {i: 700000000101 + FILLS.index(f) * 7 for i, f in enumerate(one)}
    rows = ["symbol,_priceFormat,_priceFormatType,_tickSize,buyFillId,sellFillId,qty,buyPrice,sellPrice,pnl,"
            "boughtTimestamp,soldTimestamp,duration"]
    for _account, contract, qty, a, b in fifo_pairs(one):
        buy, sell = (a, b) if one[a][3] == "buy" else (b, a)
        r = root(contract)
        pnl = (one[sell][5] - one[buy][5]) * qty * POINT[r]
        seconds = int(abs((one[b][6] - one[a][6]).total_seconds()))
        dur = (f"{seconds // 60}min " if seconds >= 60 else "") + f"{seconds % 60}sec"
        rows.append(",".join([contract, *TICK[r], str(ids[buy]), str(ids[sell]), str(qty), price(contract, one[buy][5]),
                              price(contract, one[sell][5]), money_tv(pnl), local(one[buy][6]), local(one[sell][6]),
                              dur]))
    rows.append("MESZ6,-2,0,0.25,700000006661,700000006662,1,6900.00,6905.00,$25.00,not a time,"
                "12/04/2026 13:05:00,5sec")       # malformed: unreadable time (of a contract nothing else trades)
    write("tradovate_performance.csv", rows)

    # ---- Tradovate: Position History (the same pairs, with the account) -------------------------------------------
    closed = [f for f in FILLS if f[0] != "OPEN"]
    ids = {i: 700000000101 + FILLS.index(f) * 7 for i, f in enumerate(closed)}
    rows = ["Position ID,Timestamp,Trade Date,Net Pos,Net Price,Bought,Avg. Buy,Sold,Avg. Sell,Account,Contract,Product,"
            "Product Description,_priceFormat,_priceFormatType,_tickSize,Pair ID,Buy Fill ID,Sell Fill ID,Paired Qty,"
            "Buy Price,Sell Price,P/L,Currency,Bought Timestamp,Sold Timestamp"]
    for n, (account, contract, qty, a, b) in enumerate(fifo_pairs(closed)):
        buy, sell = (a, b) if closed[a][3] == "buy" else (b, a)
        r = root(contract)
        pnl = (closed[sell][5] - closed[buy][5]) * qty * POINT[r]
        rows.append(",".join([
            "700000000900", local(closed[b][6]), closed[b][6].strftime("%Y-%m-%d"), "0", "", "9", "0.00", "9", "0.00",
            account, contract, r, DESC[r], *TICK[r], str(700000000950 + n), str(ids[buy]), str(ids[sell]), str(qty),
            price(contract, closed[buy][5]), price(contract, closed[sell][5]), f"{pnl:.2f}", "USD",
            local(closed[buy][6]), local(closed[sell][6])]))
    bad = rows[1].split(",")                                                # malformed: no quantity
    bad[16], bad[17], bad[18], bad[19] = "700000000999", "700000006671", "700000006672", ""
    bad[1], bad[24], bad[25] = "12/04/2026 13:05:00", "12/04/2026 13:00:00", "12/04/2026 13:05:00"   # within no trade
    rows.append(",".join(bad))
    write("tradovate_position_history.csv", rows)

    # ---- DeepCharts: Strategy Report export (root symbols, signed quantity, local wall-clock, LIFO rows) -----------
    rows = ["Symbol;Quantity;Entry DT;Entry Price;Exit DT;Exit Price;ProfitLoss"]

    def g(v: float) -> str:
        return f"{v:.10f}".rstrip("0").rstrip(".")

    paired = []
    for _account, contract, qty, a, b in fifo_pairs(one, lifo=True):
        r = root(contract)
        long = one[a][3] == "buy"
        pnl = (one[b][5] - one[a][5]) * qty * POINT[r] * (1 if long else -1)
        ea = one[a][6] + timedelta(minutes=PC_OFFSET)
        xb = one[b][6] + timedelta(minutes=PC_OFFSET)
        paired.append((ea, a, ";".join([r, str(qty if long else -qty), ea.strftime("%Y-%m-%d %H:%M:%S"), g(one[a][5]),
                                        xb.strftime("%Y-%m-%d %H:%M:%S") + f".{(b * 137) % 1000:03d}", g(one[b][5]),
                                        g(pnl)])))
    rows += [line for _ea, _a, line in sorted(paired, key=lambda x: (x[0], x[1]))]
    rows.insert(3, "")                                                      # an empty row
    rows.append("MNQ;two;2026-12-04 13:00:00;25900;2026-12-04 13:05:00.000;25905;10")   # malformed: quantity
    write("deepcharts.csv", rows)
    # the layout DeepCharts used before (never seen as a real file): must go to the column mapping, not be guessed
    write("deepcharts_old_layout.csv", ["Symbol;DT;Quantity;Entry;Exit;ProfitLoss",
                                        "MNQ;2026-12-01 01:35:10;2;25600;25630.5;122"])

    # ---- Generic 1: one finished trade per row. BOM, day-first dates, $ and thousands commas, quoted cells --------
    rows = ["Account,Instrument,Direction,Size,Opened,Closed,Entry Price,Exit Price,Net P/L,Comment"]
    by_trade: dict[str, list] = {}
    for f in FILLS:
        for key in f[0].split("+"):
            by_trade.setdefault(key, []).append(f)
    for key, e in EXPECTED.items():
        fs = by_trade[key]
        opened = min(f[6] for f in fs) + timedelta(minutes=PC_OFFSET)
        closed_at = max(f[6] for f in fs) + timedelta(minutes=PC_OFFSET)
        rows.append(",".join([
            e["account"], e["symbol"], "Long" if e["direction"] == "long" else "Short", str(e["contracts"]),
            opened.strftime("%d/%m/%Y %H:%M:%S"), closed_at.strftime("%d/%m/%Y %H:%M:%S"),
            f'"{e["entry"]:,.4f}"', f'"{e["exit"]:,.4f}"',
            ("(${:,.2f})".format(-e["pnl"]) if e["pnl"] < 0 else "${:,.2f}".format(e["pnl"])), "made up"]))
    rows.insert(5, ",,,,,,,,,")                                             # an empty row (only separators)
    # malformed: no such date. A contract nothing else in the file trades, so no trade is short of this row
    rows.append(f"{A1},MESZ6,Long,1,31/31/2026 10:00:00,31/31/2026 10:05:00,\"6,900.00\",\"6,905.00\",$25.00,bad date")
    write("generic_trades.csv", rows, bom=True)

    # ---- Generic 2: one fill per row. Semicolons, decimal commas, date and time in separate columns, LF endings ----
    rows = ["Konto;Symbol;Seite;Menge;Datum;Uhrzeit;Kurs;Ordernummer"]
    for i, (_t, account, contract, side, qty, p, at) in enumerate(FILLS):
        at_local = at + timedelta(minutes=PC_OFFSET)
        rows.append(";".join([account, contract, "Buy" if side == "buy" else "Sell", str(qty),
                              at_local.strftime("%d.%m.%Y"), at_local.strftime("%H:%M:%S"),
                              f"{p:.2f}".replace(".", ","), str(order_id[i])]))
    rows.append(f"{A1};MNQZ6;Hold;1;04.12.2026;13:00:00;25900,00;700000008887")   # malformed: not buy or sell
    write("generic_fills_semicolon.csv", rows, newline="\n")

    # ---- Files that can't be imported as they are ---------------------------------------------------------------------
    write("empty.csv", [])
    write("only_blank_lines.csv", ["", "   ", ",,,", ""])
    write("header_only.csv", [head])
    write("wrong_format_bank_statement.csv", [
        "Date,Description,Debit,Credit,Balance",
        "01/12/2026,COFFEE SHOP SYDNEY,4.50,,1020.11",
        "02/12/2026,SALARY,,2500.00,3520.11",
    ])
    write("tradovate_cash_history.csv", [
        "Account,Transaction ID,Timestamp,Date,Delta,Amount,Cash Change Type,Currency,Contract",
        f'{A1},9000001,11/30/2026 12:00:00,11/30/26,"25,000.00","25,000.00", Fund Transaction,USD,',
        f'{A1},9000002,12/01/2026 01:35:10,12/1/26,-1.04,"24,998.96", Commission,USD,MNQZ6',
    ])
    (OUT / "not_a_csv.csv").write_bytes(b"PK\x03\x04\x14\x00\x06\x00\x08\x00\x00\x00!\x00 this is really a spreadsheet")
    (OUT / "one_column.csv").write_bytes(b"just some text\r\nwith no separators at all\r\n")
    print(f"wrote {len(list(OUT.iterdir()))} files to {OUT}")
    sltp_main()


if __name__ == "__main__":
    main()
