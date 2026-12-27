// The add / edit form: what was typed -> a trade, or what is wrong with it.
import { fmtNum, round, typedNumber } from "../core/text";
import { fromIso } from "../core/time";
import { canonical } from "../core/symbols";
import { endingPnl, exitPnl, resultOf, riskReward, sideOf } from "./calc";
import { newId, symbolItem } from "./store";
import type { Config, Ending, Exit, Result, Side, SymbolItem, Trade } from "./types";

const LABEL = { contracts: "Contracts", entry: "Entry price", exit: "Exit price", stop: "Stop loss", target: "Take profit", risk: "Risk", rr: "Risk : reward", amount: "The amount" };
export type NumberField = keyof typeof LABEL;
const NUMBERS = Object.keys(LABEL) as NumberField[];
/** `was`: the exit as an import filled it in. */
export interface Part { price: string; size: string; pnl: string; was?: Exit }
export const noPart = (): Part => ({ price: "", size: "", pnl: "" });
export const OTHER = "other";          // the chosen symbol or strategy is the one typed beside it

export interface Draft extends Record<NumberField, string>,
  Pick<Trade, "date" | "time" | "exitTime" | "accountId" | "symbolId" | "strategyId" | "strategyOther" | "contract" | "tagIds" | "ending" | "rating" | "reduced" | "rules" | "review" | "notes" | "other" | "images" | "answers"> {
  symbolOther: string; rrTyped: boolean;
  override: boolean;                    // an ending is picked, but the amount is typed
  result: Result | null;                // picked by hand when there is no ending
  parts: Part[]; runner: Part & { ending: Ending }; partials: boolean;   // closed in parts
}

const text = (v: number | null) => (v == null ? "" : fmtNum(v));
const part = (x: Exit | undefined): Part => (x ? { price: text(x.price), size: text(x.size), pnl: x.typed ? text(x.pnl) : "", ...(x.by != null && { was: x }) } : noPart());
/** What an import knows of an exit, less what was changed by hand. */
const facts = (x: Part, ending: Ending): Pick<Exit, "at" | "by" | "auto"> => {
  const { was } = x, own = was && part(was), said = was?.ending === ending;
  return was ? { at: was.at, by: said ? was.by : "", auto: !!was.auto && said && own!.price === x.price && own!.size === x.size && own!.pnl === x.pnl } : {};
};

export function newDraft(c: Config, date: string, time: string): Draft {
  return { date, time, exitTime: "", accountId: c.accounts.filter((a) => !a.hidden).length === 1 ? c.accounts.find((a) => !a.hidden)!.id : "", symbolId: "", symbolOther: "", strategyId: "", strategyOther: "", contract: "", tagIds: [], ending: "",
    rating: 3, reduced: false, rules: null, review: false, notes: "", other: "", images: [], answers: {}, rrTyped: false, override: false, result: null, parts: [], runner: { ...noPart(), ending: "" }, partials: false,
    contracts: "", entry: "", exit: "", stop: "", target: "", risk: "", rr: "", amount: "" };
}

export function toDraft(t: Trade, c: Config): Draft {
  const { date, time, exitTime, accountId, strategyOther, contract, tagIds, ending, rating, reduced, rules, review, notes, other, images, answers } = t;
  const symbol = c.symbols.find((s) => s.id === t.symbolId), runner = t.exits.find((x) => x.kind === "runner");
  return { date, time, exitTime, accountId, strategyOther, contract, tagIds, ending, rating, reduced, rules, review, notes, other, images, answers,
    symbolId: symbol?.hidden ? OTHER : t.symbolId, symbolOther: symbol?.hidden ? symbol.name : "", strategyId: strategyOther ? OTHER : t.strategyId,
    rrTyped: t.rr != null, override: t.pnlTyped, result: t.result, partials: t.exits.length > 0, parts: t.exits.filter((x) => x.kind === "partial").map(part), runner: { ...part(runner), ending: runner?.ending ?? "" },
    contracts: text(t.contracts), entry: text(t.entry), exit: text(t.exit), stop: text(t.stop), target: text(t.target), risk: text(t.risk), rr: text(t.rr), amount: t.pnl ? text(Math.abs(t.pnl)) : "" };
}

/** What the form works out by itself while you type. */
export function worked(d: Draft, base: Trade | null = null) {
  const n = Object.fromEntries(NUMBERS.map((k) => [k, typedNumber(d[k])])) as Record<NumberField, number | null>;
  const [auto, rrNote] = riskReward(n.entry, n.stop, n.target), rr = d.rrTyped ? n.rr : auto;
  const side: Side = base?.fills.length ? base.direction : sideOf(n.entry, n.stop) || base?.direction || "";
  const mode = d.partials ? "parts" : !d.ending ? "hand" : d.override ? "override" : "auto";
  const [byEnding, missing] = endingPnl(d.ending || "be", n.risk, n.entry, n.stop, rr, n.exit);

  // Closed in parts: every exit's P/L is typed, or worked out from its price and its share of the position.
  const level = { tp: n.target, sl: n.stop, be: n.entry, manual: null, "": null }[d.runner.was ? "" : d.runner.ending];     // where the runner ended, when that says it
  const rows = [...d.parts, d.runner], sizes = rows.map((x) => typedNumber(x.size)), all = sizes.every((s) => s != null && s > 0) ? sizes.reduce((a, b) => a! + b!, 0)! : null;
  const exits = rows.map((x, i): Omit<Exit, "pnl"> & { pnl: number | null } => {
    const last = i === rows.length - 1, price = (last ? level : null) ?? typedNumber(x.price), typed = typedNumber(x.pnl);
    return { kind: last ? "runner" : "partial", price, size: sizes[i], pnl: typed ?? exitPnl(n.risk, n.entry, n.stop, price, all ? sizes[i]! / all : null), typed: typed != null, ending: last ? d.runner.ending : "", ...facts(x, last ? d.runner.ending : "") };
  });
  const parts = exits.some((x) => x.pnl == null) ? null : exits.reduce((s, x) => s + x.pnl!, 0);

  const pnl = mode === "parts" ? parts : mode === "auto" ? byEnding : null, own = mode === "hand" || mode === "override";
  return { n, rr, auto, rrNote, side, mode, pnl, missing, level, exits, byEnding: d.ending ? byEnding : null, result: own ? d.result : pnl == null ? null : resultOf(pnl) };
}
export type Worked = ReturnType<typeof worked>;

/** A symbol typed under Other: the one of that name in the list, or a new one that isn't offered for other trades. */
export function typedSymbol(id: string, typed: string, c: Config): { id: string; fresh?: SymbolItem } {
  if (id !== OTHER) return { id };
  const name = typed.trim().toUpperCase(), known = c.symbols.find((s) => s.name.trim().toUpperCase() === name);
  if (known) return { id: known.id };
  const fresh = { ...symbolItem(name), hidden: true };
  return { id: fresh.id, fresh };
}

/** Throws with the reason when something typed can't be used. */
export function fromDraft(d: Draft, c: Config, base: Trade | null, now = new Date().toISOString()): { trade: Trade; symbol?: SymbolItem } {
  if (fromIso(d.date) == null) throw new Error("Choose the date of the trade.");
  if (!c.accounts.some((a) => a.id === d.accountId)) throw new Error("Choose which account this trade was taken on.");
  if (d.symbolId === OTHER ? !d.symbolOther.trim() : !c.symbols.some((s) => s.id === d.symbolId)) throw new Error(d.symbolId === OTHER ? "Type the symbol for “Other”." : "Choose a symbol.");
  if (d.strategyId === OTHER && !d.strategyOther.trim()) throw new Error("Give your “Other” strategy a name.");
  if (d.exitTime && !d.time) throw new Error("Add the entry time too, so the trade’s duration and session can be worked out.");
  const contract = d.contract.trim() && canonical(d.contract, +d.date.slice(0, 4));
  if (d.contract.trim() && !contract) throw new Error("Type the contract like MNQZ6 or MNQZ2026, or clear it to have it worked out.");
  const w = worked(d, base), { n } = w;
  for (const k of NUMBERS) {
    if (d[k].trim() && n[k] == null) throw new Error(`${LABEL[k]}: “${d[k].trim()}” isn’t a number.`);
    if (/^(contracts|risk|rr)$/.test(k) && n[k] != null && n[k]! <= 0 && (k !== "rr" || d.rrTyped)) throw new Error(`${LABEL[k]} has to be more than 0.`);
  }
  if (w.mode === "auto" && w.pnl == null) throw new Error(`To work out the P/L, add ${w.missing}. Or turn on Override and type it yourself.`);
  if (w.mode === "parts") {
    if (!d.parts.length) throw new Error("Add at least one partial, or turn off “Took partials”.");
    if (!d.runner.ending && !base?.exits.some((x) => x.kind === "runner" && !x.ending)) throw new Error("Choose how the runner ended.");
    const i = w.exits.findIndex((x) => x.pnl == null), bad = [...d.parts, d.runner].flatMap((x) => [x.price, x.size, x.pnl]).find((x) => x.trim() && typedNumber(x) == null);
    if (bad) throw new Error(`“${bad.trim()}” isn’t a number.`);
    if (i >= 0) throw new Error(`Type the P/L of ${i === d.parts.length ? "the runner" : `partial ${i + 1}`}, or add what is needed to work it out: every exit’s price and contracts, the risk, the entry and the stop loss.`);
  }
  if (!w.result) throw new Error("Choose the result: Win, Loss or Breakeven.");
  let pnl = w.pnl == null ? null : round(w.pnl, 2) + 0;
  if (w.mode === "hand" || w.mode === "override") {
    const same = base && base.result === d.result && (base.pnl ? text(Math.abs(base.pnl)) : "") === d.amount;       // not touched: every cent stays as it was
    pnl = same ? base.pnl : d.result === "breakeven" ? 0 : n.amount == null ? null : Math.abs(n.amount) * (d.result === "loss" ? -1 : 1);
  }
  const sameTimes = base && base.date === d.date && base.time === d.time && base.exitTime === d.exitTime;
  const exitDays = sameTimes ? base.exitDays : d.time && d.exitTime && d.exitTime < d.time ? 1 : 0;   // an exit earlier on the clock was the next day
  const { date, time, exitTime, accountId, tagIds, rating, reduced, rules, review, images, answers } = d, { contracts, entry, exit, stop, target, risk } = n, symbol = typedSymbol(d.symbolId, d.symbolOther, c), parts = w.mode === "parts";
  return { symbol: symbol.fresh, trade: { id: base?.id ?? newId(), date, time, exitTime, exitDays, accountId, symbolId: symbol.id, strategyId: d.strategyId === OTHER ? "" : d.strategyId, strategyOther: d.strategyId === OTHER ? d.strategyOther.trim() : "",
    contract: base && base.symbolId !== symbol.id && contract === base.contract ? "" : contract, direction: w.side, tagIds, rating, reduced, rules, review, images, answers, notes: d.notes.trim(), other: d.other.trim(),
    contracts, entry, exit, stop, target, targets: base && base.target === target ? base.targets : target == null ? [] : [target],
    rr: d.rrTyped ? n.rr : null, risk, ending: parts ? "" : d.ending, pnlTyped: w.mode === "override", exits: parts ? w.exits.map((x) => ({ ...x, pnl: x.typed ? x.pnl! : round(x.pnl!, 2) + 0 })) : [],
    pnl, result: w.mode === "hand" || w.mode === "override" ? w.result : resultOf(pnl!), check: "", fills: base?.fills ?? [], source: !base || base.source === "sample" ? "typed" : base.source, importId: base?.importId ?? "", created: base?.created ?? now, updated: now } };
}
