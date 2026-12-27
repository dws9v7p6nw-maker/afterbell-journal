"""Finding a trade's stop loss and take profit when they are missing. One place decides what is still missing, tries the
ways of finding it in order, and judges every value the same way, whichever of them found it.

1. Your orders: the Orders table, and the order labels on the chart where the page has them as text. What passes the
   check is offered like any other value.
2. The price labels on the screenshot, read on this PC. They can belong to a drawing, so they prove nothing: what passes
   the check is only suggested, until you accept or change it.

Pure: no Qt, no database, no file.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace

from config import fmt_num
from positions import EPS
from trade_exits import TARGET as HIT
from tracking import Target, Track, distinct, same

ENTRY, STOP, TARGET, RISK = "entry_price", "stop_price", "target_price", "risk_amount"    # the columns of a trade
MORE = "more_targets"     # a take profit for contracts that the trade's own don't cover: kept with it, but no column
NAMES = {ENTRY: "entry price", STOP: "stop loss", TARGET: "take profit", MORE: "another take profit"}
ORDERS, LABELS, SCREENSHOT = "orders", "order labels", "screenshot"   # the methods, in the order they are tried
FOUND_BY = {ORDERS: "From your orders", LABELS: "From the order labels on the chart"}
# What became of a suggestion (Suggestion.answer)
PENDING, CONFIRMED, YOURS, DISMISSED = "", "screenshot (confirmed)", "yours", "dismissed"
TO_CONFIRM = "from screenshot, confirm"

# How near the fills an entry label has to be to be this trade's, and how far from the entry a stop or target can be, as
# parts of the price: for the futures in CONTRACT_SPECS (2 and 120 points of gold), and for anything else (crypto, say).
FUTURES, OTHERS = (0.0005, 0.03), (0.005, 0.5)


# ---- shapes ----------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Value:
    field: str
    price: float
    qty: float | None = None
    parts: tuple[float, ...] = ()        # the prices it is the average of, if it is one


@dataclass(frozen=True)
class Reading:
    """What one method found."""
    method: str
    values: tuple[Value, ...] = ()
    why: dict[str, str] = field(default_factory=dict)    # field -> why there is nothing, or not all of it
    long: bool | None = None             # which way it says the trade went


@dataclass(frozen=True)
class Case:
    """What is known of the trade for certain: its fills, or what you typed."""
    long: bool | None = None
    fills: tuple[float, ...] = ()        # the price of each entry fill, the first one first
    entry: float | None = None           # the average
    size: float | None = None            # the most contracts held
    tick: float | None = None
    ended: tuple[float, ...] = ()        # where the stop has been that isn't where it started (Track.not_first)
    targets: tuple[float, ...] = ()      # the take profits it has, and how many contracts those leave without one
    uncovered: float = 0.0


@dataclass
class Found:
    values: dict[str, list[tuple[str, Value]]] = field(default_factory=dict)    # field -> (method, value)
    why: dict[str, list[str]] = field(default_factory=dict)    # field -> why each method that was tried found none


@dataclass(frozen=True)
class Suggestion:
    """A value read from a picture, as it is kept with the trade."""
    field: str
    price: float
    qty: float | None = None
    method: str = SCREENSHOT
    answer: str = PENDING
    pictures: tuple[str, ...] = ()       # the trade's screenshots that show it

    @property
    def key(self) -> tuple[str, float, str]:
        return self.field, self.price, self.method


# ---- the cross-check ---------------------------------------------------------------------------------------------

def _on_tick(price: float, tick: float) -> bool:
    return abs(price / tick - round(price / tick)) < 1e-4


def _way(entry: float, values: Iterable[Value]) -> bool | None:
    """Whether the values say long; None when they don't say, or contradict each other."""
    says = {(v.price < entry) == (v.field == STOP) for v in values if v.field != ENTRY and not same(v.price, entry)}
    return says.pop() if len(says) == 1 else None


def _fault(case: Case, v: Value, entry: float | None, long: bool | None, read: bool) -> str:
    """What is wrong with one value, or "". `read`: it was read off a picture or a label, so a digit can be wrong."""
    shown = fmt_num(v.price)
    if v.price <= 0 or (case.tick and not all(_on_tick(p, case.tick) for p in v.parts or (v.price,))):
        return f"{shown} isn’t a price this contract can have"
    if v.field == ENTRY or entry is None:
        return ""
    _near, furthest = FUTURES if case.tick else OTHERS
    if read and abs(v.price - entry) > furthest * entry:
        return f"{shown} is too far from the entry {fmt_num(entry)}"
    if v.field == STOP and read and any(same(v.price, p) for p in case.ended):
        return f"{shown} is where the moved stop ended, not where it started"
    # A stop set with the first fill is beyond that one, and the average can have moved past it since. In a picture that
    # can't be told from a stop moved into profit, so there it has to be beyond both.
    first = case.fills[:1] if v.field == STOP else ()
    for against in (*first, entry) if read else first or (entry,):
        if same(v.price, against) or (long is not None and (v.price < against) != (long == (v.field == STOP))):
            return f"{shown} is on the wrong side of the entry {fmt_num(against)}"
    return ""


def _says(reading: Reading) -> bool | None:
    """Whether it shows a long, also without the entry in it: the stop loss is across from the take profit."""
    stops, targets = ([v.price for v in reading.values if v.field == name] for name in (STOP, TARGET))
    if reading.long is not None or not (stops and targets) or any(v.field == ENTRY for v in reading.values):
        return reading.long
    return True if max(stops) < min(targets) else False if min(stops) > max(targets) else None


def cross_check(case: Case, reading: Reading) -> tuple[list[Value], list[tuple[Value, str]]]:
    """(the values that can be true, those that can't with the reason). Every method's values come through here."""
    values, read = list(reading.values), reading.method != ORDERS
    entries = [v for v in values if v.field == ENTRY]
    if entries and case.entry is not None:
        near, _furthest = FUTURES if case.tick else OTHERS
        if not any(abs(v.price - at) <= near * at for v in entries for at in (case.entry, *case.fills)):
            shown = " / ".join(fmt_num(v.price) for v in entries)
            return [], [(v, f"the entry it shows ({shown}) isn’t this trade’s ({fmt_num(case.entry)})") for v in values]
    entry = case.entry if case.entry is not None else entries[0].price if len(entries) == 1 else None
    long = case.long if case.long is not None else reading.long
    if long is None and entry is not None:
        long = _way(entry, values)
        if long is None and {STOP, TARGET} <= {v.field for v in values}:
            return [], [(v, "the stop loss and take profit it shows are on the same side of the entry") for v in values]
    kept, dropped = [], []
    for v in values:
        why = _fault(case, v, entry, long, read)
        if why:
            dropped.append((v, why))
        else:
            kept.append(v)
    if read and case.long is not None and _says(reading) == (not case.long):
        shown, was = ("short", "long") if case.long else ("long", "short")
        return [], dropped + [(v, f"the screenshot shows a {shown} and this trade was a {was}") for v in kept]
    for name in (STOP, TARGET) if read and case.size else ():
        mine = [v for v in kept if v.field == name]
        total = sum(v.qty or 0 for v in mine)
        if total > case.size + EPS:   # (for fewer is fine: the rest can be a runner, or sold already)
            kept = [v for v in kept if v.field != name]
            why = f"it is for {fmt_num(total)} contracts and the trade had {fmt_num(case.size)}"
            dropped += [(v, why) for v in mine]
    if case.uncovered and reading.method not in (ORDERS, LABELS):   # it has its take profit: only another one is news
        more = [replace(v, field=MORE) for v in kept
                if v.field == TARGET and not any(same(v.price, p) for p in case.targets)]
        kept = [v for v in kept if v.field != TARGET]
        total = sum(v.qty or 0 for v in more)
        if total > case.uncovered + EPS:
            why = f"it is for {fmt_num(total)} contracts and only {fmt_num(case.uncovered)} had no take profit"
            return kept, dropped + [(v, why) for v in more]
        kept += more
    return kept, dropped


# ---- trying the methods ---------------------------------------------------------------------------------------------

def recover(case: Case, methods: Iterable[Callable[[], Reading]], have: Iterable[str] = ()) -> Found:
    """Tries each method in turn, and stops once nothing is missing. `have`: fields the trade has a value for already,
    which are no reason to look further than the first method."""
    out, have = Found(), set(have)
    wanted = (STOP, TARGET, MORE) if case.uncovered else (STOP, TARGET)
    for n, read in enumerate(methods):
        missing = set(wanted) - set(out.values)
        if n and not missing - have:
            break
        reading = read()
        kept, dropped = cross_check(case, reading)
        for name in wanted:
            if name not in missing or (n and name in have):
                continue
            found = [v for v in kept if v.field == name]
            if found:
                out.values[name] = [(reading.method, v) for v in found]
                continue
            why = list(dict.fromkeys(w for v, w in dropped if v.field == name))
            out.why.setdefault(name, []).extend(why or [w for w in (reading.why.get(name),) if w])
    return out


def unresolved(stop: float | None, target: float | None, suggestions: Iterable[Suggestion] = (),
               track: Track | None = None, contracts: float | None = None) -> dict[str, str]:
    """What of a trade's stop loss and take profit is still not known: field -> why. A suggestion that waits for your
    answer counts as found."""
    asked = {s.field for s in suggestions if s.answer == PENDING}
    out = {name: f"no {NAMES[name]} was found" for name, value in ((STOP, stop), (TARGET, target))
           if value is None and name not in asked}
    short = "" if track is None or TARGET in out or MORE in asked else targets_short(track, contracts)
    return out | ({MORE: short} if short else {})


def _made_smaller(track: Track, targets: list[Target], contracts: float) -> bool:
    """Can a target have been for more than its last quantity? It is made smaller when some of the position closes
    another way (by hand, or at a stop) while it is still in place."""
    own = {t.order_id for t in targets if t.order_id}
    hit = [x.how == HIT or x.order_id in own for x in track.exits]
    if any((t.filled or 0) < t.qty - EPS for t in targets) or True not in hit:   # in place to the end
        still_open = sum(x.qty for x in track.exits) < contracts - EPS
        before = hit if still_open else hit[:-1]
    else:
        before = hit[:len(hit) - hit[::-1].index(True)]
    return not all(before)


def uncovered(track: Track, contracts: float | None) -> float:
    """How many contracts had no take profit; 0 when none, or it can't be told. One cancelled while the trade was on
    covered nothing in the end."""
    targets = [t for t in track.targets if not t.dropped]
    if not targets or not contracts or any(t.qty is None for t in targets) or _made_smaller(track, targets, contracts):
        return 0.0
    left = contracts - sum(t.qty for t in targets)
    return left if left > EPS else 0.0


def targets_short(track: Track, contracts: float | None) -> str:
    """Says so when the take profits didn't cover the whole position."""
    left = uncovered(track, contracts)
    return f"Targets cover {fmt_num(contracts - left)} of {fmt_num(contracts)} contracts" if left else ""


def with_more(track: Track | None, suggestions: Iterable[Suggestion]) -> Track | None:
    """The same with the take profits you added from a picture, and the one they were added to when that came from
    it too. If you changed that one, how many contracts it was for isn't known."""
    if track is None:
        return None
    suggestions = list(suggestions)
    more = [s for s in suggestions if s.field == MORE and s.answer in (CONFIRMED, YOURS)]
    first = [s for s in suggestions if more and s.field == TARGET and s.answer == CONFIRMED]
    known = bool(track.targets or first)
    return replace(track, targets=track.targets + tuple(
        Target(s.price, s.qty if known else None, None) for s in first + more
        if not any(same(s.price, t.price) for t in track.targets)))


def beside(readings: list[Suggestion], taken: Suggestion, contracts: float | None) -> list[Suggestion]:
    """The suggestions once you take one of several take profits: those for the contracts it leaves over are more take
    profits, not other readings of it."""
    left, out = (contracts or 0) - taken.qty if taken.qty else 0, []
    for s in readings:
        if (s.field == TARGET and s.answer == PENDING and not same(s.price, taken.price)
                and s.qty and s.qty <= left + EPS):
            left -= s.qty
            s = replace(s, field=MORE)
        out.append(s)
    return out


# ---- the screenshot ------------------------------------------------------------------------------------------------

_LABELS = {"entry": (ENTRY, "grey"), "stop": (STOP, "red"), "target": (TARGET, "green")}   # price_reader's own names


def screenshot_reading(values: dict, unreadable: dict, error: str = "") -> Reading:
    """What price_reader read of a picture (ReadResult's values, unreadable and error)."""
    if error:   # "TESSERACT_MISSING" is price_reader.TESSERACT_MISSING (not imported: this module has no Qt)
        said = ("the screenshot wasn’t read: Tesseract isn’t installed" if error == "TESSERACT_MISSING" else
                f"nothing was read from the screenshot: {error[0].lower()}{error[1:].rstrip('.')}")
        return Reading(SCREENSHOT, why={name: said for name in (STOP, TARGET)})
    found, why = [], {}
    for key, (name, colour) in _LABELS.items():
        found += [Value(name, price) for price in distinct(values.get(key, ()))]
        if unreadable.get(key):
            why[name] = f"the {colour} {NAMES[name]} label on the screenshot couldn’t be read clearly"
        elif not values.get(key):
            why[name] = f"no {colour} {NAMES[name]} label on the screenshot"
    return Reading(SCREENSHOT, tuple(found), why)


def asked_again(kept: Iterable[Suggestion], new: list[Suggestion]) -> list[Suggestion]:
    """A trade's suggestions with what was just read: that is asked again, whatever you answered before."""
    prices = {(s.field, s.price) for s in new}
    return [s for s in kept if (s.field, s.price) not in prices] + new


# ---- what is said beside a value ------------------------------------------------------------------------------------

def source(name: str, price: float | None, track: Track | None, readings: Iterable[Suggestion],
           imported: bool = False) -> str:
    """Which method found the value a trade has, in words; "" when that isn't known. `imported`: its orders came from a
    file, not from TradingView."""
    if price is None:
        return ""
    mine = [s for s in readings if s.field == name]
    if any(s.answer == CONFIRMED and same(s.price, price) for s in mine):
        return "Screenshot (confirmed)"
    if any(s.answer == LABELS and same(s.price, price) for s in mine):
        return FOUND_BY[LABELS]
    orders = () if track is None else ((track.stop,) if name == STOP else tuple(t.price for t in track.targets))
    if name != ENTRY and any(p is not None and same(p, price) for p in orders):
        return "From the imported file" if imported else FOUND_BY[ORDERS]
    return "Yours" if any(s.answer in (YOURS, CONFIRMED) for s in mine) else ""
