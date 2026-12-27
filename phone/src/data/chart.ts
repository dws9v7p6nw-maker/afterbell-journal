// "View on chart": the TradingView page of the market a trade was in.
import { DAY, fromIso, yearOf } from "../core/time";
import { canonical, symbolRoot } from "../core/symbols";
import type { Config, Trade } from "./types";
import { nameOf } from "./calc";

const EXCHANGE: Record<string, string> = { MGC: "COMEX_MINI", GC: "COMEX", SIL: "COMEX_MINI", SI: "COMEX", MNQ: "CME_MINI", NQ: "CME_MINI", MES: "CME_MINI", ES: "CME_MINI", M2K: "CME_MINI", RTY: "CME_MINI",
  MYM: "CBOT_MINI", YM: "CBOT_MINI", MCL: "NYMEX", CL: "NYMEX" };
const CODES = "FGHJKMNQUVXZ", at = (y: number, m: number, d: number) => Date.UTC(y, m, d);

/** The contract most of the trading was in on a day: "MNQZ2026". "" for markets whose changeover isn't known here. */
export function frontContract(symbol: string, date: string): string {
  const root = symbolRoot(symbol.trim().toUpperCase()), day = fromIso(date);
  if (day == null) return "";
  const gold = root === "MGC" || root === "GC", index = /^(MNQ|NQ|MES|ES|M2K|RTY|MYM|YM)$/.test(root);
  if (!gold && !index) return "";
  for (let n = 0, y = yearOf(day), m = new Date(day).getUTCMonth(); n < 8; n++, m++) {
    const year = y + Math.floor(m / 12), month = m % 12, code = CODES[month];
    if (!(gold ? "GJMQVZ" : "HMUZ").includes(code)) continue;
    let last: number;                                       // from this day on, the next contract
    if (index) { const first = new Date(at(year, month, 1)).getUTCDay(); last = at(year, month, 1 + ((12 - first) % 7) + 14) - 8 * DAY; }   // 8 days before the third Friday
    else {                                                  // 2 business days before the last business day of the month before
      last = at(year, month, 0);
      for (let left = 2; ; last -= DAY) { const w = new Date(last).getUTCDay(); if (w % 6 && left-- === 0) break; }
    }
    if (day < last) return `${root}${code}${year}`;
  }
  return "";
}

const INTERVAL: Record<string, string> = { daily: "D", weekly: "W", monthly: "M" };
export function chartUrl(t: Pick<Trade, "symbolId" | "contract" | "date" | "images">, c: Config): string {
  const name = nameOf(c.symbols, t.symbolId), root = symbolRoot(name.trim().toUpperCase()), contract = canonical(t.contract || frontContract(name, t.date), +t.date.slice(0, 4));
  const exchange = EXCHANGE[root], symbol = exchange ? `${exchange}:${contract || `${root}1!`}` : name;
  const tf = t.images.map((i) => i.timeframe.trim().toLowerCase()).find((x) => x in INTERVAL || /^\d+(m|h)$/.test(x)) ?? "15m";
  const interval = INTERVAL[tf] ?? String(parseInt(tf) * (tf.endsWith("h") ? 60 : 1));
  return `https://www.tradingview.com/chart/?symbol=${encodeURIComponent(symbol)}&interval=${interval}`;
}
