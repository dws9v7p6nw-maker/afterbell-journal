// The journal itself: storing, backing up. Everything here is made up.
import "fake-indexeddb/auto";
import { IDBFactory } from "fake-indexeddb";
import { readFileSync } from "node:fs";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import { checksum, fileLines, makeBackup, readBackup } from "../src/data/backup";
import { missedR, summarise } from "../src/data/calc";
import { fromDraft, newDraft, toDraft, type Draft } from "../src/data/draft";
import { backupDue, mergeChecklist, nameProblem, nowKnown } from "../src/data/lists";
import { canSample, lookAround, sampleTrades } from "../src/data/sample";
import { current, eachImage, forgetSafety, freshConfig, getImage, load, replaceAll, save, symbolItem, undoReplace } from "../src/data/store";
import type { Journal, Missed, Trade } from "../src/data/types";
import { tradesCsv } from "../src/data/export";
import { focus, numbers, tiles } from "../src/data/stats";

const DAY_ONE = Date.UTC(2026, 10, 30);
beforeEach(async () => {
  await load();
  await replaceAll({ config: { ...freshConfig(), zone: "Australia/Sydney" }, trades: [], missed: [] }, "a test");
  await forgetSafety();
});

/** A made-up journal of an earlier version, which could read broker files: trades with their fills, partials and all. */
async function older() {
  const { config, trades } = JSON.parse(readFileSync(new URL("./fixtures/imported_journal.json", import.meta.url), "utf8")) as Journal;
  await save({ put: trades, config: () => config });
  return trades.length;
}

describe("trades an earlier version read from a file", () => {
  test("open, count, and can be backed up", async () => {
    const n = await older();
    expect(n).toBeGreaterThan(20);
    expect(current().trades.filter((t) => t.exits.length > 1).length).toBeGreaterThan(0);
    expect(summarise(current().trades).total).toBeCloseTo(current().trades.reduce((s, t) => s + (t.pnl ?? 0), 0), 6);
    expect(readBackup(makeBackup(current()).lines).journal.trades).toEqual(current().trades);
  });
  test("a partial changed by hand is kept, and no longer marked as imported", async () => {
    await older();
    const c = current().config, t = current().trades.find((x) => x.exits.length > 1 && x.exits.every((e) => e.auto))!, d = toDraft(t, c);
    d.parts[0] = { ...d.parts[0], pnl: "75" };
    const { trade } = fromDraft(d, c, t);
    expect(trade.exits.map((x) => x.auto)).toEqual([false, ...t.exits.slice(1).map(() => true)]);
    expect(trade.pnl).toBeCloseTo(75 + t.exits.slice(1).reduce((s, x) => s + x.pnl, 0), 6);
    expect(fromDraft(toDraft(trade, c), c, trade, trade.updated).trade).toEqual(trade);
  });
});

test("a symbol without a dollar value gets no P/L until you give it one", async () => {
  await save({ config: (x) => ({ ...x, symbols: [symbolItem("ZZTOP")] }) });
  const c = current().config, s = c.symbols[0], made = { ...sampleTrades(c, DAY_ONE)[0], accountId: c.accounts[0].id, symbolId: s.id, strategyId: "", tagIds: [], source: "typed" as const, entry: 100, target: null, targets: [], exits: [], fills: [], pnl: null };
  expect(s.point).toBeNull();
  await save({ put: [{ ...made, id: "a", direction: "long", contracts: 2, stop: 99, exit: 103, result: "win" }, { ...made, id: "b", direction: "short", contracts: 1, stop: 102, exit: 101, result: "loss" }] });
  expect(summarise(current().trades)).toMatchObject({ total: 0, unknown: 2, wins: 1, losses: 1 });
  expect(Object.fromEntries(nowKnown(s.id, 10, current().trades).map((t) => [t.id, t.pnl]))).toEqual({ a: 60, b: -10 });
});

describe("storing", () => {
  test("a brand-new journal keeps its starting lists", async () => {
    await new Promise((ok) => { const r = indexedDB.open("trading-journal"); r.onsuccess = () => { const tx = r.result.transaction("kv", "readwrite"); tx.objectStore("kv").clear(); tx.oncomplete = () => { r.result.close(); ok(0); }; }; });
    const first = (await load()).config;
    expect((await load()).config).toEqual(first);
  });
  test("a trade of an account that isn't there is refused", async () => {
    const t = sampleTrades(current().config, DAY_ONE)[0];
    await expect(save({ put: [{ ...t, accountId: "gone" }], config: lookAround(current().config, DAY_ONE).config })).rejects.toThrow("removed in the meantime");
  });
  test("made-up trades leave when your own arrive, and don't count as changes", async () => {
    expect(canSample(current().config)).toBe(true);
    await save(lookAround(current().config, DAY_ONE));
    expect(current().trades.length).toBeGreaterThan(20);
    expect(current().config.changes).toBe(0);
    const n = await older();
    expect(current().trades).toHaveLength(n);
    expect(current().trades.some((t) => t.source === "sample")).toBe(false);
  });
  test("a new journal has no symbols; the made-up trades bring theirs and take them away again", async () => {
    expect(freshConfig().symbols).toEqual([]);
    expect(canSample(current().config)).toBe(true);
    await save(lookAround(current().config, DAY_ONE));
    expect(current().config.symbols.map((s) => s.name).sort()).toEqual(["MES", "MGC", "MNQ"]);
    const t = current().trades.find((x) => current().config.symbols.find((s) => s.id === x.symbolId)?.name === "MNQ")!;
    await save({ put: [{ ...t, id: "mine", source: "typed" }] });
    expect(current().trades.map((x) => x.id)).toEqual(["mine"]);
    expect(current().config.symbols.map((s) => s.name)).toEqual(["MNQ"]);   // your trade uses it, so it stays
  });
  const samples = () => current().trades.filter((t) => t.source === "sample");
  const symbolsNow = () => current().config.symbols.map((s) => [s.name, s.point]).sort((a, b) => String(a[0]).localeCompare(String(b[0])));
  /** What Settings > Symbols does when you change one: the same id, a new name or dollar value. */
  const change = (name: string, to: { name?: string; point?: number | null }) =>
    save({ config: (c) => ({ ...c, symbols: c.symbols.map((s) => (s.name === name ? { ...s, ...to } : s)) }) });
  test("a made-up symbol you have changed is yours, and stays when your first own trade arrives", async () => {
    await save(lookAround(current().config, DAY_ONE));
    await change("MNQ", { name: "NQ", point: 20 });
    const es = symbolItem("ES"), t = samples()[0];
    await save({ put: [{ ...t, id: "mine", source: "typed", symbolId: es.id }], config: (c) => ({ ...c, symbols: [...c.symbols, es] }) });
    expect(symbolsNow()).toEqual([["ES", 50], ["NQ", 20]]);   // MES and MGC were still as the made-up trades brought them, and nothing of yours used them
  });
  test("a made-up symbol your first trade used stays yours after that trade is deleted, and after later trades", async () => {
    await save(lookAround(current().config, DAY_ONE));
    const mnq = current().config.symbols.find((s) => s.name === "MNQ")!, t = samples().find((x) => x.symbolId === mnq.id)!;
    await save({ put: [{ ...t, id: "mine", source: "typed" }] });   // your first own trade, on the made-up MNQ as it came
    await save({ remove: ["mine"] });                                // deleted, to type it again
    expect(symbolsNow()).toEqual([["MNQ", 2]]);
    const es = symbolItem("ES");
    await save({ put: [{ ...t, id: "next", source: "typed", symbolId: es.id }], config: (c) => ({ ...c, symbols: [...c.symbols, es] }) });
    expect(symbolsNow()).toEqual([["ES", 50], ["MNQ", 2]]);
    await save({ put: [{ ...t, id: "again", source: "typed" }] });   // an add form still pointing at it works
    expect(current().trades.map((x) => x.id).sort()).toEqual(["again", "next"]);
  });
  test("Remove takes the made-up symbols away too, but not one you changed or a missed read uses", async () => {
    await save(lookAround(current().config, DAY_ONE));
    await change("MES", { point: 7 });
    const mgc = current().config.symbols.find((s) => s.name === "MGC")!;
    await save({ putMissed: [{ id: "m", date: "2026-12-01", time: "", symbolId: mgc.id, strategyId: "", direction: "long", entry: 1, stop: 0, target: 3, partial: null, share: null, outcome: "", notes: "", images: [], created: "", updated: "1" }] });
    await save({ remove: samples().map((t) => t.id) });   // the Remove button on the made-up trades bar
    expect(current().trades).toEqual([]);
    expect(symbolsNow()).toEqual([["MES", 7], ["MGC", mgc.point]]);
  });
  test("looking around again after renaming the made-up symbols gives no two symbols the same id", async () => {
    await save(lookAround(current().config, DAY_ONE));
    for (const [from, to] of [["MNQ", "NQ"], ["MES", "ES"], ["MGC", "GC"]]) await change(from, { name: to });
    await save({ remove: samples().map((t) => t.id) });
    expect(canSample(current().config) && current().trades.length === 0).toBe(true);
    await save(lookAround(current().config, DAY_ONE));
    const ids = current().config.symbols.map((s) => s.id), names = new Map(current().config.symbols.map((s) => [s.id, s.name]));
    expect(new Set(ids).size).toBe(ids.length);
    expect(symbolsNow().map(([n]) => n)).toEqual(["ES", "GC", "MES", "MGC", "MNQ", "NQ"]);
    expect(new Set(samples().map((t) => names.get(t.symbolId)))).toEqual(new Set(["MNQ", "MES", "MGC"]));   // the made-up trades show their own symbols
    await save({ remove: samples().map((t) => t.id) });
    expect(symbolsNow().map(([n]) => n)).toEqual(["ES", "GC", "NQ"]);   // and take them away again, leaving yours
  });
  test("pressing Look around twice brings the made-up trades once", async () => {
    const c = current().config, first = lookAround(c, DAY_ONE), second = lookAround(c, DAY_ONE);   // a double tap, or another tab
    await save(first);
    const before = JSON.stringify(current());
    await save(second);
    expect(JSON.stringify(current())).toBe(before);
    expect(current().config.symbols).toHaveLength(3);
  });
  // Whether a symbol is made-up is noted when Look around brings it, never guessed from its id or name later.
  const look = () => save(lookAround(current().config, DAY_ONE));
  const removeSamples = () => save({ remove: samples().map((t) => t.id) });
  const symbolNamed = (n: string) => current().config.symbols.find((s) => s.name === n)!;
  const addOwn = async (root: string, id: string) => {
    const x = symbolItem(root), t = { ...sampleTrades(current().config, DAY_ONE, [{ ...symbolItem("MNQ"), id: "sample-MNQ" }])[0], id, source: "typed" as const, symbolId: x.id };
    await save({ put: [t], config: (c) => ({ ...c, symbols: [...c.symbols, x] }) });
  };
  const ownOn = (symbolId: string, id: string) => ({ ...sampleTrades(current().config, DAY_ONE, [{ ...symbolItem("MNQ"), id: "sample-MNQ" }])[0], id, source: "typed" as const, symbolId });
  const names = () => current().config.symbols.map((s) => `${s.name}:${s.point}`).sort();
  const noSameNames = () => { const l = current().config.symbols.map((s) => s.name.trim().toLowerCase()), ids = current().config.symbols.map((s) => s.id); return new Set(l).size === l.length && new Set(ids).size === ids.length; };
  test.each([["Remove", async () => { await removeSamples(); }, ["MNQ:2"]], ["a first own trade on ES", () => addOwn("ES", "es"), ["ES:50", "MNQ:2"]]] as const)(
    "a made-up symbol you used stays yours after that trade is deleted, even when you look around again and then %s", async (_n, end, want) => {
      await look();
      await save({ put: [ownOn(symbolNamed("MNQ").id, "mine")] });   // your first own trade, on the made-up MNQ as it came
      await save({ remove: ["mine"] });
      expect(current().trades).toEqual([]);
      await look();                                                    // the journal is empty, so Welcome offers it again: the trades use your MNQ
      expect(samples().length).toBeGreaterThan(20);
      expect(names()).toEqual(["MNQ:2"]);
      await end();
      expect(names()).toEqual(want);
      expect(samples()).toEqual([]);
    });
  test("a made-up symbol a missed read used is yours, even after that read is deleted", async () => {
    await look();
    const mgc = symbolNamed("MGC");
    await save({ putMissed: [{ id: "m", date: "2026-12-01", time: "", symbolId: mgc.id, strategyId: "", direction: "long", entry: 1, stop: 0, target: 3, partial: null, share: null, outcome: "", notes: "", images: [], created: "", updated: "1" }] });
    await save({ removeMissed: ["m"] });
    await removeSamples();
    expect(names()).toEqual(["MGC:10"]);
  });
  test("a made-up symbol you changed and changed back is still yours", async () => {
    await look();
    await change("MES", { point: 7 });
    await change("MES", { point: 5 });
    await removeSamples();
    expect(names()).toEqual(["MES:5"]);
    await look();   // looks just as Look around brings it, and has the made-up id, but it was yours before this look around
    await removeSamples();
    expect(names()).toEqual(["MES:5"]);
  });
  test("looking around again never brings a name the journal already has, in any case", async () => {
    await look();
    for (const n of ["MNQ", "MES", "MGC"]) await change(n, { point: null });   // cleared 'Dollars a point' on all three
    await removeSamples();
    expect(names()).toEqual(["MES:null", "MGC:null", "MNQ:null"]);
    await look();
    expect(noSameNames()).toBe(true);
    expect(names()).toEqual(["MES:null", "MGC:null", "MNQ:null", "Sample MES:5", "Sample MGC:10", "Sample MNQ:2"]);
    const used = new Set(samples().map((t) => current().config.symbols.find((s) => s.id === t.symbolId)!.name));
    expect([...used].every((n) => n.startsWith("Sample "))).toBe(true);
    const mine = symbolNamed("MNQ");
    expect(nameProblem(current().config.symbols, mine.id, "MNQ")).toBe("");   // you can still give your own MNQ a dollar value
    await change("MNQ", { point: 2 });
    await look();   // does nothing: there are trades
    await removeSamples();
    expect(names()).toEqual(["MES:null", "MGC:null", "MNQ:2"]);
    await look();   // now your MNQ has a value, so the made-up trades use it and bring nothing
    expect(names()).toEqual(["MES:null", "MGC:null", "MNQ:2"]);
    await removeSamples();
    expect(names()).toEqual(["MES:null", "MGC:null", "MNQ:2"]);
  });
  test("a name taken in another case isn't brought again, and 'Sample' names never clash either", async () => {
    await save({ config: (c) => ({ ...c, symbols: [{ ...symbolItem("mnq"), point: null }, { ...symbolItem("Sample MES"), point: null }] }) });
    await look();
    expect(noSameNames()).toBe(true);
    expect(names()).toEqual(["MES:5", "MGC:10", "Sample MES:null", "mnq:null"]);
    await save({ config: (c) => ({ ...c, symbols: [...c.symbols, { ...symbolItem("MES"), id: "x1", point: null, name: "mes " }, { ...symbolItem("MGC"), id: "x2", point: null }] }) });
    await removeSamples();
    await look();
    expect(noSameNames()).toBe(true);
    expect(names().filter((n) => n.startsWith("Sample"))).toEqual(["Sample MES 2:5", "Sample MES:null", "Sample MGC:10", "Sample MNQ:2"]);
  });
  test("a look around changed in another tab brings nothing rather than a second symbol of the same name", async () => {
    const plan = lookAround(current().config, DAY_ONE);
    await save({ config: (c) => ({ ...c, symbols: [{ ...symbolItem("MNQ"), point: null }] }) });   // the other tab
    await expect(save(plan)).rejects.toThrow("another tab");
    expect(current().trades).toEqual([]);
    expect(names()).toEqual(["MNQ:null"]);
  });
  test("the note of made-up symbols survives an erase that is undone, and a restored journal's symbols are never taken for made-up", async () => {
    await look();
    const kept = current();
    await replaceAll({ config: freshConfig(), trades: [], missed: [] }, "erasing the journal");
    await undoReplace();
    await removeSamples();
    expect(names()).toEqual([]);
    await replaceAll({ config: kept.config, trades: kept.trades, missed: [] }, "restoring a backup");
    await removeSamples();
    expect(names()).toEqual(["MES:5", "MGC:10", "MNQ:2"]);
  });
  test("a journal from before the note still loses its untouched made-up symbols with the made-up trades", async () => {
    await look();
    await change("MNQ", { point: 3 });
    await new Promise((ok) => { const r = indexedDB.open("trading-journal"); r.onsuccess = () => { const tx = r.result.transaction("kv", "readwrite"); tx.objectStore("kv").delete("brought"); tx.oncomplete = () => { r.result.close(); ok(0); }; }; });
    await load();
    await removeSamples();
    expect(names()).toEqual(["MNQ:3"]);
  });
  test("made-up trades use your own symbols when you have them", async () => {
    await save({ config: (c) => ({ ...c, symbols: [symbolItem("MES")] }) });
    await save(lookAround(current().config, DAY_ONE));
    expect(current().config.symbols.map((s) => s.name)).toEqual(["MES"]);
    expect(new Set(current().trades.map((t) => t.symbolId))).toEqual(new Set([current().config.symbols[0].id]));
  });
  test("a real trade typed over a made-up one is yours, and stays when the rest go", async () => {
    await save(lookAround(current().config, DAY_ONE));
    const t = current().trades[0], { trade } = fromDraft({ ...toDraft(t, current().config), notes: "mine" }, current().config, t);
    await save({ put: [trade], base: t });
    expect(current().trades.map((x) => [x.notes, x.source])).toEqual([["mine", "typed"]]);
  });
  test("a trade changed elsewhere isn't overwritten", async () => {
    await older();
    const t = current().trades[0];
    await save({ put: [{ ...t, notes: "one", updated: "later" }], base: t });
    await expect(save({ put: [{ ...t, notes: "two", updated: "later still" }], base: t })).rejects.toThrow("another tab");
    expect(current().trades.find((x) => x.id === t.id)!.notes).toBe("one");
  });
  test("a save that fails half-way changes nothing", async () => {
    await older();
    const before = JSON.stringify(current());
    const bad = { ...current().trades[0], id: "new", notes: (() => 0) as unknown as string };   // can't be stored
    await expect(save({ remove: [current().trades[0].id], put: [{ ...current().trades[1], notes: "x" }, bad] })).rejects.toThrow();
    await load();
    expect(JSON.stringify(current())).toBe(before);
  });
});

describe("backup and restore", () => {
  test("an erase can be undone", async () => {
    const n = await older();
    await replaceAll({ config: freshConfig(), trades: [], missed: [] }, "erasing the journal");
    await undoReplace();
    expect(current().trades).toHaveLength(n);
  });
  const PIC = "data:image/png;base64,AAAA";
  const missed: Missed = { id: "m", date: "2026-12-01", time: "", symbolId: "", strategyId: "", direction: "long", entry: 100, stop: 90, target: 130, partial: 110, share: 50, outcome: "partial_be", notes: "", images: [{ id: "q", timeframe: "" }], created: "", updated: "1" };
  test("pictures and missed reads come back too, and a picture nobody uses goes", async () => {
    const t = { ...sampleTrades(current().config, DAY_ONE)[0], source: "typed" as const, images: [{ id: "p", timeframe: "5m" }] };
    await save({ put: [t], putMissed: [missed], images: { p: PIC, q: PIC + "BBBB" }, config: lookAround(current().config, DAY_ONE).config });
    const { lines } = makeBackup(current(), [["p", PIC], ["q", PIC + "BBBB"]]);
    expect(() => readBackup(lines.slice(0, 2))).toThrow("missing some of its screenshots");
    expect(() => readBackup([lines[0], lines[1].replace("AAAA", "AAAB"), lines[2]])).toThrow("damaged");
    await replaceAll({ config: freshConfig(), trades: [], missed: [] }, "erasing the journal");
    await forgetSafety();
    expect(await getImage("p")).toBeUndefined();
    const b = readBackup(lines);
    await replaceAll(b.journal, "restoring a backup", b.images);
    expect([await getImage("p"), await getImage("q"), current().missed]).toEqual([PIC, PIC + "BBBB", [missed]]);
    await save({ put: [{ ...t, images: [], updated: "x" }], base: t });
    expect([await getImage("p"), await getImage("q")]).toEqual([undefined, PIC + "BBBB"]);
  });
  describe("when the browser fails", () => {
    /** Makes one kind of request fail the way a browser's does: later, with an error of its own. */
    const failing = (what: "get" | "put", key: string, name: string) => {
      const real = IDBObjectStore.prototype[what] as (...a: unknown[]) => IDBRequest;
      vi.spyOn(IDBObjectStore.prototype, what).mockImplementation(function (this: IDBObjectStore, ...a: unknown[]) {
        const r = real.apply(this, a);
        if (a.at(-1) === key) (this.transaction as unknown as { _requests: { operation: () => void }[] })._requests.at(-1)!.operation = () => { throw new DOMException("in its own words", name); };
        return r;
      });
    };
    beforeEach(() => vi.stubGlobal("location", { hash: "" }));
    afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });
    const t = () => ({ ...sampleTrades(current().config, DAY_ONE)[0], source: "typed" as const, images: [{ id: "p", timeframe: "" }, { id: "q", timeframe: "" }] });
    test("a restore without room for it says so, and changes nothing", async () => {
      await save({ put: [t()], images: { p: PIC, q: PIC }, config: lookAround(current().config, DAY_ONE).config });
      failing("put", "new", "QuotaExceededError");
      await expect(replaceAll({ config: freshConfig(), trades: [], missed: [] }, "restoring a backup", [["new", PIC]])).rejects.toThrow("no room left");
      expect((await load()).trades).toHaveLength(1);
    });
    test("a lost screenshot doesn't keep the others out of a backup", async () => {
      await save({ put: [t()], images: { p: PIC, q: PIC }, config: lookAround(current().config, DAY_ONE).config });
      failing("get", "p", "NotReadableError");
      const got: string[] = [];
      const damaged = { ...t(), images: undefined } as unknown as Trade;
      expect([await eachImage({ ...current(), trades: [damaged, ...current().trades] }, (id) => got.push(id)), got]).toEqual([1, ["q"]]);
    });
    test("the journal opens and saves without the copy put aside", async () => {
      await replaceAll({ ...current(), trades: [] }, "erasing the journal");
      failing("get", "safety", "NotReadableError");
      await load();
      vi.restoreAllMocks();
      await save({ put: [t()], images: { p: PIC, q: PIC }, config: lookAround(current().config, DAY_ONE).config });
      await save({ removeMissed: ["none"] });
      expect([current().trades.length, current().safety, await getImage("p")]).toEqual([1, null, PIC]);
    });
  });
  test("any damage is noticed", async () => {
    await older();
    const text = makeBackup(current()).lines[0];
    for (let i = 1; i < 60; i++) {
      const at = Math.floor((text.length * i) / 60);
      expect(() => readBackup([text.slice(0, at)]), `cut at ${at}`).toThrow(/damaged|isn’t a/);
      if (at > 120) expect(() => readBackup([text.slice(0, at) + (text[at] === "7" ? "8" : "7") + text.slice(at + 1)]), `changed at ${at}`).toThrow();
    }
  });
  test("other files are refused", () => {
    for (const t of ["", "hello", "[]", "{}", "null", '{"app":"other"}', '{"app":"trading-journal","format":3}']) expect(() => readBackup([t]), t).toThrow();
    const old = (journal: unknown, trades: number) => [JSON.stringify({ app: "trading-journal", format: 1, saved: "", trades, check: checksum(JSON.stringify(journal)), journal }, null, 1)].flatMap((x) => x.split("\n"));
    expect(() => readBackup(old({ config: freshConfig(), trades: [{ id: "x" }] }, 1))).toThrow("Trade 1");
    expect(() => readBackup(old({ config: {}, trades: [] }, 0))).toThrow("settings");
    expect(readBackup(old({ config: freshConfig(), trades: [] }, 0)).journal.trades).toEqual([]);
  });
  test("the look is in it, and goes back with an undo", async () => {
    const choices = { look: "terminal", mode: "dark" }, { config, trades, missed } = current();
    const { journal } = readBackup(makeBackup({ config, trades, missed, choices }).lines);
    expect(journal.choices).toEqual(choices);
    expect(readBackup(makeBackup({ config, trades, missed, choices: { ...choices, currencies: ["USD"] } as typeof choices }).lines).journal.choices?.look).toBe("terminal");   // from before the news was taken out
    expect(readBackup(makeBackup({ config, trades, missed }).lines).journal.choices).toBeUndefined();        // saved before they were in it
    await replaceAll(journal, "restoring a backup", [], { ...choices, look: "ledger" });
    expect((await undoReplace(choices)).choices?.look).toBe("ledger");
    expect(() => readBackup(makeBackup({ config, trades, missed, choices: { ...choices, look: 3 as unknown as string } }).lines)).toThrow("look");
  });
  test("a date that isn't one can't stop Settings from opening", () => {
    const { lines } = makeBackup(current());
    expect(readBackup([lines[0].replace(/"saved":"\d{4}-\d\d/, '"saved":"2026-19')]).saved).toBe("");
    expect(() => readBackup(makeBackup({ ...current(), config: { ...current().config, lastBackup: "soon" } }).lines)).toThrow("lastBackup");
  });
  test("a file is read by its lines, and another kind of file isn't read to the end", async () => {
    const { lines } = makeBackup(current(), [["p", "data:image/png;base64,AAAA"]]);
    expect(await fileLines(new Blob([lines.join("\n")]))).toEqual(lines);
    const film = new Blob(["film"]);
    film.stream = () => { throw new Error("read on"); };
    await expect(fileLines(film)).rejects.toThrow("isn’t a Recap Journal backup");
  });
  test("a reminder after ten changes, or two weeks", () => {
    const c = freshConfig(), at = Date.UTC(2026, 11, 20);
    expect([backupDue({ ...c, changes: 9 }, at), backupDue({ ...c, changes: 10 }, at)]).toEqual([false, true]);
    expect([backupDue({ ...c, changes: 1, lastBackup: "2026-12-01T00:00:00.000Z" }, at), backupDue({ ...c, changes: 0, lastBackup: "2026-12-01T00:00:00.000Z" }, at)]).toEqual([true, false]);
  });
});

describe("the trade form", () => {
  beforeEach(() => save({ config: (c) => ({ ...c, symbols: [symbolItem("MNQ")] }) }));   // a new journal has none: you add yours
  const make = (o: Partial<Draft>, base: Trade | null = null) => {
    const c = current().config;
    return fromDraft({ ...newDraft(c, "2026-12-01", "10:00"), symbolId: c.symbols.find((s) => s.name === "MNQ")!.id, contracts: "2", entry: "25,000", stop: "24990", target: "25030", risk: "40", ...o }, c, base).trade;
  };
  test("the P/L follows from how the trade ended", () => {
    expect(make({ ending: "tp" })).toMatchObject({ pnl: 120, result: "win", direction: "long" });
    expect(make({ ending: "sl" })).toMatchObject({ pnl: -40, result: "loss" });
    expect(make({ ending: "be" })).toMatchObject({ pnl: 0, result: "breakeven" });
    expect(make({ ending: "manual", exit: "25005" })).toMatchObject({ pnl: 20, result: "win" });
    expect(make({ ending: "manual", exit: "24995" })).toMatchObject({ pnl: -20, result: "loss" });
    expect(make({ ending: "tp", stop: "25010", target: "24980" })).toMatchObject({ pnl: 80, direction: "short" });
    expect(make({ ending: "sl", override: true, result: "loss", amount: "43.50" })).toMatchObject({ pnl: -43.5, pnlTyped: true });
  });
  test("without an ending, the amount is as typed and never made up", () => {
    expect(make({ result: "win", amount: "12.5" }).pnl).toBe(12.5);
    expect(make({ result: "loss" })).toMatchObject({ pnl: null, result: "loss" });
    expect(() => make({})).toThrow("Choose the result");
  });
  test("partials add up", () => {
    const part = (price: string, size: string, pnl = "") => ({ price, size, pnl });
    expect(make({ partials: true, parts: [part("25010", "1")], runner: { ...part("", "1"), ending: "tp" } })).toMatchObject({ pnl: 80, result: "win" });         // 20 + 60
    expect(make({ partials: true, parts: [part("25010", "1")], runner: { ...part("", "1"), ending: "sl" } })).toMatchObject({ pnl: 0, result: "breakeven" });
    expect(make({ partials: true, parts: [part("", "", "15")], runner: { ...part("", "", "-3.25"), ending: "manual" } }).pnl).toBe(11.75);
    expect(() => make({ partials: true, parts: [part("", "1")], runner: { ...part("", "1"), ending: "tp" } })).toThrow("partial 1");
  });
  test("what can't be used is refused", () => {
    expect(() => make({ ending: "sl", entry: "abc" })).toThrow("isn’t a number");
    expect(() => make({ ending: "sl", contracts: "-1" })).toThrow("more than 0");
    expect(() => make({ ending: "sl", date: "" })).toThrow("date");
    expect(() => make({ ending: "tp", risk: "" })).toThrow("the risk");
  });
  test("opening a trade and saving it unchanged changes nothing", async () => {
    await save(lookAround(current().config, DAY_ONE));
    for (const t of current().trades) expect({ ...fromDraft(toDraft(t, current().config), current().config, t, t.updated).trade, check: t.check }).toEqual({ ...t, source: "typed" });
    await older();
    for (const t of current().trades) expect({ ...fromDraft(toDraft(t, current().config), current().config, t, t.updated).trade, check: t.check }).toEqual(t);
  });
  test("a removed question with answers is hidden, not lost", () => {
    const [a, b] = ["a", "b"].map((id) => ({ id, name: id, hidden: false, kind: "yesno" as const, options: [] })), t = { answers: { [a.id]: 1 } } as unknown as Trade;
    expect(mergeChecklist([a, b], [], [t])).toEqual([{ ...a, hidden: true }]);
  });
});

describe("a journal from the first version of the app", () => {
  test("opens with everything that was in it", async () => {
    await save(lookAround(current().config, DAY_ONE));
    const NEW = ["strategyOther", "rr", "ending", "pnlTyped", "exits", "reduced", "rules", "review", "other", "images"], cut = (o: object, keys: string[]) => Object.fromEntries(Object.entries(o).filter(([k]) => !keys.includes(k)));
    const { config, trades } = current(), oldTrades = trades.map((t) => cut(t, NEW));
    const oldConfig = { ...cut(config, ["questions", "timeframes"]), accounts: config.accounts.map((a) => cut(a, ["size"])), tags: config.tags.map((t) => cut(t, ["category", "group", "mistake"])) };
    const real = globalThis.indexedDB;
    globalThis.indexedDB = new IDBFactory();
    await new Promise<void>((ok, no) => {
      const q = indexedDB.open("trading-journal", 1);
      q.onupgradeneeded = () => { const t = q.result.createObjectStore("trades", { keyPath: "id" }), kv = q.result.createObjectStore("kv"); oldTrades.forEach((x) => t.put(x)); kv.put(oldConfig, "config"); };
      q.onsuccess = () => { q.result.close(); ok(); }; q.onerror = () => no(q.error);
    });
    vi.resetModules();
    const now = await (await import("../src/data/store")).load();
    globalThis.indexedDB = real;
    expect(now.trades).toHaveLength(trades.length);
    for (const t of oldTrades) expect(now.trades.find((x) => x.id === t.id)).toMatchObject(t);
    expect(now.config).toMatchObject(oldConfig);
    expect(now.trades.every((t) => Array.isArray(t.images) && Array.isArray(t.exits))).toBe(true);
    expect(readBackup(makeBackup(now).lines).journal.trades).toHaveLength(trades.length);
  });
});

describe("numbers", () => {
  test("stats", async () => {
    const c = current().config, [t] = sampleTrades(c, DAY_ONE), l = [100, 50, -50].map((pnl, i) => ({ ...t, id: String(i), pnl, risk: 50, result: pnl > 0 ? ("win" as const) : ("loss" as const) }));
    expect(numbers(l, c)).toMatchObject({ trades: 3, net: 100, avgWin: 75, avgLoss: 50, factor: 3 });
    expect(numbers(l, c).winRate).toBeCloseTo(2 / 3, 6);
    expect(JSON.stringify([tiles([], c), tiles(l, c), tiles([{ ...t, pnl: null }], c), focus([], c, "week")])).not.toMatch(/NaN|Infinity|undefined/);
  });
  test("missed reads", () => {
    const m = { entry: 100, stop: 90, target: 130, partial: 110, share: 50 };
    expect((["stopped", "partial_tp", "partial_be", "partial_sl", "full", ""] as const).map((outcome) => missedR({ ...m, outcome }))).toEqual([-1, 2, 0.5, 0, 3, null]);
  });
  test("a spreadsheet can't be made to run something", () => {
    const c = current().config, t = { ...sampleTrades(c, DAY_ONE)[0], notes: '=HYPERLINK("x")', pnl: -12.5 };
    const csv = tradesCsv([t], c);
    expect(csv).toContain(`"'=HYPERLINK(""x"")"`);
    expect(csv).toContain(",-12.5,");
  });
});
