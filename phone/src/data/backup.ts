// The backup file: the whole journal as one readable file. The first line is the journal, then one line for each screenshot. A file that is damaged, cut short or isn't a backup is refused before
// anything in the journal is touched.
import { fromIso, zoneExists } from "../core/time";
import type { Choices, Config, Journal, Missed, Trade } from "./types";
import { upgradeJournal } from "./upgrade";

const APP = "trading-journal", FORMAT = 2;

const TABLE = Uint32Array.from({ length: 256 }, (_, c) => { for (let k = 0; k < 8; k++) c = (c >>> 1) ^ (c & 1 ? 0xedb88320 : 0); return c; });
/** A check number: it changes when a single character of the text does. */
export function checksum(text: string): string {
  let c = 0xffffffff;
  for (const b of new TextEncoder().encode(text)) c = (c >>> 8) ^ TABLE[(c ^ b) & 255];
  return ((c ^ 0xffffffff) >>> 0).toString(16).padStart(8, "0");
}

export function makeBackup({ config, trades, missed, choices }: Journal, images: [string, string][] = [], now = new Date()): { name: string; lines: string[] } {
  const journal = JSON.stringify({ config, trades, missed, choices });
  const head = { app: APP, format: FORMAT, saved: now.toISOString(), trades: trades.length, images: images.length, check: checksum(journal) };
  const day = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}-${String(now.getDate()).padStart(2, "0")}`;
  return { name: `Recap Journal backup ${day}.json`, lines: [`${JSON.stringify(head).slice(0, -1)},"journal":${journal}}`, ...images.map(([id, data]) => JSON.stringify({ id, check: checksum(id + data), data }))] };
}

export class BackupError extends Error {}
const other = () => new BackupError("This isn’t a Recap Journal backup file. Choose the .json file you saved from Settings.");
export interface Backup { saved: string; journal: Journal; images: [string, string][] }

/** The lines of a file, one at a time: with many screenshots it can be too big for one piece of text. */
export async function fileLines(file: Blob): Promise<string[]> {
  if (!(await file.slice(0, 1000).text()).includes(APP)) throw other();        // a film, say: not worth reading to the end
  const lines: string[] = [], reader = file.stream().pipeThrough(new TextDecoderStream() as unknown as ReadableWritablePair<string, Uint8Array>).getReader();
  for (let rest: string[] = [], r = await reader.read(); ; r = await reader.read()) {
    if (r.done) { lines.push(rest.join("")); break; }
    const bits = r.value.split("\n");
    rest.push(bits[0]);
    if (bits.length > 1) { lines.push(rest.join(""), ...bits.slice(1, -1)); rest = [bits.at(-1)!]; }
  }
  return lines.filter((l) => l.trim());
}

// ---- checking every field, so a wrong file can never half-fill the journal ---------------------------------------------

type Check = (v: unknown) => boolean;
const str: Check = (v) => typeof v === "string";
const num: Check = (v) => typeof v === "number" && Number.isFinite(v);
const bool: Check = (v) => typeof v === "boolean";
const or = (...c: Check[]): Check => (v) => c.some((f) => f(v));
const nil: Check = (v) => v === null;
const none: Check = (v) => v === undefined;
const one = (...of: unknown[]): Check => (v) => of.includes(v);
const list = (c: Check): Check => (v) => Array.isArray(v) && v.every(c);
const plainObject = (v: unknown): v is Record<string, unknown> => typeof v === "object" && v !== null && !Array.isArray(v);
const map = (c: Check): Check => (v) => plainObject(v) && Object.values(v).every(c);
const shape = (s: Record<string, Check>): Check => (v) => plainObject(v) && Object.entries(s).every(([k, c]) => c(v[k]));
const day: Check = (v) => typeof v === "string" && /^\d{4}-\d\d-\d\d$/.test(v) && fromIso(v) != null;
const time: Check = (v) => v === "" || (typeof v === "string" && /^\d\d:\d\d$/.test(v) && fromIso(`2000-01-01T${v}`) != null);
const maybe = or(num, nil);
const moment: Check = (v) => typeof v === "string" && !Number.isNaN(Date.parse(v));

const item = { id: (v: unknown) => str(v) && v !== "", name: str, hidden: bool };
const questions = list(shape({ ...item, kind: one("yesno", "rating", "choice"), options: list(str) }));
const CONFIG: Record<keyof Config, Check> = {
  zone: (v) => typeof v === "string" && zoneExists(v),
  accounts: list(shape({ ...item, size: maybe })), tags: list(shape({ ...item, category: str, group: str, mistake: bool })), symbols: list(shape({ ...item, point: maybe })),
  strategies: list(shape({ ...item, checklist: questions })), questions, timeframes: list(str),
  lastBackup: or(moment, nil), changes: num,
};
const side = one("buy", "sell"), images = list(shape({ id: item.id, timeframe: str })), ending = one("tp", "sl", "manual", "be", "");
const TRADE: Record<keyof Trade, Check> = {
  id: item.id, date: day, time, exitTime: time, exitDays: num, accountId: str, symbolId: str, strategyId: str, strategyOther: str, tagIds: list(str), contract: str,
  direction: one("long", "short", ""), contracts: maybe, entry: maybe, exit: maybe, stop: maybe, target: maybe, targets: list(num), rr: maybe, risk: maybe, pnl: maybe,
  ending, pnlTyped: bool, exits: list(shape({ kind: one("partial", "runner"), price: maybe, size: maybe, pnl: num, typed: bool, ending, at: or(str, none), by: or(str, none), auto: or(bool, none) })), reduced: bool, rules: or(bool, nil), review: bool, other: str, images,
  result: one("win", "loss", "breakeven"), rating: num, notes: str, answers: map(num), check: str,
  fills: list(shape({ key: str, orderId: str, symbol: str, root: str, side, qty: num, price: num, at: (v) => typeof v === "string" && fromIso(v) != null, opens: bool })),
  source: one("typed", "sample", "tradovate", "deepcharts", "generic"), importId: str, created: str, updated: str,
};
const MISSED: Record<keyof Missed, Check> = {
  id: item.id, date: day, time, symbolId: str, strategyId: str, direction: one("long", "short", ""), entry: maybe, stop: maybe, target: maybe, partial: maybe, share: maybe,
  outcome: one("stopped", "partial_tp", "partial_be", "partial_sl", "full", ""), notes: str, images, created: str, updated: str,
};
const CHOICES: Record<keyof Choices, Check> = { look: str, mode: str };
/** The first field that isn't right, or "". */
const wrong = (v: unknown, s: Record<string, Check>): string => (plainObject(v) ? Object.keys(s).find((k) => !s[k](v[k])) ?? "" : "everything");

export function readBackup(lines: string[]): Backup {
  const text = lines[0] ?? "";
  let file: unknown;
  try {
    file = JSON.parse(text.replace(/^\ufeff/, ""));
  } catch {
    try { file = JSON.parse(lines.join("\n").replace(/^\ufeff/, "")); lines = []; } catch { /* neither today's kind nor the first one, which had two lines */ }
  }
  if (file === undefined) {
    throw text.includes(`"app":"${APP}"`) ? new BackupError("This backup file is cut short or damaged, so it can’t be restored. Your journal wasn’t touched.") : other();
  }
  if (!plainObject(file) || file.app !== APP) throw other();
  if (file.format !== 1 && file.format !== FORMAT) throw new BackupError("This backup was made by a newer version of the journal. Refresh this page to update, then try again.");
  const damaged = new BackupError("This backup file has been changed or damaged since it was saved, so it can’t be restored. Your journal wasn’t touched.");
  if (!plainObject(file.journal) || checksum(JSON.stringify(file.journal)) !== file.check) throw damaged;
  let journal = file.journal as unknown as Journal;
  if (file.format === 1) try { journal = upgradeJournal(journal); } catch { throw new BackupError("This backup’s settings can’t be read. Your journal wasn’t touched."); }
  const pictures = file.format === 1 ? [] : lines.slice(1).map((l): [string, string] => {
    let p: unknown;
    try { p = JSON.parse(l); } catch { throw damaged; }
    if (!plainObject(p) || typeof p.id !== "string" || typeof p.data !== "string" || !p.data.startsWith("data:image/") || checksum(p.id + p.data) !== p.check) throw damaged;
    return [p.id, p.data];
  });
  if (file.format === FORMAT && pictures.length !== file.images) throw new BackupError("This backup is missing some of its screenshots: the file is cut short. Your journal wasn’t touched.");
  const bad = wrong(journal.config, CONFIG) || (journal.choices && wrong(journal.choices, CHOICES));
  if (bad) throw new BackupError(`This backup’s settings can’t be read (${bad}). Your journal wasn’t touched.`);
  if (!Array.isArray(journal.trades) || journal.trades.length !== file.trades) throw new BackupError("This backup is missing some of its trades. Your journal wasn’t touched.");
  const ids = new Set<string>(), { accounts, symbols } = journal.config;
  journal.trades.forEach((t, i) => {
    const field = wrong(t, TRADE) || (ids.has(t.id) ? "id" : !accounts.some((a) => a.id === t.accountId) ? "account" : !symbols.some((s) => s.id === t.symbolId) ? "symbol" : "");
    if (field) throw new BackupError(`Trade ${i + 1} in this backup can’t be read (${field}). Your journal wasn’t touched.`);
    ids.add(t.id);
  });
  if (!Array.isArray(journal.missed) || journal.missed.some((m) => wrong(m, MISSED))) throw new BackupError("This backup’s missed reads can’t be read. Your journal wasn’t touched.");
  return { saved: moment(file.saved) ? (file.saved as string) : "", journal, images: pictures };
}
