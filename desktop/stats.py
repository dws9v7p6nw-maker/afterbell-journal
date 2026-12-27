"""Stats engine.

To add a stat: write a function `(trades, tags) -> StatResult` and append it to
STATS. It shows up as a new tile on the Stats tab and respects the tag filter.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import date, timedelta

from config import (
    MISSED_OUTCOMES, OTHER_STRATEGY, OUTSIDE_SESSIONS, SESSIONS, account_label, exit_pnl, fmt_hour, is_mistake, money,
    short_money,
)
from db import MissedRead, Tag, Trade
from questions import Question

DASH = "—"
NO_STRATEGY = "No strategy"
NO_TIME = "No time logged"


@dataclass
class StatResult:
    value: str
    sub: str = ""
    tone: str = ""  # "pos", "neg" or "" — colours the tile value


def filter_trades(
    trades: list[Trade],
    tag_ids=(),
    match_all: bool = True,
    year: int | None = None,
    strategies=(),
    sessions=(),
    time_range: tuple[int, int] | None = None,
    symbols=(),
    min_rr: float | None = None,
    accounts=(),
    needs_review: bool = False,
    question: Question | None = None,
    answers=(),
) -> list[Trade]:
    """Every filter is optional. `strategies` matches Trade.strategy (OTHER_STRATEGY
    covers all custom names); `sessions` matches any listed session; `time_range`
    is (start, end) minutes after midnight, end exclusive, wrapping past midnight;
    `min_rr` keeps trades whose planned RR is at least that; `needs_review` keeps
    only trades flagged for review; `answers` keeps trades whose answer to `question`
    is one of the given values (None = not answered)."""
    wanted, strategies, sessions, symbols = set(tag_ids), set(strategies), set(sessions), set(symbols)
    accounts, answers = set(accounts), set(answers)
    out = []
    for t in trades:
        if year and t.year != year:
            continue
        if accounts and t.account_id not in accounts:
            continue
        if needs_review and not t.needs_review:
            continue
        if question and answers and t.checklist.get(question.key) not in answers:
            continue
        if wanted:
            if match_all and not wanted <= t.tag_ids:
                continue
            if not match_all and not wanted & t.tag_ids:
                continue
        if strategies and (t.strategy or NO_STRATEGY) not in strategies:
            continue
        if sessions and not sessions & set(t.sessions):
            continue
        if symbols and t.symbol not in symbols:
            continue
        if min_rr is not None and (t.rr is None or t.rr < min_rr - 1e-9):
            continue
        if time_range:
            m = t.minutes
            start, end = time_range
            if m is None or not (start <= m < end if start < end else m >= start or m < end):
                continue
        out.append(t)
    return out


def _wins(ts):
    return [t for t in ts if t.is_win]


def _losses(ts):
    return [t for t in ts if t.is_loss]


def _win_rate(ts) -> float | None:
    """Wins ÷ (wins + losses). Breakeven trades are left out; None if nothing decided."""
    decided = len(_wins(ts)) + len(_losses(ts))
    return len(_wins(ts)) / decided if decided else None


def _avg(values):
    return sum(values) / len(values) if values else 0.0


def _tone(v):
    return "pos" if v > 0 else "neg" if v < 0 else ""


# ---- stat functions --------------------------------------------------------

def stat_trades(ts, tags):
    w, l = len(_wins(ts)), len(_losses(ts))
    be = len(ts) - w - l
    sub = f"{w} win{'s' * (w != 1)} · {l} loss{'es' * (l != 1)}" + (f" · {be} breakeven" if be else "")
    return StatResult(str(len(ts)), sub)


def stat_win_rate(ts, tags):
    rate = _win_rate(ts)
    if rate is None:
        return StatResult(DASH, "No trades" if not ts else "Only breakeven trades")
    decided = len(_wins(ts)) + len(_losses(ts))
    be = len(ts) - decided
    sub = f"{len(_wins(ts))} of {decided} trades" + (f" (excl. {be} breakeven)" if be else "")
    return StatResult(f"{rate * 100:.1f}%", sub, "pos" if rate >= 0.5 else "neg")


def stat_net(ts, tags):
    net = sum(t.pnl for t in ts)
    return StatResult(money(net), "Total P&L", _tone(net))


def stat_avg_win(ts, tags):
    wins = _wins(ts)
    if not wins:
        return StatResult(DASH, "No wins yet")
    return StatResult(money(_avg([t.amount for t in wins])), f"Largest {money(max(t.amount for t in wins))}", "pos")


def stat_avg_loss(ts, tags):
    losses = _losses(ts)
    if not losses:
        return StatResult(DASH, "No losses yet")
    return StatResult(
        money(-_avg([t.amount for t in losses])), f"Largest {money(-max(t.amount for t in losses))}", "neg"
    )


def stat_win_loss_ratio(ts, tags):
    avg_win = _avg([t.amount for t in _wins(ts)])
    avg_loss = _avg([t.amount for t in _losses(ts)])
    if not avg_win or not avg_loss:
        return StatResult(DASH, "Avg win ÷ avg loss")
    ratio = avg_win / avg_loss
    return StatResult(f"{ratio:.2f}R", "Avg win ÷ avg loss", "pos" if ratio >= 1 else "neg")


def stat_profit_factor(ts, tags):
    gross_win = sum(t.amount for t in _wins(ts))
    gross_loss = sum(t.amount for t in _losses(ts))
    if not gross_loss:
        if not gross_win:
            return StatResult(DASH, "Gross win ÷ gross loss")
        return StatResult("No losses", f"{money(gross_win)} won · {money(0)} lost", "pos")
    pf = gross_win / gross_loss
    return StatResult(f"{pf:.2f}", "Gross win ÷ gross loss", "pos" if pf >= 1 else "neg")


def stat_expectancy(ts, tags):
    if not ts:
        return StatResult(DASH, "Per trade")
    e = summarize(ts)["expectancy"]
    return StatResult(money(e), "Expected P&L per trade, overall", _tone(e))


def _account_capital(ts) -> float:
    """Total size of the accounts these trades come from (each counted once). 0 when one of them has no size given."""
    sizes = {t.account_id: t.account_size for t in ts}.values()
    return sum(sizes) if all(sizes) else 0


def stat_return(ts, tags):
    capital = _account_capital(ts)
    if not ts or not capital:
        return StatResult(DASH, "Net P&L ÷ account size")
    pct = sum(t.pnl for t in ts) / capital * 100
    accounts = {t.account_id for t in ts}
    of = f"of {short_money(capital)}" + (f" across {len(accounts)} accounts" if len(accounts) > 1 else "")
    return StatResult(f"{pct:+.2f}%", of, _tone(pct))


def stat_avg_risk(ts, tags):
    risked = [t for t in ts if t.risk_amount]
    if not risked:
        return StatResult(DASH, "Add a risk amount to trades")
    pcts = [t.risk_pct for t in risked if t.risk_pct is not None]
    sub = f"{_avg(pcts):.2f}% of account per trade" if pcts else f"{len(risked)} trades with risk"
    return StatResult(money(_avg([t.risk_amount for t in risked]), signed=False), sub)


def stat_avg_r(ts, tags):
    rs = [t.r_multiple for t in ts if t.r_multiple is not None]
    if not rs:
        return StatResult(DASH, "P&L ÷ risk, per trade")
    r = _avg(rs)
    return StatResult(f"{r:+.2f}R", f"Average result per trade ({len(rs)} with risk)", _tone(r))


def stat_max_drawdown(ts, tags):
    if not ts:
        return StatResult(DASH, "Largest peak-to-trough drop")
    peak = equity = dd = 0.0
    for t in sorted(ts, key=lambda t: (t.trade_date, t.trade_time, t.id or 0)):
        equity += t.pnl
        peak = max(peak, equity)
        dd = max(dd, peak - equity)
    if not dd:
        return StatResult(money(0), "No drawdown yet", "pos")
    capital = _account_capital(ts)
    sub = f"{dd / capital * 100:.2f}% of account" if capital else "Largest peak-to-trough drop"
    return StatResult(money(-dd), sub, "neg")


def stat_avg_quality(ts, tags):
    rated = [t.quality for t in ts if t.quality]
    if not rated:
        return StatResult(DASH, "Setup quality")
    return StatResult(f"{_avg(rated):.1f} / 5", "Average setup quality")


def stat_a_grade_win_rate(ts, tags):
    top = [t for t in ts if t.quality >= 4]
    rate = _win_rate(top)
    if rate is None:
        return StatResult(DASH, "Win rate on 4–5★ setups")
    return StatResult(f"{rate * 100:.0f}%", f"Win rate on 4–5★ setups ({len(top)})", "pos" if rate >= 0.5 else "neg")


def stat_top_mistake(ts, tags):
    counts = Counter(tid for t in ts for tid in t.tag_ids if tid in tags and is_mistake(tags[tid]))
    if not counts:
        return StatResult("None logged", "Most common mistake")
    tid, n = counts.most_common(1)[0]
    cost = sum(t.pnl for t in ts if tid in t.tag_ids)
    return StatResult(tags[tid].name, f"Logged {n}× · net {money(cost)} on those trades", "neg")


def stat_mistake_free_win_rate(ts, tags):
    clean = [t for t in ts if not any(tid in tags and is_mistake(tags[tid]) for tid in t.tag_ids)]
    rate = _win_rate(clean)
    if rate is None:
        return StatResult(DASH, "Win rate with no mistakes")
    return StatResult(f"{rate * 100:.0f}%", f"Win rate, no mistakes ({len(clean)})", "pos" if rate >= 0.5 else "neg")


STATS = [
    ("Trades", stat_trades),
    ("Win rate", stat_win_rate),
    ("Net P&L", stat_net),
    ("Return on account", stat_return),
    ("Average win", stat_avg_win),
    ("Average loss", stat_avg_loss),
    ("Win / loss size", stat_win_loss_ratio),
    ("Profit factor", stat_profit_factor),
    ("Expectancy", stat_expectancy),
    ("Average risk", stat_avg_risk),
    ("Average R", stat_avg_r),
    ("Max drawdown", stat_max_drawdown),
    ("Setup quality", stat_avg_quality),
    ("A-grade setups", stat_a_grade_win_rate),
    ("Most common mistake", stat_top_mistake),
    ("Clean trades", stat_mistake_free_win_rate),
]


# ---- Sharpe ratio and partials (shown side by side under the tiles) ----------

SHARPE_METHOD = ("Sharpe ratio per trade = average R ÷ standard deviation of R, using each trade's result in R "
                 "(P&L ÷ dollars risked). Sample standard deviation (n − 1), risk-free rate 0, not annualised. "
                 "Trades without a risk amount are left out; it needs at least 2 trades.")


def sharpe(ts) -> tuple[float | None, int, float | None, float | None]:
    """(Sharpe, trades used, mean R, standard deviation of R) from per-trade R returns."""
    rs = [t.r_multiple for t in ts if t.r_multiple is not None]
    if len(rs) < 2:
        return None, len(rs), (_avg(rs) if rs else None), None
    mean = _avg(rs)
    sd = (sum((r - mean) ** 2 for r in rs) / (len(rs) - 1)) ** 0.5
    return (mean / sd if sd else None), len(rs), mean, sd


def stat_sharpe(ts, tags):
    s, n, mean, sd = sharpe(ts)
    if s is None:
        why = "Needs 2+ trades with a risk amount" if n < 2 else "Every trade had the same R"
        return StatResult(DASH, f"All trades · {why}")
    return StatResult(f"{s:.2f}", f"All trades · {n} trades · avg {mean:+.2f}R ÷ sd {sd:.2f}R", _tone(s))


def stat_sharpe_rules(ts, tags):
    followed = [t for t in ts if t.rules_followed is True]
    s, n, mean, sd = sharpe(followed)
    if s is None:
        why = "Needs 2+ trades marked Rules followed = Yes, with a risk amount" if n < 2 else "Every trade had the same R"
        return StatResult(DASH, why)
    everyone = sharpe(ts)[0]
    gap = f" · {s - everyone:+.2f} vs all trades" if everyone is not None else ""
    return StatResult(f"{s:.2f}", f"Rules followed = Yes · {n} trades · avg {mean:+.2f}R ÷ sd {sd:.2f}R{gap}", _tone(s))


PARTIALS_METHOD = ("Trades closed in parts. Banked = P&L of the partial exits. Held full size = what the whole "
                   "position would have made at the runner's final exit (risk × (runner exit − entry) ÷ (entry − stop); "
                   "for a runner that hit take profit that's risk × RR). Needs risk, entry, stop and the runner's price.")


def partials_summary(ts) -> dict:
    with_partials = [t for t in ts if any(x.kind == "partial" for x in t.exits)]
    banked = sum(x.pnl for t in with_partials for x in t.exits if x.kind == "partial")
    actual = full = 0.0
    compared = 0
    for t in with_partials:
        runner = next((x for x in t.exits if x.kind == "runner"), None)
        held = exit_pnl(t.risk_amount, t.entry_price, t.stop_price, runner.price if runner else None, 1.0)
        if held is not None:
            compared += 1
            actual += t.pnl
            full += held
    return {"trades": len(with_partials), "banked": banked, "actual": actual, "full": full, "compared": compared}


def stat_partials(ts, tags):
    p = partials_summary(ts)
    if not p["trades"]:
        return StatResult("0", "No trades with partials taken")
    sub = f"Banked {money(p['banked'])} through partials"
    if p["compared"]:
        sub += (f" · {p['compared']} trade{'s' * (p['compared'] != 1)}: {money(p['actual'])} with partials vs "
                f"{money(p['full'])} holding full size")
    return StatResult(f"{p['trades']} trade{'s' * (p['trades'] != 1)}", sub,
                      _tone(p["actual"] - p["full"]) if p["compared"] else "")


# ---- breakdowns --------------------------------------------------------------
# Each breakdown returns rows of (label, key, summary). `key` is what to filter
# on when the row is double-clicked; `summary` comes from summarize().

def summarize(ts: list[Trade]) -> dict:
    wins, losses = _wins(ts), _losses(ts)
    win_rate = _win_rate(ts)  # None when every trade is breakeven
    avg_win = _avg([t.amount for t in wins])
    avg_loss = _avg([t.amount for t in losses])
    return {
        "trades": len(ts),
        "win_rate": win_rate,
        "avg_win": avg_win,
        "avg_loss": avg_loss,
        # expectancy = average P&L per trade (breakeven trades count as $0). With no
        # breakevens this equals win rate × avg win − loss rate × avg loss.
        "expectancy": sum(t.pnl for t in ts) / len(ts) if ts else 0.0,
        "net": sum(t.pnl for t in ts),
        "avg_quality": _avg([t.quality for t in ts if t.quality]) if any(t.quality for t in ts) else None,
        "avg_rr": _avg([t.rr for t in ts if t.rr is not None]) if any(t.rr is not None for t in ts) else None,
        "avg_risk": _avg([t.risk_amount for t in ts if t.risk_amount]) if any(t.risk_amount for t in ts) else None,
        "avg_risk_pct": (_avg([t.risk_pct for t in ts if t.risk_pct is not None])
                         if any(t.risk_pct is not None for t in ts) else None),
        "return_pct": (sum(t.pnl for t in ts) / _account_capital(ts) * 100) if _account_capital(ts) else None,
        "avg_r": _avg_r(ts),
    }


def _avg_r(ts) -> float | None:
    """Average result in R over trades with a risk amount (same as the Average R tile)."""
    rs = [t.r_multiple for t in ts if t.r_multiple is not None]
    return _avg(rs) if rs else None


def account_breakdown(ts: list[Trade]) -> list[tuple[str, int, dict]]:
    by: dict[int, list[Trade]] = {}
    for t in ts:
        by.setdefault(t.account_id, []).append(t)
    rows = []
    for account_id, group in by.items():
        a = group[0]
        label = account_label(a.account_name, a.account_size) if a.account_name else "—"
        rows.append((label, account_id, summarize(group)))
    return rows


def symbol_breakdown(ts: list[Trade]) -> list[tuple[str, str, dict]]:
    by: dict[str, list[Trade]] = {}
    for t in ts:
        by.setdefault(t.symbol, []).append(t)
    rows = [(s or "No symbol", s, summarize(group)) for s, group in by.items()]
    return sorted(rows, key=lambda r: (-r[2]["trades"], r[0]))


def tag_breakdown(ts: list[Trade], tags: dict[int, Tag]) -> list[tuple[Tag, int, dict]]:
    rows = []
    for tid, tag in tags.items():
        tagged = [t for t in ts if tid in t.tag_ids]
        if tagged:
            rows.append((tag, tid, summarize(tagged)))
    return rows


def strategy_breakdown(ts: list[Trade]) -> list[tuple[str, str, dict]]:
    """Your strategies first, then each custom 'Other' name, then trades with none."""
    groups: dict[tuple[str, str], list[Trade]] = {}
    for t in ts:
        if t.strategy == OTHER_STRATEGY:
            label = f"{OTHER_STRATEGY} · {t.strategy_other}" if t.strategy_other else OTHER_STRATEGY
            key = OTHER_STRATEGY
        elif t.strategy:
            label = key = t.strategy
        else:
            label = key = NO_STRATEGY
        groups.setdefault((label, key), []).append(t)
    last = (OTHER_STRATEGY, NO_STRATEGY)
    return [(label, key, summarize(group)) for (label, key), group in sorted(
        groups.items(), key=lambda kv: (last.index(kv[0][1]) + 1 if kv[0][1] in last else 0, kv[0][0]))]


def session_breakdown(ts: list[Trade]) -> list[tuple[str, str, dict]]:
    rows = []
    for name in [*SESSIONS, OUTSIDE_SESSIONS]:
        inside = [t for t in ts if name in t.sessions]
        if inside:
            rows.append((name, name, summarize(inside)))
    untimed = [t for t in ts if not t.trade_time]
    if untimed:
        rows.append((NO_TIME, None, summarize(untimed)))
    return rows


def replies(question: Question) -> list[tuple[int | None, str]]:
    """Every answer a trade can have to a question: (the value, its text), not answered last."""
    return [*((value, question.answer_text(value)) for _label, value in question.buttons),
            (None, question.answer_text(None))]


def answer_breakdown(ts: list[Trade], question: Question) -> list[tuple[str, int | None, dict]]:
    """A question's answers, plus Not answered when some trades are blank."""
    return [(label, value, summarize(group)) for value, label in replies(question)
            if (group := [t for t in ts if t.checklist.get(question.key) == value])]


def split_by_answer(breakdown, ts: list[Trade], question: Question) -> list[tuple[object, object, int | None, dict]]:
    """Any breakdown above, with each of its rows split by the answer to a question. `breakdown` is a function
    trades -> rows of (label, key, summary). Rows keep the breakdown's own order (worked out on all the trades), each
    followed by its answers in the question's order; empty splits are left out. Returns (label, key, answer, summary)."""
    def ident(row):
        return row[1], row[0] if isinstance(row[0], str) else None

    order = [ident(r) for r in breakdown(ts)]
    parts: dict = {}
    for answer, _label in replies(question):
        for row in breakdown([t for t in ts if t.checklist.get(question.key) == answer]):
            if row[2]["trades"]:
                parts.setdefault(ident(row), []).append((row[0], row[1], answer, row[2]))
    return [row for key in order for row in parts.get(key, [])]


def risk_size_breakdown(ts: list[Trade]) -> list[tuple[str, bool, dict]]:
    """Full-risk trades against reduced-risk ones."""
    return [(label, flag, summarize(group)) for label, flag in (("Full risk", False), ("Reduced risk", True))
            if (group := [t for t in ts if t.reduced_risk == flag])]


def missed_summary(reads: list[MissedRead]) -> dict:
    """Missed reads' own numbers (hypothetical). Win rate = reads that would have made money (R > 0)
    ÷ reads that made or lost money (R ≠ 0); average R over every read whose R can be worked out."""
    rs = [m.r for m in reads if m.r is not None]
    wins, losses = sum(r > 0 for r in rs), sum(r < 0 for r in rs)
    return {"count": len(reads), "wins": wins, "losses": losses, "decided": wins + losses,
            "win_rate": wins / (wins + losses) if wins + losses else None, "avg_r": _avg(rs) if rs else None,
            "with_r": len(rs), "pending": sum(not m.outcome for m in reads)}


def missed_outcome_breakdown(reads: list[MissedRead]) -> list[tuple[str, dict]]:
    """Missed reads by outcome (every outcome listed, plus 'Not set yet' when some are open)."""
    rows = [(label, missed_summary([m for m in reads if m.outcome == key])) for key, label in MISSED_OUTCOMES.items()]
    pending = [m for m in reads if m.outcome not in MISSED_OUTCOMES]
    return rows + ([("Not set yet", missed_summary(pending))] if pending else [])


def hour_breakdown(ts: list[Trade]) -> list[tuple[str, int, dict]]:
    hours = sorted({t.hour for t in ts if t.hour is not None})
    return [(f"{fmt_hour(h)} – {fmt_hour(h + 1)}", h, summarize([t for t in ts if t.hour == h])) for h in hours]


# ---- review report -------------------------------------------------------------
# A period is "week" (Monday to Sunday), "month" or "all". Every number reuses the
# same formulas as the tiles and breakdowns above, so they always agree.

MIN_REPORT_TRADES = 5  # fewer than this and the report says results aren't meaningful yet
PERIOD_NOUN = {"week": "this week", "month": "this month", "all": "overall"}
RATING_BANDS = [("Low · 0.5–2.5★", 0.5, 2.5), ("Middle · 3–3.5★", 3, 3.5), ("High · 4–5★", 4, 5)]


def period_start(kind: str, day: date) -> date:
    return day - timedelta(days=day.weekday()) if kind == "week" else day.replace(day=1)


def shift_period(kind: str, start: date, step: int) -> date:
    if kind == "week":
        return start + timedelta(weeks=step)
    y, m = divmod(start.year * 12 + start.month - 1 + step, 12)
    return date(y, m + 1, 1)


def in_period(ts: list[Trade], kind: str, start: date) -> list[Trade]:
    if kind == "all":
        return list(ts)
    first, after = start.isoformat(), shift_period(kind, start, 1).isoformat()
    return [t for t in ts if first <= t.trade_date < after]


def period_label(kind: str, start: date) -> str:
    if kind == "all":
        return "All time"
    if kind == "month":
        return start.strftime("%B %Y")
    end = start + timedelta(days=6)  # e.g. "19 – 25 Oct 2026", "28 Sep – 4 Oct 2026", "29 Dec 2025 – 4 Jan 2026"
    if start.year != end.year:
        first = f"{start.day} {start:%b} {start.year}"
    elif start.month != end.month:
        first = f"{start.day} {start:%b}"
    else:
        first = str(start.day)
    return f"{first} – {end.day} {end:%b} {end.year}"


def periods_spanned(ts: list[Trade], kind: str, today: date) -> int:
    """How many weeks / months from the first trade's period to the current one, empty ones included."""
    if not ts:
        return 0
    first = period_start(kind, date.fromisoformat(min(t.trade_date for t in ts)))
    last = period_start(kind, max(today, date.fromisoformat(max(t.trade_date for t in ts))))
    if kind == "week":
        return (last - first).days // 7 + 1
    return (last.year - first.year) * 12 + last.month - first.month + 1


def report_numbers(ts: list[Trade]) -> dict:
    """The headline numbers as plain values (None where they can't be worked out).
    Profit factor is inf when there are wins but no losses ("No losses" on the tile)."""
    gross_win = sum(t.amount for t in _wins(ts))
    gross_loss = sum(t.amount for t in _losses(ts))
    pf = gross_win / gross_loss if gross_loss else float("inf") if gross_win else None
    return {
        "trades": len(ts),
        "win_rate": _win_rate(ts),
        "net": sum(t.pnl for t in ts),
        "avg_r": _avg_r(ts),
        "profit_factor": pf,
        "expectancy": summarize(ts)["expectancy"] if ts else None,
    }


def _has_mistake(t: Trade, tags: dict[int, Tag]) -> bool:
    return any(tid in tags and is_mistake(tags[tid]) for tid in t.tag_ids)


def mistake_costs(ts: list[Trade], tags: dict[int, Tag]) -> list[tuple[Tag, int, float]]:
    """Each mistake tag used: (tag, trades with it, net P&L of those trades), costliest first."""
    rows = []
    for tid, tag in tags.items():
        if is_mistake(tag):
            tagged = [t for t in ts if tid in t.tag_ids]
            if tagged:
                rows.append((tag, len(tagged), sum(t.pnl for t in tagged)))
    return sorted(rows, key=lambda r: (r[2], -r[1], r[0].name.lower()))


def rules_split(ts: list[Trade], tags: dict[int, Tag]) -> tuple[list[Trade], list[Trade]]:
    """(trades with no mistake tags, trades with at least one) — same test as the Clean trades tile."""
    clean = [t for t in ts if not _has_mistake(t, tags)]
    return clean, [t for t in ts if _has_mistake(t, tags)]


def rating_groups(ts: list[Trade]) -> list[tuple[str, list[Trade]]]:
    return [(label, [t for t in ts if lo <= t.quality <= hi]) for label, lo, hi in RATING_BANDS]


def best_by_net(rows: list[tuple[str, object, dict]]) -> tuple[str, dict] | None:
    """Highest net P&L row of a breakdown (a missing time, symbol or strategy is skipped)."""
    rows = [r for r in rows if r[1] not in (None, "", NO_STRATEGY)]
    if not rows:
        return None
    label, _key, s = max(rows, key=lambda r: r[2]["net"])
    return label, s


def focus_sentence(ts: list[Trade], tags: dict[int, Tag], kind: str) -> str:
    when = PERIOD_NOUN[kind]
    if not ts:
        return "No trades to review yet."
    costs = mistake_costs(ts, tags)
    if not costs:
        return f"No mistakes logged {when} — keep following your rules."
    tag, n, net = costs[0]
    if net >= 0:
        return f"None of your logged mistakes lost money {when} — keep following your rules."
    return f"{tag.name} cost you {money(-net, signed=False)} across {n} trade{'s' * (n != 1)} {when}."
