// Changing the lists in Settings without ever losing what is on a trade.
import { round } from "../core/text";
import { fromIso } from "../core/time";
import { pricePnl, resultOf } from "./calc";
import type { Config, Item, Journal, Question, Trade } from "./types";

export type ListName = "accounts" | "strategies" | "symbols" | "tags";
export const FIELD = { accounts: "accountId", strategies: "strategyId", symbols: "symbolId" } as const;

export const usedBy = (list: ListName, id: string, { trades, missed }: Pick<Journal, "trades" | "missed">): number =>
  trades.filter((t) => (list === "tags" ? t.tagIds.includes(id) : t[FIELD[list]] === id)).length + (list === "symbols" || list === "strategies" ? missed.filter((m) => m[FIELD[list]] === id).length : 0);
export const answered = (q: string, trades: Trade[]): boolean => trades.some((t) => q in t.answers);

/** "" when the name can be used. */
export function nameProblem(list: Item[], id: string, name: string): string {
  if (!name.trim()) return "Give it a name.";
  return list.some((x) => x.id !== id && x.name.trim().toLowerCase() === name.trim().toLowerCase()) ? `There is already one called “${name.trim()}”.` : "";
}

/** A checklist as edited. A question that trades have answers to is hidden, not deleted. */
export const mergeChecklist = (before: Question[], after: Question[], trades: Trade[]): Question[] => [
  ...after.filter((q) => q.name.trim()).map((q) => ({ ...q, name: q.name.trim() })),
  ...before.filter((q) => !after.some((x) => x.id === q.id && x.name.trim()) && answered(q.id, trades)).map((q) => ({ ...q, hidden: true })),
];


/** The trades of a symbol whose P/L can now be worked out, because its dollar value is known. */
export function nowKnown(symbolId: string, point: number | null, trades: Trade[], now = new Date().toISOString()): Trade[] {
  if (point == null) return [];
  return trades.filter((t) => t.symbolId === symbolId && t.pnl == null).flatMap((t) => {
    const whole = t.fills.length > 0 && Math.abs(t.fills.reduce((s, f) => s + (f.side === "buy" ? f.qty : -f.qty), 0)) < 1e-9;
    const pnl = whole ? round(t.fills.reduce((s, f) => s + (f.side === "sell" ? 1 : -1) * f.qty * f.price, 0) * point, 2) + 0 : t.fills.length ? null : pricePnl(t, point);
    if (pnl == null) return [];
    const loss = t.fills.length ? null : pricePnl({ ...t, exit: t.stop }, point);   // an import may have left the risk out on purpose
    return [{ ...t, pnl, result: resultOf(pnl), risk: t.risk ?? (loss != null && loss < 0 ? -loss : null), updated: now }];
  });
}

/** A backup is due after ten changes, or two weeks after the last one when anything changed. */
export function backupDue(c: Config, now = Date.now()): boolean {
  if (c.changes >= 10) return true;
  return c.changes > 0 && c.lastBackup != null && fromIso(c.lastBackup.slice(0, 10)) != null && now - Date.parse(c.lastBackup) > 14 * 86_400_000;
}
