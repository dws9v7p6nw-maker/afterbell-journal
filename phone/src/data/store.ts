// The journal, kept in this browser (IndexedDB). Nothing is ever sent anywhere. Every change is one transaction: it is either
// saved completely or not at all, and an error is always passed on to the screen that asked.
import { deviceZone } from "../core/time";
import { specPoint } from "../core/specs";
import { setOwnPoints } from "../core/symbols";
import { note } from "./errors";
import type { Choices, Config, Item, Journal, Missed, SymbolItem, Trade } from "./types";
import { TIMEFRAMES, upgradeConfig, upgradeJournal, upgradeTrade } from "./upgrade";

const NAME = "trading-journal";
export const newId = (): string => crypto.getRandomValues(new Uint32Array(4)).reduce((s, n) => s + n.toString(36).padStart(7, "0"), "");
export const item = (name: string): Item => ({ id: newId(), name, hidden: false });
export const symbolItem = (root: string) => ({ ...item(root), point: specPoint(root) });
/** How the ids of the symbols the made-up trades bring start (see sample.ts). */
export const SAMPLE_SYMBOL = "sample-";
/** Where the note is kept of the symbols the made-up trades brought with them and that are still theirs: just as they were brought,
 * and never used by anything of yours. Only these can go again, with the last made-up trade. The moment you change one in Settings
 * (name, dollar value, hidden) or a trade or missed read of yours uses it, it leaves the note and is yours for good, whatever happens to
 * that trade later. Looking around again starts a new note with only what that time brought: a symbol already here is never on it. */
const BROUGHT = "brought";
/** Journals from before the note: a symbol a made-up trade brought, judged by how it looks (its id, name and dollar value). */
const asBrought = (x: SymbolItem) =>
  !x.hidden && x.point === specPoint(x.name) && (x.id === SAMPLE_SYMBOL + x.name || x.id.startsWith(`${SAMPLE_SYMBOL}${x.name}-`));
const sameSymbol = (a: SymbolItem | undefined, b: SymbolItem) =>
  !!a && Object.keys({ ...a, ...b }).every((k) => a[k as keyof SymbolItem] === b[k as keyof SymbolItem]);

/** What a new journal starts with: no strategies and no rules of anyone else's. Every list can be changed. */
export function freshConfig(): Config {
  const mistake = (name: string) => ({ ...item(name), category: "Mistakes", group: "", mistake: true });
  return {
    zone: deviceZone(),
    accounts: [{ ...item("My account"), size: null }],
    strategies: [], questions: [],
    symbols: [],   // none: you add your own
    tags: ["Chased market", "FOMO entry", "Revenge trade", "Moved stop loss", "Closed trade for no reason", "Oversized position", "Exited too early", "Held too long"].map(mistake),
    timeframes: TIMEFRAMES, lastBackup: null, changes: 0,
  };
}

// ---- IndexedDB ------------------------------------------------------------------------------------------------------

const STORES = ["trades", "kv", "missed", "images"] as const;
type Stores = Record<(typeof STORES)[number], IDBObjectStore>;
let opening: Promise<IDBDatabase> | null = null;
function open(): Promise<IDBDatabase> {
  opening ??= new Promise<IDBDatabase>((resolve, reject) => {
    const r = indexedDB.open(NAME, 2);
    r.onupgradeneeded = (e) => {
      const db = r.result, tx = r.transaction!;
      if (e.oldVersion < 1) { db.createObjectStore("trades", { keyPath: "id" }); db.createObjectStore("kv"); }
      db.createObjectStore("missed", { keyPath: "id" }); db.createObjectStore("images");
      if (e.oldVersion !== 1) return;
      const trades = tx.objectStore("trades"), kv = tx.objectStore("kv"), all = trades.getAll(), config = kv.get("config"), safety = kv.get("safety");
      all.onsuccess = () => all.result.forEach((t) => trades.put(upgradeTrade(t)));
      config.onsuccess = () => { if (config.result) kv.put(upgradeConfig(config.result), "config"); };
      safety.onsuccess = () => { if (safety.result) kv.put({ ...safety.result, journal: upgradeJournal(safety.result.journal) }, "safety"); };
    };
    r.onsuccess = () => {
      r.result.onclose = () => { opening = null; };
      r.result.onversionchange = () => { r.result.close(); opening = null; };
      resolve(r.result);
    };
    r.onerror = () => reject(r.error?.name === "VersionError" ? new Error("A newer version of Recap Journal has been used in this browser. Copy anything you haven’t saved, then refresh this page to get it. Your journal is safe.") : r.error);
    r.onblocked = () => reject(new Error("The journal is open in another tab that needs closing first."));
  }).catch((e) => { opening = null; throw e; });
  return opening;
}
const get = <T>(r: IDBRequest<T>): Promise<T> => new Promise((ok, no) => { r.onsuccess = () => ok(r.result); r.onerror = () => no(r.error); });

/** Runs one transaction over everything. Throwing inside it undoes all of it. */
async function transaction<T>(mode: IDBTransactionMode, work: (s: Stores) => Promise<T>): Promise<T> {
  const tx = (await open()).transaction(STORES, mode, { durability: "strict" });
  const done = new Promise<void>((ok, no) => {
    tx.oncomplete = () => ok();
    tx.onabort = () => no(tx.error?.name === "QuotaExceededError" ? new Error("This device has no room left for the journal. Nothing was saved.") : tx.error ?? new Error("Nothing was saved."));
  });
  done.catch(() => {});   // reported below
  let out: T;
  try { out = await work(Object.fromEntries(STORES.map((n) => [n, tx.objectStore(n)])) as Stores); } catch (e) {
    try { tx.abort(); } catch { await done; }          // it has stopped by itself, and knows why
    throw e;
  }
  await done;
  return out;
}

/** Deletes the pictures nothing uses any more: no trade, no missed read, and not the copy put aside. */
async function sweep(s: Stores) {
  const [trades, missed, safety, ids] = await Promise.all([get<Trade[]>(s.trades.getAll()), get<Missed[]>(s.missed.getAll()), get<Safety | undefined>(s.kv.get("safety")), get(s.images.getAllKeys())]);
  const used = new Set([trades, missed, safety?.journal.trades ?? [], safety?.journal.missed ?? []].flatMap((l) => l.flatMap((x) => x.images.map((i) => i.id))));
  for (const id of ids) if (!used.has(id as string)) s.images.delete(id);
}

// ---- what the screens see ---------------------------------------------------------------------------------------------

export interface Safety { at: string; why: string; journal: Journal; brought?: SymbolItem[] }   // the journal as it was before a restore or an erase
export interface State extends Journal { safety: Pick<Safety, "at" | "why"> | null }

let state: State = { config: freshConfig(), trades: [], missed: [], safety: null };
const listeners = new Set<() => void>();
export const subscribe = (f: () => void) => { listeners.add(f); return () => { listeners.delete(f); }; };
export const current = () => state;

const channel = typeof BroadcastChannel === "undefined" ? null : new BroadcastChannel(NAME);
channel?.addEventListener("message", () => { void load().catch(() => {}); });   // changed in another tab

const newest = (a: Trade | Missed, b: Trade | Missed) => (b.date + b.time).localeCompare(a.date + a.time) || b.created.localeCompare(a.created);

/** Everything in use, just as it is kept. */
export const stored = () => transaction("readonly", (s) =>
  Promise.all([get<Trade[]>(s.trades.getAll()), get<Missed[]>(s.missed.getAll()), get<Config | undefined>(s.kv.get("config"))]));
/** The copy put aside. A browser can lose the file it kept it in, and then every change that reads it fails: the journal goes on without it. */
async function aside(): Promise<Safety | undefined> {
  try { return await transaction("readonly", ({ kv }) => get<Safety | undefined>(kv.get("safety"))); } catch (e) {
    note("safety", e);
    if ((e as Error).name === "NotReadableError") await transaction("readwrite", async ({ kv }) => { kv.delete("safety"); });      // lost for good
  }
}

export async function load(): Promise<State> {
  let [trades, missed, config] = await stored();
  if (!config) {                                        // the very first time: the starting lists are stored at once, so every tab has the same ones
    await transaction("readwrite", async ({ kv }) => { if (!(await get(kv.get("config")))) kv.put(freshConfig(), "config"); });
    [trades, missed, config] = await stored();
  }
  const safety = await aside();
  state = { config: config!, trades: trades.sort(newest), missed: missed.sort(newest), safety: safety ? { at: safety.at, why: safety.why } : null };
  setOwnPoints(Object.fromEntries(state.config.symbols.filter((s) => s.point != null).map((s) => [s.name.toUpperCase(), s.point!])));
  listeners.forEach((f) => f());
  return state;
}

/** One picture, as a data: address. undefined when it isn't in this journal. */
export const getImage = (id: string) => transaction("readonly", (s) => get<string | undefined>(s.images.get(id)));
/** Every picture the journal uses, one after another. Gives how many the browser has lost. A damaged trade can't stop it. */
export async function eachImage(j: Journal, f: (id: string, data: string) => void): Promise<number> {
  let lost = 0;
  for (const id of new Set([...j.trades, ...j.missed].flatMap((x) => x.images?.map((i) => i.id) ?? []))) {
    const data = await getImage(id).catch(() => getImage(id)).catch(() => undefined);       // a second try: Safari drops its storage now and then
    if (data) f(id, data); else lost++;
  }
  return lost;
}

export interface Change {
  put?: Trade[]; remove?: string[];
  putMissed?: Missed[]; removeMissed?: string[];
  images?: Record<string, string>;         // new pictures: id -> data: address
  config?: (c: Config) => Config;
  base?: Trade | Missed;                   // as it was when editing began: refused if it has changed since
  lookAround?: boolean;                    // brings the made-up trades: only into a journal with no trades, so a second tap (or another tab) adds nothing
}

/** Saves a change, all of it or none of it, and shows it everywhere. */
export async function save(change: Change): Promise<void> {
  const { put = [], remove = [], putMissed = [], removeMissed = [], images = {}, base } = change;
  await transaction("readwrite", async (s) => {
    const { trades, kv, missed } = s;
    if (change.lookAround && (await get(trades.count()))) return;
    if (base) {
      const now = (await get<Trade | undefined>(trades.get(base.id))) ?? (await get<Missed | undefined>(missed.get(base.id)));
      if (!now || now.updated !== base.updated) throw new Error("This was changed in another tab, so nothing was saved here. Go back and open it again.");
    }
    let config = (await get<Config | undefined>(kv.get("config"))) ?? state.config;
    const noted = await get<SymbolItem[] | undefined>(kv.get(BROUGHT)), had = config.symbols;
    let brought = noted ?? had.filter(asBrought);
    if (change.config) config = change.config(config);
    for (const t of put) {
      if (!config.accounts.some((a) => a.id === t.accountId) || !config.symbols.some((x) => x.id === t.symbolId)) throw new Error("An account or symbol was removed in the meantime, so nothing was saved. Choose it again.");
    }
    const own = put.some((t) => t.source !== "sample"), toPut = own ? put.filter((t) => t.source !== "sample") : put;
    // See BROUGHT: what this save changes or uses is yours from now on; Look around starts a new note with just what it brought.
    const yours = new Set([...toPut.filter((t) => t.source !== "sample"), ...putMissed].map((t) => t.symbolId));
    brought = change.lookAround ? config.symbols.filter((x) => !had.some((y) => y.id === x.id))
      : brought.filter((b) => !yours.has(b.id) && sameSymbol(config.symbols.find((x) => x.id === b.id), b));
    // Made-up trades leave when your own arrive (or when you remove them). The save that takes the last of them away takes the symbols
    // still on the note too, unless something of yours uses them, and ends the note.
    if (own || (remove.length && brought.length)) {
      const before = await get<Trade[]>(trades.getAll()), after = new Map(before.map((t) => [t.id, t]));
      for (const id of remove) after.delete(id);
      for (const t of toPut) after.set(t.id, t);
      for (const t of after.values()) if (own && t.source === "sample") { trades.delete(t.id); after.delete(t.id); }
      if (before.some((t) => t.source === "sample") && ![...after.values()].some((t) => t.source === "sample")) {
        const missedNow = (await get<Missed[]>(missed.getAll())).filter((m) => !removeMissed.includes(m.id) && !putMissed.some((x) => x.id === m.id));
        const used = new Set([...after.values(), ...missedNow, ...putMissed].map((t) => t.symbolId));
        const goes = new Set(brought.filter((b) => !used.has(b.id)).map((b) => b.id));
        config = { ...config, symbols: config.symbols.filter((x) => !goes.has(x.id)) };
        brought = [];
      }
    }
    for (const id of remove) trades.delete(id);
    for (const t of toPut) trades.put(t);
    for (const id of removeMissed) missed.delete(id);
    for (const m of putMissed) missed.put(m);
    for (const [id, data] of Object.entries(images)) s.images.put(data, id);
    const gone = remove.filter((id) => !state.trades.some((t) => t.id === id && t.source === "sample")).length;
    config = { ...config, changes: config.changes + (own ? toPut.length : 0) + gone + putMissed.length + removeMissed.length };
    kv.put(config, "config");
    if (JSON.stringify(brought) !== JSON.stringify(noted)) kv.put(brought, BROUGHT);
    if (remove.length || removeMissed.length || base?.images.length) await sweep(s);
  });
  await load();
  channel?.postMessage("changed");
}

/** Replaces the whole journal (or erases it), after putting a copy of what was here aside. choices: how it looks now.
 * brought: the note of made-up symbols that goes with it (see BROUGHT). A journal from elsewhere has none, so nothing in it is taken
 * for made-up and taken away later; null: a copy put aside before the note existed, judged as such journals are. */
export async function replaceAll(journal: Journal, why: string, images: [string, string][] = [], choices?: Choices, brought: SymbolItem[] | null = []): Promise<void> {
  await transaction("readwrite", async (s) => {
    const before: Journal = { config: (await get<Config | undefined>(s.kv.get("config"))) ?? state.config, trades: await get<Trade[]>(s.trades.getAll()), missed: await get<Missed[]>(s.missed.getAll()), choices };
    s.kv.put({ at: new Date().toISOString(), why, journal: before, brought: await get<SymbolItem[] | undefined>(s.kv.get(BROUGHT)) } satisfies Safety, "safety");
    if (brought) s.kv.put(brought, BROUGHT); else s.kv.delete(BROUGHT);
    s.trades.clear(); s.missed.clear();
    for (const t of journal.trades) s.trades.put(t);
    for (const m of journal.missed) s.missed.put(m);
    for (const [id, data] of images) s.images.put(data, id);
    s.kv.put(journal.config, "config");
    await sweep(s);
  });
  await load();
  channel?.postMessage("changed");
}

/** Puts back what was here before the last restore or erase. (What is here now is put aside in its place.) */
export async function undoReplace(choices?: Choices): Promise<Journal> {
  const safety = await aside();
  if (!safety) throw new Error("There is nothing to put back.");
  await replaceAll(safety.journal, "putting the earlier journal back", [], choices, safety.brought ?? null);
  return safety.journal;
}

/** Deletes the copy put aside by the last restore or erase. */
export async function forgetSafety(): Promise<void> {
  await transaction("readwrite", async (s) => { s.kv.delete("safety"); await sweep(s); });
  await load();
  channel?.postMessage("changed");
}

/** Asks the browser not to clear the journal when the device runs low on space. */
export async function keepSafe(): Promise<boolean | null> {
  try { return (await navigator.storage?.persisted?.()) || (await navigator.storage?.persist?.()) || false; } catch { return null; }
}
