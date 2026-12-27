// Everything on the Stats tab. Only trades whose P/L is known count in the dollars.
import { money, many } from "../core/text";
import { DAY, fromIso, isoDay, MONTHS } from "../core/time";
import { answerWords, exitPnl, inR, missedR, MISSED, riskShare, rrOf, sessionOf, SESSIONS, shortMoney } from "./calc";
import type { Config, Missed, Question, Tag, Trade } from "./types";

export const DASH = "–";
export type Tone = "win" | "loss" | "";
export interface Tile { name: string; value: string; sub: string; tone: Tone; title?: string }
export const tone = (v: number | null): Tone => { const n = Number((v ?? 0).toFixed(2)); return n > 0 ? "win" : n < 0 ? "loss" : ""; };
export const avg = (v: number[]): number | null => (v.length ? v.reduce((a, b) => a + b, 0) / v.length : null);
const total = (v: number[]) => v.reduce((a, b) => a + b, 0);
const rs = (ts: Trade[]) => ts.map(inR).filter((x): x is number => x != null);
export const rText = (r: number | null) => { if (r == null) return DASH; const n = Number(r.toFixed(2)); return `${n > 0 ? "+" : n < 0 ? "−" : ""}${Math.abs(n).toFixed(2)}R`; };
const signed = (v: number, d = 2) => `${Number(v.toFixed(d)) < 0 ? "−" : "+"}${Math.abs(v).toFixed(d)}`;

export interface Numbers { trades: number; winRate: number | null; net: number; avgWin: number | null; avgLoss: number | null; expectancy: number | null; factor: number | null;
  avgR: number | null; avgRR: number | null; avgRisk: number | null; riskShare: number | null; back: number | null; quality: number | null }
const capital = (ts: Trade[], c: Config) => total([...new Set(ts.map((t) => t.accountId))].map((id) => c.accounts.find((a) => a.id === id)?.size ?? 0));

export function numbers(ts: Trade[], c: Config): Numbers {
  const known = ts.filter((t) => t.pnl != null), won = ts.filter((t) => t.result === "win").length, lost = ts.filter((t) => t.result === "loss").length;
  const wins = known.filter((t) => t.result === "win").map((t) => t.pnl!), losses = known.filter((t) => t.result === "loss").map((t) => -t.pnl!);
  const net = total(known.map((t) => t.pnl!)), size = capital(ts, c), list = <T>(f: (t: Trade) => T | null) => ts.map(f).filter((x): x is T => x != null);
  return { trades: ts.length, winRate: won + lost ? won / (won + lost) : null, net, avgWin: avg(wins), avgLoss: avg(losses), expectancy: known.length ? net / known.length : null,
    factor: total(losses) ? total(wins) / total(losses) : wins.length ? Infinity : null, avgR: avg(rs(ts)), avgRR: avg(list(rrOf)), avgRisk: avg(list((t) => t.risk)),
    riskShare: avg(list((t) => riskShare(c, t))), back: size ? (net / size) * 100 : null, quality: avg(ts.map((t) => t.rating).filter(Boolean)) };
}

const mistakes = (t: Trade, tags: Tag[]) => t.tagIds.filter((id) => tags.find((g) => g.id === id)?.mistake);
/** Each mistake used: how often, and the net P/L of those trades. The costliest first. */
export function mistakeCosts(ts: Trade[], tags: Tag[]): { tag: Tag; n: number; net: number }[] {
  return tags.filter((g) => g.mistake).map((tag) => { const on = ts.filter((t) => t.tagIds.includes(tag.id)); return { tag, n: on.length, net: total(on.map((t) => t.pnl ?? 0)) }; })
    .filter((x) => x.n).sort((a, b) => a.net - b.net || b.n - a.n || a.tag.name.localeCompare(b.tag.name));
}
export const clean = (ts: Trade[], tags: Tag[]): [Trade[], Trade[]] => [ts.filter((t) => !mistakes(t, tags).length), ts.filter((t) => mistakes(t, tags).length)];

export const SHARPE = "Average R ÷ standard deviation of R, using each trade’s result in R. Not annualised. Trades without a risk amount are left out; it needs at least 2 trades.";
function sharpe(ts: Trade[]) {
  const r = rs(ts), mean = avg(r);
  if (r.length < 2) return { s: null, n: r.length, words: "" };
  const sd = Math.sqrt(total(r.map((x) => (x - mean!) ** 2)) / (r.length - 1));
  return { s: sd ? mean! / sd : null, n: r.length, words: `${r.length} trades · avg ${rText(mean)} ÷ sd ${sd.toFixed(2)}R` };
}

export function tiles(ts: Trade[], c: Config): Tile[] {
  const n = numbers(ts, c), wins = ts.filter((t) => t.result === "win"), losses = ts.filter((t) => t.result === "loss"), be = ts.length - wins.length - losses.length;
  const T = (name: string, value: string | null, sub: string, t: Tone = "", title?: string): Tile => ({ name, value: value ?? DASH, sub, tone: value ? t : "", title });
  const pct = (v: number | null, d = 0) => (v == null ? null : `${(v * 100).toFixed(d)}%`), half = (v: number | null): Tone => (v == null ? "" : v >= 0.5 ? "win" : "loss");
  const size = capital(ts, c), accounts = new Set(ts.map((t) => t.accountId)).size, unknown = ts.filter((t) => t.pnl == null).length;
  const most = (l: Trade[]) => money(Math.max(...l.map((t) => Math.abs(t.pnl ?? 0))));
  let peak = 0, equity = 0, drop = 0;
  for (const t of inOrder(ts)) { equity += t.pnl ?? 0; peak = Math.max(peak, equity); drop = Math.max(drop, peak - equity); }
  const top = ts.filter((t) => t.rating >= 4), [free] = clean(ts, c.tags), rate = (l: Trade[]) => numbers(l, c).winRate, worst = [...mistakeCosts(ts, c.tags)].sort((a, b) => b.n - a.n)[0];
  const all = sharpe(ts), ruled = sharpe(ts.filter((t) => t.rules)), part = ts.filter((t) => t.exits.length);
  let actual = 0, held = 0, compared = 0;
  for (const t of part) { const full = exitPnl(t.risk, t.entry, t.stop, t.exits.find((x) => x.kind === "runner")?.price ?? null, 1); if (full != null) { compared++; actual += t.pnl ?? 0; held += full; } }
  const banked = total(part.flatMap((t) => t.exits.filter((x) => x.kind === "partial").map((x) => x.pnl)));
  const ratio = n.avgWin && n.avgLoss ? n.avgWin / n.avgLoss : null;
  return [
    T("Trades", String(ts.length), `${many(wins.length, "win")} · ${many(losses.length, "loss", "losses")}${be ? ` · ${be} breakeven` : ""}`),
    T("Win rate", pct(n.winRate, 1), n.winRate == null ? (ts.length ? "Only breakeven trades" : "No trades") : `${wins.length} of ${wins.length + losses.length} trades${be ? ` (${be} breakeven left out)` : ""}`, half(n.winRate)),
    T("Net P&L", money(n.net, true), unknown ? `${many(unknown, "trade")} without a P/L not in it` : "Total P&L", tone(n.net)),
    T("Return on account", n.back == null || !ts.length ? null : `${signed(n.back)}%`, size ? `of ${shortMoney(size)}${accounts > 1 ? ` across ${accounts} accounts` : ""}` : "Add the size of your account", tone(n.back)),
    T("Average win", n.avgWin == null ? null : money(n.avgWin, true), n.avgWin == null ? "No wins yet" : `Largest ${most(wins)}`, "win"),
    T("Average loss", n.avgLoss == null ? null : money(-n.avgLoss), n.avgLoss == null ? "No losses yet" : `Largest −${most(losses)}`, "loss"),
    T("Win / loss size", ratio == null ? null : `${ratio.toFixed(2)}R`, "Avg win ÷ avg loss", (ratio ?? 0) >= 1 ? "win" : "loss"),
    T("Profit factor", n.factor == null ? null : n.factor === Infinity ? "No losses" : n.factor.toFixed(2), "Gross win ÷ gross loss", (n.factor ?? 0) >= 1 ? "win" : "loss"),
    T("Expectancy", n.expectancy == null ? null : money(n.expectancy, true), "Expected P&L per trade, overall", tone(n.expectancy)),
    T("Average risk", n.avgRisk == null ? null : money(n.avgRisk), n.avgRisk == null ? "Add a risk amount to trades" : n.riskShare == null ? `${ts.filter((t) => t.risk).length} trades with risk` : `${n.riskShare.toFixed(2)}% of account per trade`),
    T("Average R", n.avgR == null ? null : rText(n.avgR), n.avgR == null ? "P&L ÷ risk, per trade" : `Average result per trade (${rs(ts).length} with risk)`, tone(n.avgR)),
    T("Max drawdown", ts.length ? money(-drop) : null, !drop ? "No drawdown yet" : size ? `${((drop / size) * 100).toFixed(2)}% of account` : "Largest peak-to-trough drop", drop ? "loss" : ""),
    T("Setup quality", n.quality == null ? null : `${n.quality.toFixed(1)} / 5`, "Average setup quality"),
    T("A-grade setups", pct(rate(top)), `Win rate on 4–5★ setups${top.length ? ` (${top.length})` : ""}`, half(rate(top))),
    T("Most common mistake", worst?.tag.name ?? "None logged", worst ? `Logged ${worst.n}× · net ${money(worst.net, true)} on those trades` : "From your mistake tags", worst ? "loss" : ""),
    T("Clean trades", pct(rate(free)), `Win rate, no mistakes${free.length ? ` (${free.length})` : ""}`, half(rate(free))),
    T("Sharpe ratio", all.s?.toFixed(2) ?? null, all.s == null ? "Needs 2+ trades with a risk amount" : `All trades · ${all.words}`, tone(all.s), SHARPE),
    T("Sharpe · rules followed", ruled.s?.toFixed(2) ?? null, ruled.s == null ? "Needs 2+ trades marked Rules followed = Yes, with a risk amount" : `${ruled.words}${all.s == null ? "" : ` · ${signed(ruled.s - all.s)} vs all trades`}`, tone(ruled.s), SHARPE),
    T("Partials", String(part.length), !part.length ? "No trades with partials taken" : `Banked ${money(banked, true)} through partials${compared ? ` · ${many(compared, "trade")}: ${money(actual, true)} with partials vs ${money(held, true)} holding full size` : ""}`, compared ? tone(actual - held) : ""),
  ].map((t) => ({ ...t, value: t.value.replace("-", "−") }));
}

export const inOrder = (ts: Trade[]) => [...ts].sort((a, b) => (a.date + a.time).localeCompare(b.date + b.time) || a.created.localeCompare(b.created));

// ---- tables -------------------------------------------------------------------------------------------------------------

/** key: what to filter by when the row is picked; null when it can't be. */
export interface Row { key: string | null; label: string; n: Numbers; group?: string }
const row = (c: Config, key: string | null, label: string, ts: Trade[], group?: string): Row[] => (ts.length ? [{ key, label, n: numbers(ts, c), group }] : []);

const uniq = <T>(l: T[]) => [...new Set(l)];
export const byAccount = (ts: Trade[], c: Config) => c.accounts.flatMap((a) => row(c, a.id, a.name, ts.filter((t) => t.accountId === a.id)));
export const bySymbol = (ts: Trade[], c: Config) => c.symbols.flatMap((s) => row(c, s.id, s.name, ts.filter((t) => t.symbolId === s.id))).sort((a, b) => b.n.trades - a.n.trades || a.label.localeCompare(b.label));
export const OTHER = "other", NONE = "none";
export const strategyKey = (t: Trade) => (t.strategyOther ? OTHER : t.strategyId || NONE);
export const byStrategy = (ts: Trade[], c: Config) => [...c.strategies.flatMap((s) => row(c, s.id, s.name, ts.filter((t) => strategyKey(t) === s.id))),
  ...uniq(ts.map((t) => t.strategyOther).filter(Boolean)).sort().flatMap((o) => row(c, OTHER, `Other · ${o}`, ts.filter((t) => t.strategyOther === o))), ...row(c, NONE, "No strategy", ts.filter((t) => strategyKey(t) === NONE))];
export const bySession = (ts: Trade[], c: Config) => [...SESSIONS.flatMap((s) => row(c, s, s, ts.filter((t) => sessionOf(t, c.zone) === s))), ...row(c, null, "No time logged", ts.filter((t) => !t.time))];
const hour = (h: number) => `${h % 12 || 12} ${h % 24 < 12 ? "am" : "pm"}`;
export const byHour = (ts: Trade[], c: Config) => Array.from({ length: 24 }, (_, h) => row(c, String(h), `${hour(h)} – ${hour(h + 1)}`, ts.filter((t) => t.time && +t.time.slice(0, 2) === h))).flat();
export const byRisk = (ts: Trade[], c: Config) => [...row(c, null, "Full risk", ts.filter((t) => !t.reduced)), ...row(c, null, "Reduced risk", ts.filter((t) => t.reduced))];
export const byTag = (ts: Trade[], c: Config) => c.tags.flatMap((g) => row(c, g.id, g.name, ts.filter((t) => t.tagIds.includes(g.id)), g.category));
export const byAnswer = (q: Question, ts: Trade[], c: Config) => [...uniq(ts.flatMap((t) => (q.id in t.answers ? [t.answers[q.id]] : []))).sort((a, b) => (q.kind === "yesno" ? b - a : a - b))
  .flatMap((v) => row(c, null, answerWords(q, v), ts.filter((t) => t.answers[q.id] === v))), ...row(c, null, "Not answered", ts.filter((t) => !(q.id in t.answers)))];
export const byRating = (ts: Trade[], c: Config): Row[] => ([["Low · 0.5–2.5★", 0.5, 2.5], ["Middle · 3–3.5★", 3, 3.5], ["High · 4–5★", 4, 5]] as const)
  .map(([label, lo, hi]) => ({ key: null, label, n: numbers(ts.filter((t) => t.rating >= lo && t.rating <= hi), c) }));
/** The best of a table by net P/L. */
export const best = (rows: Row[]) => rows.filter((r) => r.key && r.key !== NONE).sort((a, b) => b.n.net - a.n.net)[0];

// ---- the review report --------------------------------------------------------------------------------------------------

export type Period = "week" | "month" | "all";
/** The Monday, or the 1st, a day belongs to. */
export const periodStart = (p: Period, day: string): string => (p === "month" ? `${day.slice(0, 7)}-01` : isoDay(fromIso(day)! - ((new Date(fromIso(day)!).getUTCDay() + 6) % 7) * DAY));
export const shiftPeriod = (p: Period, start: string, by: number): string => (p === "week" ? isoDay(fromIso(start)! + by * 7 * DAY) : isoDay(Date.UTC(+start.slice(0, 4), +start.slice(5, 7) - 1 + by, 1)));
export const inPeriod = <T extends { date: string }>(ts: T[], p: Period, start: string): T[] => (p === "all" ? ts : ts.filter((t) => t.date >= start && t.date < shiftPeriod(p, start, 1)));
export function periodName(p: Period, start: string): string {
  if (p === "all") return "All time";
  const month = (s: string) => MONTHS[+s.slice(5, 7) - 1];
  if (p === "month") return `${month(start)} ${start.slice(0, 4)}`;
  const end = isoDay(fromIso(start)! + 6 * DAY), bit = (s: string) => `${+s.slice(8)} ${month(s).slice(0, 3)}`;
  const first = start.slice(0, 4) !== end.slice(0, 4) ? `${bit(start)} ${start.slice(0, 4)}` : start.slice(0, 7) !== end.slice(0, 7) ? bit(start) : String(+start.slice(8));
  return `${first} – ${bit(end)} ${end.slice(0, 4)}`;
}
/** How many weeks or months from the first trade until now, quiet ones included. */
export function periodsSince(ts: Trade[], p: Period, today: string): number {
  if (!ts.length) return 0;
  const days = ts.map((t) => t.date).sort(), a = periodStart(p, days[0]), b = periodStart(p, today > days.at(-1)! ? today : days.at(-1)!);
  return p === "week" ? Math.round((fromIso(b)! - fromIso(a)!) / DAY / 7) + 1 : (+b.slice(0, 4) - +a.slice(0, 4)) * 12 + +b.slice(5, 7) - +a.slice(5, 7) + 1;
}
export function focus(ts: Trade[], c: Config, p: Period): string {
  const when = { week: "this week", month: "this month", all: "overall" }[p], worst = mistakeCosts(ts, c.tags)[0];
  return !ts.length ? "No trades to review yet." : !worst ? `No mistakes logged ${when}. Keep following your rules.`
    : worst.net >= 0 ? `None of your logged mistakes lost money ${when}. Keep following your rules.` : `${worst.tag.name} cost you ${money(-worst.net)} across ${many(worst.n, "trade")} ${when}.`;
}

// ---- missed reads -------------------------------------------------------------------------------------------------------

export function missedNumbers(l: Missed[]) {
  const r = l.map(missedR).filter((x): x is number => x != null), wins = r.filter((x) => x > 0).length, losses = r.filter((x) => x < 0).length;
  return { count: l.length, decided: wins + losses, winRate: wins + losses ? wins / (wins + losses) : null, avgR: avg(r), total: total(r), withR: r.length, waiting: l.filter((m) => !m.outcome).length };
}
export const missedRows = (l: Missed[]) => [...MISSED, ...(l.some((m) => !m.outcome) ? [["", "Not set yet"] as const] : [])].map(([k, label]) => ({ label, ...missedNumbers(l.filter((m) => m.outcome === k)) }));
