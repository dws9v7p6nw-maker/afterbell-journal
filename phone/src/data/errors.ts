// What went wrong in the app, kept in this browser and never sent. Only what is named here can get in. An error's own words
// are left out unless they are in SAID, because they can quote something you typed.
import { VERSION } from "./version";

const KEY = "journal-errors", MOST = 50;
const PAGES = ["trade", "new", "flagged", "calendar", "stats", "missed", "gallery", "settings"];
const SAID = /Cannot read propert(y|ies) of (undefined|null)|undefined is not an object|null is not an object|is not a function|is not defined|is not iterable|before initialization|Maximum call stack size exceeded|Invalid time value|Invalid array length|Minified React error #\d+|can’t be read \(\w+\)/;
const WHERE = { start: "Opening the journal", page: "Working", screen: "Showing a screen", button: "Doing what a button says", backup: "Checking a backup", safety: "Reading the earlier journal", offline: "Keeping a copy for offline use" };

interface Entry { at: string; version: string; where: keyof typeof WHERE; page: string; kind: string; said: string; lines: string[]; times: number }

/** The error as it may be written down. */
export function entry(where: keyof typeof WHERE, e: unknown, hash = ""): Entry {
  const is = e instanceof Error || (typeof DOMException !== "undefined" && e instanceof DOMException), page = hash.replace(/^#?\/?/, "").split("/")[0];
  return {
    at: `${new Date().toISOString().slice(0, 16).replace("T", " ")} UTC`, version: VERSION, where, page: PAGES.includes(page) ? page : "trades",
    kind: is && /^[A-Za-z]{1,40}$/.test(e.name) ? e.name : "Unknown", said: (is && SAID.exec(e.message)?.[0]) || "",
    lines: is ? [...(e.stack ?? "").matchAll(/\/assets\/(index-[\w-]+\.js:\d+:\d+)/g)].slice(0, 6).map((m) => m[1]) : [], times: 1,
  };
}

let list: Entry[] = [];
function read() { try { const kept = JSON.parse(localStorage.getItem(KEY) ?? "[]"); if (Array.isArray(kept)) list = kept.filter((x) => Array.isArray(x?.lines)); } catch { /* storage is blocked or not readable: start afresh */ } }
read();

/** Writes an error down. The same one again only counts up. */
export function note(where: keyof typeof WHERE, e: unknown) {
  const x = entry(where, e, location.hash), same = ({ at: _a, times: _t, ...rest }: Entry) => JSON.stringify(rest), again = list.findIndex((y) => same(y) === same(x));
  if (again >= 0) x.times += list.splice(again, 1)[0].times;
  list = [...list, x].slice(-MOST);
  try { localStorage.setItem(KEY, JSON.stringify(list)); } catch { /* kept until the page is closed */ }
}

/** Errors nothing else has dealt with. */
export function watchErrors() {
  addEventListener("error", (e) => { if (e.error) note("page", e.error); });
  addEventListener("unhandledrejection", (e) => note("page", e.reason));
  addEventListener("storage", (e) => { if (e.key === KEY) read(); });      // another tab wrote one down
}

/** The whole report, as it is shown and saved. */
export function report(about: string[]): string {
  return ["Recap Journal report", `Version ${VERSION}`, ...about, "", list.length ? "What went wrong, newest first:" : "Nothing has gone wrong in this browser.",
    ...[...list].reverse().flatMap((x) => ["", `${x.at}, version ${x.version}${x.times > 1 ? `, ${x.times} times` : ""}`, `${WHERE[x.where] ?? "Working"} (${x.page}): ${[x.kind, x.said].filter(Boolean).join(", ")}`, ...x.lines.map((l) => `  ${l}`)])].join("\n") + "\n";
}

/** The browser and system, without the name of the phone or anything else. */
export const browser = (agent: string) => agent.match(/(Edg|EdgA|EdgiOS|OPR|SamsungBrowser|Firefox|FxiOS|Chrome|CriOS|Version)\/\d+(\.\d+)?|Windows NT \d+(\.\d+)?|Android \d+(\.\d+)?|OS \d+(_\d+)+|Mac OS X \d+([._]\d+)*|Linux/g)?.join(", ") || "Unknown";
