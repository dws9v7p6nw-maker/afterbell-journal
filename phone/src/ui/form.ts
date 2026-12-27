// What the add / edit form does. The phone and the computer each lay it out their own way.
import { useRef, useState } from "react";
import { fromUtc, hhmm } from "../core/time";
import { fromDraft, newDraft, toDraft, worked, type Draft } from "../data/draft";
import { current, keepSafe, save } from "../data/store";
import type { Question, Trade } from "../data/types";
import { setUnsaved, useTask, useUnsaved } from "./kit";
import { setView, today } from "./months";
import { newPictures } from "./pictures";

export function useTradeForm(id: string, onSaved: (t: Trade) => void) {
  const { config, trades } = current(), [base, setBase] = useState(() => trades.find((t) => t.id === id) ?? null);
  const start = () => (base ? toDraft(base, config) : newDraft(config, today(), hhmm(fromUtc(Date.now(), config.zone)))), [first, setFirst] = useState(start), [d, setD] = useState(first);
  const task = useTask(), dirty = JSON.stringify(d) !== JSON.stringify(first), w = worked(d, base);
  useUnsaved(dirty);
  const set = (v: Partial<Draft>) => setD((x) => ({ ...x, ...v }));
  const saving = useRef(false);     // pressed again before the first has finished (Ctrl+S held down): saved once, not twice
  const submit = () => { if (saving.current) return Promise.resolve(); saving.current = true; return task.run(async () => {
    const { trade, symbol } = fromDraft(d, current().config, base);
    if (trade.pnl == null && !base && !confirm(`The amount is empty, so this ${trade.result} is saved without a P/L. Save anyway?`)) return;
    if (base?.source === "sample" && !confirm("This was a made-up trade. Saving makes it one of your own, and the other made-up trades go. Save it?")) return;
    await save({ put: [trade], images: newPictures(trade.images), config: symbol && ((c) => ({ ...c, symbols: [...c.symbols, symbol] })), base: base ?? undefined });
    void keepSafe();
    const now = current().trades.find((t) => t.id === trade.id) ?? trade, again = toDraft(now, current().config);
    setBase(now); setFirst(again); setD(again); setUnsaved(false);
    setView({ month: now.date.slice(0, 7), account: "" });
    onSaved(now);
  }).finally(() => { saving.current = false; }); };
  /** The flag of a saved trade is kept at once; the rest of the form is left as it is. */
  const flag = () => {
    const review = !d.review;
    if (!base) { set({ review }); return; }
    void task.run(async () => {
      const t = { ...base, review, updated: new Date().toISOString() };
      await save({ put: [t], base });
      setBase(t); set({ review }); setFirst({ ...first, review });
    });
  };
  const remove = (after: () => void) => task.run(async () => {
    if (!base || !confirm("Delete this trade for good?")) return;
    await save({ remove: [base.id] });
    setUnsaved(false); after();
  });
  const answer = (q: Question, v: number | null) => { const { [q.id]: _, ...rest } = d.answers; set({ answers: v == null ? rest : { ...rest, [q.id]: v } }); };
  return { d, set, w, base, dirty, submit, flag, remove, answer, ...task };
}
export type Form = ReturnType<typeof useTradeForm>;

/** The ones offered: what is in the list, and whatever this trade already has. */
export const offered = <T extends { id: string; hidden: boolean }>(list: T[], has: string | string[]) => list.filter((x) => !x.hidden || has === x.id || (Array.isArray(has) && has.includes(x.id)));
export const asked = (list: Question[], answers: Record<string, number>) => list.filter((q) => !q.hidden || q.id in answers);
export function byCategory<T extends { category: string; group: string }>(tags: T[]): [string, [string, T[]][]][] {
  const out = new Map<string, Map<string, T[]>>();
  for (const t of tags) { const c = out.get(t.category) ?? new Map<string, T[]>(); out.set(t.category, c); c.set(t.group, [...(c.get(t.group) ?? []), t]); }
  return [...out].map(([c, g]) => [c, [...g]]);
}
