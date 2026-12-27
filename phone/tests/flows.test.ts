// The key flows of the phone app, each from start to what the journal then holds, with the same steps its screens take
// (src/ui/form.ts, settings.tsx). The screens themselves aren't drawn here: these tests run without a browser.
// Everything is made up.
import "fake-indexeddb/auto";
import { IDBFactory } from "fake-indexeddb";
import { beforeEach, expect, test, vi } from "vitest";
import { makeBackup, readBackup } from "../src/data/backup";
import { summarise } from "../src/data/calc";
import { fromDraft, newDraft, toDraft } from "../src/data/draft";
import { lookAround } from "../src/data/sample";
import { current, eachImage, freshConfig, load, replaceAll, save, stored, symbolItem } from "../src/data/store";

beforeEach(async () => {
  await load();
  await replaceAll({ config: { ...freshConfig(), zone: "Australia/Sydney" }, trades: [], missed: [] }, "a test");
});

test("add a trade: typed in the form, saved, and counted", async () => {
  await save({ config: (x) => ({ ...x, symbols: [symbolItem("MNQ")] }) });   // a new journal has none: you add yours
  const c = current().config, mnq = c.symbols.find((s) => s.name === "MNQ")!;
  const typed = { ...newDraft(c, "2026-12-01", "10:00"), symbolId: mnq.id, contracts: "2", entry: "25,000", stop: "24990", target: "25030", risk: "40", ending: "tp" as const };
  const { trade, symbol } = fromDraft(typed, c, null);
  await save({ put: [trade], config: symbol && ((x) => ({ ...x, symbols: [...x.symbols, symbol] })) });
  await load();                                          // as the next time the app opens
  const [t] = current().trades;
  expect(t).toMatchObject({ date: "2026-12-01", time: "10:00", direction: "long", contracts: 2, entry: 25000, stop: 24990, target: 25030, pnl: 120, result: "win" });   // 30 points × $2 × 2
  expect(summarise(current().trades)).toMatchObject({ total: 120, wins: 1, losses: 0 });
  expect(toDraft(t, current().config)).toMatchObject({ entry: "25000", stop: "24990", target: "25030", contracts: "2" });
});

test("back up, then restore on a new device: every trade and picture comes back", async () => {
  const PIC = "data:image/png;base64,AAAA";
  await save(lookAround(current().config, Date.UTC(2026, 10, 30)));
  const typed = { ...current().trades[0], id: "mine", source: "typed" as const, notes: "Waited for the retest", images: [{ id: "p", timeframe: "5m" }] };
  await save({ put: [typed], images: { p: PIC } });
  // Save a backup (settings.tsx): what is stored, and every picture.
  const [trades, missed, config] = await stored(), pictures: [string, string][] = [];
  await eachImage({ config: config!, trades, missed }, (id, data) => pictures.push([id, data]));
  const { lines } = makeBackup({ config: config!, trades, missed }, pictures);
  const before = { config: current().config, trades: current().trades };

  const real = globalThis.indexedDB;                     // a new device: an empty browser
  globalThis.indexedDB = new IDBFactory();
  try {
    vi.resetModules();
    const fresh = await import("../src/data/store");
    expect((await fresh.load()).trades).toEqual([]);
    const backup = readBackup(lines);                    // Restore a backup
    await fresh.replaceAll(backup.journal, "restoring a backup", backup.images);
    expect({ config: fresh.current().config, trades: fresh.current().trades }).toEqual(before);
    expect(await fresh.getImage("p")).toBe(PIC);
    expect((await fresh.load()).trades).toEqual(before.trades);   // and still there the next time it opens
  } finally {
    globalThis.indexedDB = real;
  }
});
