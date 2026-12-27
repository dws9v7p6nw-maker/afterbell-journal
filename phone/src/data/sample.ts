// Made-up trades, to look around with. Never real: the prices come from a small random-number recipe.
import { round } from "../core/text";
import { DAY, isoDay } from "../core/time";
import { pricePnl, resultOf } from "./calc";
import { newId, SAMPLE_SYMBOL, symbolItem } from "./store";
import type { Config, SymbolItem, Trade } from "./types";

const BASE: Record<string, [price: number, tick: number, stop: number]> = { MNQ: [21400, 0.25, 20], MES: [6050, 0.25, 6], MGC: [2890, 0.1, 4] };
const NOTES = ["", "Sample note: waited for the pullback and took it.", "", "Sample note: got in late, the move was nearly over.", "", ""];

/** Symbols the made-up trades bring when the journal has none of its own to use (a new journal has no symbols).
 * store.ts keeps a note of exactly what one Look around brought, and only those can go again, with the last made-up trade, and only if
 * you never changed or used them. A name the journal already has (in any case) is never brought again: when every name is taken, they
 * come as "Sample MNQ" and so on. An id one of your symbols still has isn't used again either. */
export { SAMPLE_SYMBOL };
const ROOTS = Object.keys(BASE);
const nameKey = (name: string) => name.trim().toUpperCase();
/** Which made-up market a symbol stands for: its own name, or for one the made-up trades brought, its id. */
const rootOf = (s: SymbolItem) => (nameKey(s.name) in BASE ? nameKey(s.name) : ROOTS.find((r) => s.id === SAMPLE_SYMBOL + r || s.id.startsWith(`${SAMPLE_SYMBOL}${r}-`)));
const ownUsable = (c: Config) => c.symbols.filter((s) => nameKey(s.name) in BASE && s.point != null);
export function sampleSymbols(c: Config): SymbolItem[] {
  if (ownUsable(c).length) return [];
  const taken = new Set(c.symbols.map((s) => nameKey(s.name))), ids = new Set(c.symbols.map((s) => s.id)), free = ROOTS.filter((r) => !taken.has(r));
  const named = (r: string) => {
    if (free.length) return r;
    let name = `Sample ${r}`;
    for (let n = 2; taken.has(nameKey(name)); n++) name = `Sample ${r} ${n}`;
    taken.add(nameKey(name));
    return name;
  };
  return (free.length ? free : ROOTS).map((r) => ({ ...symbolItem(r), name: named(r), id: ids.has(SAMPLE_SYMBOL + r) ? `${SAMPLE_SYMBOL}${r}-${newId()}` : SAMPLE_SYMBOL + r }));
}
/** The made-up trades use the lists a new journal starts with. */
export const canSample = (c: Config) => c.accounts.length > 0;

/** brought: the symbols they bring with them (worked out once, so the trades and the journal agree on their ids). */
export function sampleTrades(c: Config, today: number, brought = sampleSymbols(c)): Trade[] {
  const usable = [...ownUsable(c), ...brought].map((symbol) => ({ symbol, root: rootOf(symbol)! }));
  let seed = 41;
  const rnd = () => { seed = (seed * 16807) % 2147483647; return seed / 2147483647; };
  const pick = <T>(l: T[]) => l[Math.floor(rnd() * l.length)];
  const out: Trade[] = [];
  for (let back = 0; back < 45; back++) {
    const day = today - back * DAY, weekday = new Date(day).getUTCDay();
    if (weekday === 0 || weekday === 6 || (back > 0 && rnd() < 0.3)) continue;
    for (let n = rnd() < 0.35 ? 2 : 1; n > 0; n--) {
      const { symbol, root } = pick(usable), strategy = c.strategies.length ? pick(c.strategies) : null;
      const [price, tick, gap] = BASE[root], snap = (v: number) => round(Math.round(v / tick) * tick, 2);
      const long = rnd() < 0.55, way = long ? 1 : -1, contracts = 1 + Math.floor(rnd() * 3);
      const entry = snap(price * (1 + (rnd() - 0.5) * 0.02)), stop = snap(entry - way * gap), target = snap(entry + way * gap * 2), roll = rnd();
      const exit = roll < 0.42 ? target : roll < 0.84 ? stop : roll < 0.9 ? entry : snap(entry + way * gap * 0.8);
      const shape = { direction: long ? ("long" as const) : ("short" as const), contracts, entry, exit };
      const pnl = pricePnl(shape, symbol.point)!, hour = 9 + Math.floor(rnd() * 5), minute = Math.floor(rnd() * 60), at = (h: number) => `${String(h).padStart(2, "0")}:${String(minute).padStart(2, "0")}`;
      out.push({ id: newId(), date: isoDay(day), time: at(hour + (n > 1 ? 3 : 0)), exitTime: at(hour + (n > 1 ? 4 : 1)), exitDays: 0, accountId: c.accounts[0].id, symbolId: symbol.id,
        strategyId: strategy?.id ?? "", strategyOther: strategy ? "" : pick(["Sample strategy A", "Sample strategy B"]), tagIds: c.tags.length && rnd() < 0.4 ? [pick(c.tags).id] : [], contract: "", ...shape, stop, target, targets: [target], rr: null, ending: exit === target ? "tp" : exit === stop ? "sl" : exit === entry ? "be" : "manual", pnlTyped: false, exits: [], reduced: rnd() < 0.2, rules: rnd() < 0.7, review: rnd() < 0.1, other: "", images: [], risk: -pricePnl({ ...shape, exit: stop }, symbol.point)!,
        pnl, result: resultOf(pnl), rating: 1 + Math.floor(rnd() * 9) / 2, notes: pick(NOTES), check: "", fills: [], source: "sample", importId: "",
        answers: Object.fromEntries([...(strategy?.checklist ?? []), ...c.questions].map((q) => [q.id, q.kind === "yesno" ? +(rnd() < 0.7) : 1 + Math.floor(rnd() * (q.kind === "choice" ? q.options.length : 5))])),
        created: new Date(day).toISOString(), updated: new Date(day).toISOString() });
    }
  }
  return out;
}

/** The save that brings the made-up trades, with the symbols they need. It does nothing once the journal has a trade.
 * If another tab gave a symbol one of their names in the meantime, nothing is brought (no two symbols may share a name). */
export function lookAround(c: Config, today: number) {
  const brought = sampleSymbols(c);
  return { put: sampleTrades(c, today, brought), lookAround: true,
    config: (now: Config) => {
      const fresh = brought.filter((x) => !now.symbols.some((y) => y.id === x.id));
      if (fresh.some((x) => now.symbols.some((y) => nameKey(y.name) === nameKey(x.name)))) throw new Error("A symbol was changed in another tab, so nothing was added. Tap Look around again.");
      return { ...now, symbols: [...now.symbols, ...fresh] };
    } };
}
