"""Positions: the one walk that turns fills into trades, from flat to flat again. The fill review and every CSV import use
it (fill_review.RoundTrip and trade_import.Candidate are Positions), so the same fills are the same trades whichever way they
came in.

Pure: no Qt, no database, no file. It imports nothing of the journal but config, so every other module can use it.
What each source knows better than this module stays with that source: which fills belong to one account and contract,
the order they happened in, what makes a trade doubtful, the fills' keys and how prices are rounded.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace

EPS = 1e-9   # quantities closer than this are the same: 0.7 + 0.1 isn't quite 0.8 to a computer


@dataclass
class Position:
    """One trade. A fill here is anything with a side, qty, signed_qty, price, symbol, root and key."""
    account: str                 # "" when the source doesn't say
    symbol: str                  # the contract as its first fill writes it
    root: str                    # "MGC"
    direction: str               # "long" / "short"
    entries: list = field(default_factory=list)   # the fills that opened it or added to it, oldest first
    exits: list = field(default_factory=list)     # the fills that closed it or part of it, oldest first
    contracts: float = 0.0       # the biggest position held
    complete: bool = False       # flat again
    # (fill, whether it opened or added), oldest first: the fills as they were given to walk(), so one that reversed the
    # position is here whole, in both trades, while `entries` and `exits` hold each trade's own part of it.
    steps: list = field(default_factory=list, repr=False, compare=False)

    @property
    def traded(self) -> float:
        """Everything that opened it: more than `contracts` when it was scaled in and out."""
        return sum(f.qty for f in self.entries)


def average(fills: list) -> float | None:
    """The size-weighted average price, not rounded."""
    total = sum(f.qty for f in fills)
    return sum(f.qty * f.price for f in fills) / total if total else None


def _part(f, qty: float, suffix: str):
    """Part of a fill that both closed one position and opened the next (a reversal). Fills are saved under these keys,
    so the endings must never change: a trade saved before would look new."""
    return replace(f, qty=qty, key=f.key + suffix)


def walk(fills: list, kind: type[Position] = Position, account: str = "", noise: float = EPS) -> list:
    """One account's fills in one contract, oldest first and taken as starting from flat -> its positions (`kind`),
    oldest first. Every fill belongs to the position that is open when it happens, whichever order it came from: adding
    makes it bigger, closing part leaves it open, and a fill bigger than what is held closes it and opens the next the
    other way. Only the last can be left open (not complete).

    `noise`: a fill is only split in two when more than this is left of it once the position is closed."""
    out: list = []
    held, current = 0.0, None

    def opened(f, whole):
        new = kind(account, f.symbol, f.root, "long" if f.side == "buy" else "short", [f], contracts=f.qty)
        new.steps.append((whole, True))
        out.append(new)
        return new, f.signed_qty

    for f in fills:
        if current is None:
            current, held = opened(f, f)
        elif (held > 0) == (f.signed_qty > 0):
            held += f.signed_qty
            current.entries.append(f)
            current.steps.append((f, True))
            current.contracts = max(current.contracts, abs(held))
        else:
            closing = min(f.qty, abs(held))
            leftover = f.qty - closing
            held += closing if held < 0 else -closing
            current.exits.append(_part(f, closing, "/close") if leftover > noise else f)
            current.steps.append((f, False))
            if abs(held) < EPS:
                current.complete = True
                current, held = None, 0.0
                if leftover > EPS:
                    current, held = opened(_part(f, leftover, "/open"), f)
    return out
