// What the numbers of a trade come to.
import { fmtNum, fmtR, round } from "../core/text";
import { fmtTime, fromIso, isoDay, momentWords, toUtc } from "../core/time";
import type { Config, Ending, Exit, Missed, Question, Result, Side, Trade } from "./types";

export const ENDINGS: [Ending, string][] = [["tp", "Hit Take Profit"], ["sl", "Hit Stop Loss"], ["manual", "Closed Manually"], ["be", "Break-even"]];
export const endingName = (e: Ending) => ENDINGS.find(([k]) => k === e)?.[1] ?? "";
export const RESULTS: [Result, string][] = [["win", "Win"], ["loss", "Loss"], ["breakeven", "Breakeven"]];
export const resultOf = (pnl: number): Result => (round(pnl, 2) === 0 ? "breakeven" : pnl > 0 ? "win" : "loss");
export const inR = (t: Trade): number | null => (t.pnl != null && t.risk ? t.pnl / t.risk : null);
export const nameOf = (list: { id: string; name: string }[], id: string) => list.find((x) => x.id === id)?.name ?? "";
export const strategyOf = (c: Config, t: Pick<Trade, "strategyId" | "strategyOther">) => t.strategyOther || nameOf(c.strategies, t.strategyId);
export const sideWord = (d: Side) => (d === "long" ? "Long" : d === "short" ? "Short" : "");

/** Dollars the prices come to, before fees; null when something is missing. */
export function pricePnl(t: Pick<Trade, "direction" | "contracts" | "entry" | "exit">, point: number | null): number | null {
  if (point == null || !t.direction || !t.contracts || t.entry == null || t.exit == null) return null;
  return round((t.exit - t.entry) * (t.direction === "long" ? 1 : -1) * t.contracts * point, 2) + 0;
}

type Price = number | null;
export const sideOf = (entry: Price, stop: Price): Side => (entry == null || stop == null || entry === stop ? "" : stop < entry ? "long" : "short");
/** Planned reward for each dollar risked, or what is wrong with the prices. */
export function riskReward(entry: Price, stop: Price, target: Price): [number | null, string] {
  if (entry == null || stop == null || target == null) return [null, ""];
  const side = stop < entry && entry < target ? "long" : target < entry && entry < stop ? "short" : "";
  return side ? [Math.abs(target - entry) / Math.abs(entry - stop), side] : [null, "stop and target must be on opposite sides of entry"];
}
export const rrOf = (t: Pick<Trade, "rr" | "entry" | "stop" | "target">) => t.rr ?? riskReward(t.entry, t.stop, t.target)[0];

/** P/L from how the trade ended, or what is missing to work it out. */
export function endingPnl(ending: Ending, risk: Price, entry: Price, stop: Price, rr: Price, exit: Price): [number | null, string] {
  if (ending === "be") return [0, ""];
  if (!risk) return [null, "the risk ($)"];
  if (ending === "sl") return [-risk, ""];
  if (ending === "tp") return rr ? [risk * rr, ""] : [null, "the risk : reward (entry, stop loss and take profit, or type it)"];
  const missing = ([["entry price", entry], ["stop loss", stop], ["exit price", exit]] as const).filter(([, v]) => v == null).map(([n]) => n);
  if (missing.length) return [null, missing.join(", ")];
  if (entry === stop) return [null, "a stop loss different from the entry"];
  return [(risk * (exit! - entry!)) / (entry! - stop!), ""];
}
/** When one exit was, what closed it and what it made in R: only what is known. */
export function exitFacts(x: Pick<Exit, "at" | "by" | "auto"> & { pnl: number | null }, risk: number | null, date: string): string[] {
  const when = x.at ? (x.at.slice(0, 10) === date ? fmtTime(x.at.slice(11, 16)) : momentWords(x.at.slice(0, 10), x.at.slice(11, 16))) : "";
  return [when, x.by || (x.auto ? "TP or SL not in the file" : ""), x.pnl != null && risk ? fmtR(x.pnl / risk) : ""].filter(Boolean);
}
/** P/L of one exit that closed a share of the position. */
export function exitPnl(risk: Price, entry: Price, stop: Price, price: Price, share: number | null): number | null {
  return !risk || share == null || entry == null || stop == null || price == null || entry === stop ? null : (risk * share * (price - entry)) / (entry - stop);
}

// ---- missed reads -------------------------------------------------------------------------------------------------------

export const MISSED: [Missed["outcome"], string][] = [["stopped", "Stopped out, no partial"], ["partial_tp", "Partial hit, then full TP"], ["partial_be", "Partial hit, then breakeven"],
  ["partial_sl", "Partial hit, then original stop"], ["full", "Full TP, no partial set"]];
export const PARTIAL_SHARE = 50;
/** What a missed read would have made, in R. */
export function missedR({ outcome, entry, stop, target, partial, share }: Pick<Missed, "outcome" | "entry" | "stop" | "target" | "partial" | "share">): number | null {
  if (outcome === "stopped") return -1;
  const full = riskReward(entry, stop, target)[0];
  if (outcome === "full") return full;
  if (!outcome || partial == null || entry == null || stop == null || entry === stop) return null;
  const part = (partial - entry) / (entry - stop), f = (share && share > 0 && share < 100 ? share : PARTIAL_SHARE) / 100;
  if (part <= 0 || (full != null && part >= full)) return null;
  return outcome === "partial_tp" ? (full == null ? null : f * part + (1 - f) * full) : outcome === "partial_be" ? f * part : f * part - (1 - f);
}

// ---- in words -----------------------------------------------------------------------------------------------------------

const QUALITY = ["", "Poor", "Below average", "Average", "Good", "A+ setup"];
export function qualityWords(q: number): string {
  const lo = Math.floor(q);
  return !q ? "Not rated" : q === lo ? QUALITY[lo] : lo ? `${QUALITY[lo]}–${QUALITY[lo + 1]}` : QUALITY[1];
}
export const starsText = (q: number): string => { const n = Math.floor(q), half = q - n >= 0.5; return q ? "★".repeat(n) + (half ? "½" : "") + "☆".repeat(5 - n - +half) : ""; };

export const answerOptions = (q: Question): [string, string][] =>
  q.kind === "yesno" ? [["1", "Yes"], ["0", "No"]] : q.kind === "rating" ? ["1", "2", "3", "4", "5"].map((n) => [n, n]) : q.options.map((o, i) => [String(i + 1), o]);
export const answerWords = (q: Question, v: number | undefined): string => (v == null ? "–" : q.kind === "rating" ? `${v} / 5` : answerOptions(q).find(([k]) => k === String(v))?.[1] ?? "–");

export function heldFor(t: Pick<Trade, "time" | "exitTime" | "exitDays">): string {
  if (!t.time || !t.exitTime) return "";
  const at = (s: string) => +s.slice(0, 2) * 60 + +s.slice(3), m = at(t.exitTime) - at(t.time) + t.exitDays * 1440, h = Math.floor(m / 60);
  return m < 0 ? "" : h && m % 60 ? `${h}h ${m % 60}m` : h ? `${h}h` : `${m}m`;
}
export const riskShare = (c: Config, t: Pick<Trade, "accountId" | "risk">): number | null => { const size = c.accounts.find((a) => a.id === t.accountId)?.size; return size && t.risk ? (t.risk / size) * 100 : null; };
export const shortMoney = (v: number) => (v >= 1000 && v % 100 === 0 ? `$${fmtNum(v / 1000)}K` : `$${v.toLocaleString("en-US")}`);

// ---- trading sessions ---------------------------------------------------------------------------------------------------

const OPENS = [["Sydney", "Australia/Sydney", "09:00"], ["Asian", "Asia/Tokyo", "09:00"], ["London", "Europe/London", "08:00"], ["New York", "America/New_York", "09:30"]] as const;
export const SESSIONS = OPENS.map(([n]) => n as string);
const openings = new Map<string, [number, string][]>();
/** The session a trade was entered in: whichever market opened last. Each opens at its own local time, so clock changes are followed. */
export function sessionOf(t: Pick<Trade, "date" | "time">, zone: string): string {
  const at = t.time ? fromIso(`${t.date}T${t.time}`) : null;
  if (at == null) return "";
  if (!openings.has(t.date)) openings.set(t.date, OPENS.flatMap(([name, z, time]) => [-2, -1, 0, 1].map((d): [number, string] => [toUtc(fromIso(`${isoDay(fromIso(t.date)! + d * 86_400_000)}T${time}`)!, z), name])).sort((a, b) => a[0] - b[0]));
  const utc = toUtc(at, zone);
  return openings.get(t.date)!.filter(([o]) => o <= utc).at(-1)?.[1] ?? "";
}

// ---- totals -------------------------------------------------------------------------------------------------------------

export interface Summary { count: number; total: number; unknown: number; wins: number; losses: number; be: number; winRate: number | null; r: number | null; avgR: number | null }
const sum = (v: number[]) => v.reduce((a, b) => a + b, 0);
/** unknown: trades whose P/L isn't known. They count as trades, and as a win or a loss, but not in the dollars. */
export function summarise(trades: Trade[]): Summary {
  const known = trades.filter((t) => t.pnl != null), wins = trades.filter((t) => t.result === "win").length, losses = trades.filter((t) => t.result === "loss").length;
  const r = trades.map(inR).filter((x): x is number => x != null), decided = wins + losses;
  return { count: trades.length, total: round(sum(known.map((t) => t.pnl!)), 2), unknown: trades.length - known.length, wins, losses, be: trades.length - decided,
    winRate: decided ? (wins / decided) * 100 : null, r: r.length ? sum(r) : null, avgR: r.length ? sum(r) / r.length : null };
}
