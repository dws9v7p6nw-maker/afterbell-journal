// Missed reads: setups that were seen but not taken. The phone's screens, and the form the computer uses too.
import { useState } from "react";
import { fmtNum, fmtR, round, typedNumber } from "../core/text";
import { dayWords, fmtTime, fromIso, fromUtc, hhmm } from "../core/time";
import { MISSED, missedR, nameOf, PARTIAL_SHARE, riskReward, sideOf } from "../data/calc";
import { OTHER, typedSymbol } from "../data/draft";
import { missedNumbers } from "../data/stats";
import { current, keepSafe, newId, save } from "../data/store";
import type { Missed, MissedOutcome, Shot, Side } from "../data/types";
import { offered } from "./form";
import { Chips, Empty, Field, go, Heading, Plus, Screen, setUnsaved, Stack, useTask, useUnsaved } from "./kit";
import { today } from "./months";
import { newPictures } from "./pictures";
import { Missing, ShotEditor } from "./trades";

const outcomeWords = (o: MissedOutcome) => MISSED.find(([k]) => k === o)?.[1] ?? "Outcome not set";
const NUMBERS = ["entry", "stop", "target", "partial", "share"] as const;
const LABEL = { entry: "The entry", stop: "The stop", target: "The target", partial: "The partial take profit", share: "The % closed at the partial" };
type Draft = Pick<Missed, "date" | "time" | "symbolId" | "strategyId" | "direction" | "outcome" | "notes"> & Record<(typeof NUMBERS)[number], string> & { symbolOther: string; images: Shot[] };

function toDraft(m: Missed | null): Draft {
  const { config: c } = current(), text = (v: number | null | undefined) => (v == null ? "" : fmtNum(v)), symbol = c.symbols.find((s) => s.id === m?.symbolId);
  return { date: m?.date ?? today(), time: m ? m.time : hhmm(fromUtc(Date.now(), c.zone)), symbolId: symbol?.hidden ? OTHER : m?.symbolId ?? "", symbolOther: symbol?.hidden ? symbol.name : "", strategyId: m?.strategyId ?? "", direction: m?.direction ?? "",
    outcome: m?.outcome ?? "", notes: m?.notes ?? "", images: m?.images ?? [], entry: text(m?.entry), stop: text(m?.stop), target: text(m?.target), partial: text(m?.partial), share: text(m?.share) };
}

export function useMissedForm(id: string, done: (m: Missed | null) => void) {
  const [base, setBase] = useState(() => current().missed.find((m) => m.id === id) ?? null), [first, setFirst] = useState(() => toDraft(base)), [d, setD] = useState(first), task = useTask();
  const dirty = JSON.stringify(d) !== JSON.stringify(first), n = Object.fromEntries(NUMBERS.map((k) => [k, typedNumber(d[k])])) as Record<(typeof NUMBERS)[number], number | null>;
  useUnsaved(dirty);
  const [rr, rrNote] = riskReward(n.entry, n.stop, n.target), side: Side = d.direction || sideOf(n.entry, n.stop), r = missedR({ ...n, outcome: d.outcome });
  const submit = () => task.run(async () => {
    const bad = NUMBERS.find((k) => d[k].trim() && n[k] == null);
    if (fromIso(d.date) == null) throw new Error("Choose the date of the read.");
    if (d.symbolId === OTHER ? !d.symbolOther.trim() : !d.symbolId) throw new Error(d.symbolId === OTHER ? "Type the symbol for “Other”." : "Choose a symbol.");
    if (bad) throw new Error(`${LABEL[bad]}: “${d[bad].trim()}” isn’t a number.`);
    if (n.share != null && (n.share <= 0 || n.share >= 100)) throw new Error("The % closed at the partial has to be between 0 and 100.");
    if (d.outcome.startsWith("partial") && n.partial == null) throw new Error("That outcome needs the planned partial TP price.");
    const symbol = typedSymbol(d.symbolId, d.symbolOther, current().config), at = new Date().toISOString(), { date, time, strategyId, outcome, images } = d;
    const m: Missed = { id: base?.id ?? newId(), date, time, strategyId, outcome, images, ...n, symbolId: symbol.id, direction: side, notes: d.notes.trim(), created: base?.created ?? at, updated: at };
    await save({ putMissed: [m], images: newPictures(images), base: base ?? undefined, config: symbol.fresh && ((c) => ({ ...c, symbols: [...c.symbols, symbol.fresh!] })) });
    void keepSafe();
    const again = toDraft(m);
    setBase(m); setFirst(again); setD(again); setUnsaved(false); done(m);
  });
  const remove = () => task.run(async () => { if (base && confirm("Delete this missed read for good?")) { await save({ removeMissed: [base.id] }); setUnsaved(false); done(null); } });
  return { d, set: (v: Partial<Draft>) => setD((x) => ({ ...x, ...v })), n, rr, rrNote, side, r, base, dirty, submit, remove, ...task };
}

function MissedList() {
  const { missed, config: c } = current();
  return (
    <div className="group list">{missed.map((m) => { const r = missedR(m); return (
      <a className="row" key={m.id} href={`#/missed/${m.id}`}>
        <span className="grow"><span className="t">{nameOf(c.symbols, m.symbolId)}<span className="quiet" style={{ fontWeight: 400, fontSize: "var(--sub)" }}>{nameOf(c.strategies, m.strategyId)}</span></span>
          <span className="s"><span>{dayWords(m.date)}</span>{m.time && <span>{fmtTime(m.time)}</span>}<span className="clip">{outcomeWords(m.outcome)}</span></span></span>
        <span className="v" style={{ minWidth: 0 }}>{r == null ? "–" : fmtR(r)}</span>
      </a>); })}</div>);
}

export function MissedPage() {
  const { missed } = current(), s = missedNumbers(missed);
  return (
    <Screen tab="missed" right={<a className="ibtn add" href="#/missed/new" aria-label="Add missed read"><Plus /></a>} title="Missed reads">
      <div className="sum"><b>{s.withR ? fmtR(round(s.total, 1)) : "–"}</b><span>{missed.length} {missed.length === 1 ? "read" : "reads"} you did not take</span></div>
      {!missed.length ? <Empty title="No missed reads yet.">Tap + to add a setup you read but did not take.</Empty> : (
        <MissedList />)}
      <p className="gf">Kept apart from trades. They never count in trade stats.</p>
    </Screen>
  );
}

export function MissedForm({ id }: { id: string }) {
  const f = useMissedForm(id, () => go("/missed")), { d, set, r } = f, { config: c } = current();
  if (id && !f.base) return <Missing tab="missed" to="missed" up="Missed" />;
  const number = (k: (typeof NUMBERS)[number], label: string, placeholder = "–") => <Field label={label} inputMode="decimal" placeholder={placeholder} value={d[k]} onChange={(e) => set({ [k]: e.target.value })} />;
  return (
    <Screen tab="missed" editor title={f.base ? "Missed read" : "New missed read"} left={<button className="tbtn" onClick={() => { if (!f.dirty || confirm("Leave without saving your changes?")) { setUnsaved(false); go("/missed"); } }}>Cancel</button>}
      right={<button className="tbtn strong" disabled={f.busy} onClick={f.submit}>{f.busy ? "Saving" : "Save"}</button>} below={f.error && <div className="err" role="alert">{f.error}</div>}>
      <div className="group first"><Field label="Date" type="date" value={d.date} onChange={(e) => set({ date: e.target.value })} /><Field label="Time" type="time" value={d.time} onChange={(e) => set({ time: e.target.value })} /></div>
      <div className="group next">
        <Stack label="Symbol"><Chips options={[...offered(c.symbols, "").map((s): [string, string] => [s.id, s.name]), [OTHER, "Other"]]} value={d.symbolId} onChange={(v) => set({ symbolId: v! })} />
          {d.symbolId === OTHER && <input className="box" aria-label="Symbol" placeholder="Symbol" value={d.symbolOther} onChange={(e) => set({ symbolOther: e.target.value })} />}</Stack>
        <Stack label="Setup" note={!offered(c.strategies, "").length && "Your strategies show here once you add them in Settings."}><Chips optional options={offered(c.strategies, d.strategyId).map((s) => [s.id, s.name])} value={d.strategyId} onChange={(v) => set({ strategyId: v ?? "" })} /></Stack>
        <Stack label="Direction" note={!d.direction && f.side && `From the prices: ${f.side}`}><Chips<Side> optional options={[["long", "Long"], ["short", "Short"]]} value={d.direction || null} onChange={(v) => set({ direction: v ?? "" })} /></Stack>
      </div>
      <Heading>Prices</Heading>
      <div className="group">{number("entry", "Entry")}{number("stop", "Stop")}{number("target", "Target")}{number("partial", "Partial TP", "Optional")}{number("share", "% closed at partial", String(PARTIAL_SHARE))}</div>
      {f.rrNote && <p className="gf">{f.rr ? `R:R ${f.rr.toFixed(2)}, ${f.rrNote}.` : `${f.rrNote}.`}</p>}
      <Heading>Outcome</Heading>
      <div className="group">
        <Stack label="What happened?"><Chips<MissedOutcome> optional options={MISSED} value={d.outcome || null} onChange={(v) => set({ outcome: v ?? "" })} /></Stack>
        <div className="row"><span className="k">Result</span><span className="val">{r != null ? <span className="v">{fmtR(r)}</span> : <span className="note">{d.outcome ? "Add the prices to work it out" : "Not known yet"}</span>}</span></div>
      </div>
      <Heading>Notes</Heading>
      <div className="group"><textarea aria-label="Notes" placeholder="What you saw, and why you passed" value={d.notes} onChange={(e) => set({ notes: e.target.value })} /></div>
      <Heading>Screenshots</Heading>
      <ShotEditor images={d.images} onChange={(images) => set({ images })} />
      {f.base && <><Heading /><div className="group"><button className="row act" disabled={f.busy} onClick={f.remove}>Delete missed read</button></div></>}
    </Screen>
  );
}
