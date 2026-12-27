// The trades as a spreadsheet file.
import { fmtNum, round } from "../core/text";
import { answerWords, endingName, inR, nameOf, rrOf, sideWord, strategyOf } from "./calc";
import type { Config, Trade } from "./types";

/** Quoted where needed. Text that a spreadsheet would run as a formula gets a ' in front. */
const cell = (v: string | number | null) => {
  if (v == null) return "";
  if (typeof v === "number") return fmtNum(v);
  const s = /^[=+\-@\t\r]/.test(v) ? `'${v}` : v;
  return /[",\r\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
};

export function tradesCsv(trades: Trade[], c: Config): string {
  const questions = [...c.questions, ...c.strategies.flatMap((s) => s.checklist)].filter((q) => trades.some((t) => q.id in t.answers)), word = (b: boolean | null) => (b == null ? "" : b ? "Yes" : "No");
  const head = ["Date", "Entry time", "Exit time", "Account", "Symbol", "Contract", "Strategy", "Side", "Contracts", "Entry price", "Exit price", "Stop loss", "Take profit", "Risk ($)", "Planned R:R", "Outcome", "Result", "P/L ($)", "R", "Setup quality", "Reduced risk", "Rules followed", "Needs review", "Tags", "Notes", "Other", ...questions.map((q) => q.name)];
  const rows = [...trades].reverse().map((t) => { const r = inR(t), rr = rrOf(t); return [t.date, t.time, t.exitTime, nameOf(c.accounts, t.accountId), nameOf(c.symbols, t.symbolId), t.contract, strategyOf(c, t), sideWord(t.direction), t.contracts, t.entry, t.exit, t.stop, t.target, t.risk, rr && round(rr, 2),
    t.exits.length ? "Partials" : endingName(t.ending), t.result, t.pnl, r == null ? null : round(r, 2), t.rating || null, word(t.reduced), word(t.rules), word(t.review), t.tagIds.map((g) => nameOf(c.tags, g)).join("; "), t.notes, t.other, ...questions.map((q) => (q.id in t.answers ? answerWords(q, t.answers[q.id]) : ""))]; });
  return "﻿" + [head, ...rows].map((r) => r.map(cell).join(",")).join("\r\n") + "\r\n";
}
