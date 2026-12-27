// Trades on a phone: the month's list, one trade, and the form to add or change one.
import { useRef, useState } from "react";
import { fmtNum, fmtR, many, money, plain, sentence } from "../core/text";
import { dayWords, fmtTime, fromIso, momentWords } from "../core/time";
import { answerOptions, answerWords, ENDINGS, endingName, exitFacts, heldFor, inR, nameOf, riskShare, RESULTS, rrOf, sideWord, starsText, strategyOf, summarise } from "../data/calc";
import { noPart, OTHER, type NumberField, type Part } from "../data/draft";
import { canSample, lookAround } from "../data/sample";
import { current, save } from "../data/store";
import type { Ending, Question, Result, Trade } from "../data/types";
import { AddChip, BackTo, Chips, Cross, Empty, ErrorBox, Field, Flag, go, Heading, Plus, Pnl, Screen, setUnsaved, Stack, Stars, Switch, useTask, Value } from "./kit";
import { asked, byCategory, offered, useTradeForm, type Form } from "./form";
import { addPicture, Picture, Viewer } from "./pictures";
import { BackupBar, mayBeCleared } from "./settings";
import { MonthSteps, monthWords, setView, today, useView } from "./months";
import type { Shot } from "../data/types";

export const toneOf = (v: number) => (Number(v.toFixed(2)) > 0 ? "win" : Number(v.toFixed(2)) < 0 ? "loss" : "");

function TradeRow({ t }: { t: Trade }) {
  const { config } = current(), r = inR(t), strategy = strategyOf(config, t);
  return (
    <a className="row" href={`#/trade/${t.id}`}>
      <span className="grow">
        <span className="t">{nameOf(config.symbols, t.symbolId)}{t.time && <span className="tt">· {fmtTime(t.time)}</span>}{t.review && <span className="fl" title="Flagged for review"><Flag /></span>}</span>
        <span className="s">
          {t.time && <span className="st">{fmtTime(t.time)}</span>}<span>{nameOf(config.accounts, t.accountId)}</span>
          {t.check ? <span className="clip">To check</span> : strategy && <span className="clip">{strategy}</span>}{t.rating > 0 && <span className="rs">{starsText(t.rating)}</span>}
        </span>
      </span>
      <span className="end"><Pnl t={t} /><span className="sv">{r != null ? fmtR(r) : " "}</span></span>
    </a>
  );
}

export const Days = ({ trades }: { trades: Trade[] }) => [...new Set(trades.map((t) => t.date))].map((d) => {
  const on = trades.filter((t) => t.date === d), day = summarise(on);
  return <section key={d} id={`day-${d}`} className="grp" style={{ scrollMarginTop: 110 }}><div className="dh"><span>{dayWords(d)}</span>{day.count > day.unknown && <span className={`dp ${toneOf(day.total)}`}>{plain(day.total)}</span>}</div>{on.map((t) => <TradeRow key={t.id} t={t} />)}</section>;
});

/** What a new journal says, until there is a trade in it. */
export function Welcome() {
  const { config } = current(), task = useTask();
  return (
    <>
      <Empty title="Your journal is empty">Everything you add stays on this device. There is no account to make, and none of it is sent anywhere.</Empty>
      <div className="btns">
        <a className="btn primary" href="#/new">Add a trade</a>
        <a className="btn" href="#/settings/strategies">Set up your strategies</a>
        <a className="btn" href="#/settings">Restore a backup</a>
        {canSample(config) && <button className="btn" disabled={task.busy} onClick={() => task.run(() => save(lookAround(config, fromIso(today())!)))}>Look around with made-up trades</button>}
      </div>
      <ErrorBox text={task.error} />
      {mayBeCleared && <p className="gf edge">On an iPhone or iPad, first use Share &gt; Add to Home Screen and open the journal from there. Safari may delete what a website keeps after a week without a visit.</p>}
    </>
  );
}

export function Trades({ flagged = false }: { flagged?: boolean }) {
  const { trades: every } = current(), v = useView(), [name, year] = monthWords(v.month), trades = flagged ? every.filter((t) => t.review) : v.trades, s = summarise(trades);
  return (
    <Screen tab="" left={flagged ? <BackTo to="">Trades</BackTo> : <a className="tbtn quiet" href="#/flagged">Flagged</a>} title={flagged ? "Needs review" : <>{name} <span>{year}</span></>}
      right={!flagged && <><MonthSteps month={v.month} /><a className="ibtn add" href="#/new" aria-label="Add trade"><Plus /></a></>}>
      {every.length > 0 && <div className="sum"><b className={toneOf(s.total)}>{plain(s.total)}</b><span>{many(s.count, "trade")}</span>{s.winRate != null && <span>{s.winRate.toFixed(0)}% win</span>}{s.r != null && <span>{fmtR(s.r)}</span>}
        {s.unknown > 0 && <span>{s.unknown} without a P/L</span>}</div>}
      <BackupBar />
      {!every.length ? <Welcome /> : !trades.length && (flagged ? <Empty title="Nothing is flagged for review." /> : <Empty title="No trades this month.">Tap + to add one.</Empty>)}
      {!flagged && every.length > 0 && !trades.length && <div className="btns"><button className="btn" onClick={() => setView({ month: "" })}>Go to the latest trade</button></div>}
      <Days trades={trades} />
    </Screen>
  );
}

export const Missing = ({ tab = "", to = "", up = "Trades" }) => <Screen tab={tab} left={<BackTo to={to}>{up}</BackTo>} title="Not found"><Empty title="This isn’t in your journal any more." /></Screen>;

export function Shots({ images }: { images: Shot[] }) {
  const [open, setOpen] = useState<number | null>(null);
  return <><div className="shots">{images.map((im, i) => <figure key={im.id}><Picture id={im.id} alt={im.timeframe} onClick={() => setOpen(i)} />{im.timeframe && <figcaption>{im.timeframe}</figcaption>}</figure>)}</div>
    {open != null && <Viewer images={images} start={open} onClose={() => setOpen(null)} />}</>;
}
const num = (v: number | null) => (v == null ? "–" : fmtNum(v));
const word = (b: boolean | null) => (b == null ? "–" : b ? "Yes" : "No");

export function TradePage({ id }: { id: string }) {
  const { trades, config: c } = current(), t = trades.find((x) => x.id === id), task = useTask();
  if (!t) return <Missing />;
  const r = inR(t), held = heldFor(t), share = riskShare(c, t), rr = rrOf(t), strategy = c.strategies.find((s) => s.id === t.strategyId), tags = c.tags.filter((g) => t.tagIds.includes(g.id));
  const answers = [...c.questions, ...c.strategies.flatMap((s) => s.checklist)].filter((q) => q.id in t.answers), times = [t.time, t.exitTime].filter(Boolean).map(fmtTime).join(" to ");
  return (
    <Screen tab="" left={<BackTo to="">Trades</BackTo>} right={<a className="tbtn" href={`#/trade/${id}/edit`}>Edit</a>} title={nameOf(c.symbols, t.symbolId)}>
      <div className="sum"><b className={t.result}>{t.pnl == null ? "P/L not set" : t.result === "breakeven" ? "Breakeven" : plain(t.pnl)}</b>{r != null && <span>{fmtR(r)}</span>}<span>{dayWords(t.date)}</span>{times && <span>{times}</span>}
        {t.review && <span style={{ color: "var(--text)" }}>Flagged for review</span>}</div>
      {t.check && <p className="error">{sentence(t.check)}</p>}
      <Heading>{t.contract ? `${nameOf(c.symbols, t.symbolId)} ${t.contract}` : "Trade"}</Heading>
      <div className="group"><Value k="Account">{nameOf(c.accounts, t.accountId)}</Value><Value k="Strategy">{t.strategyOther || strategy?.name || "–"}</Value><Value k="Side">{sideWord(t.direction) || "–"}</Value>{held && <Value k="Duration">{held}</Value>}</div>
      <Heading>Plan</Heading>
      <div className="group">
        <Value k="Risk">{t.risk == null ? "–" : money(t.risk)}{share != null && <span className="quiet" style={{ marginLeft: 8, fontSize: "var(--foot)" }}>{share.toFixed(2)}%</span>}</Value>
        <Value k="Entry">{num(t.entry)}</Value><Value k="Stop loss">{num(t.stop)}</Value><Value k="Take profit">{t.targets.length > 1 ? t.targets.map(fmtNum).join(", ") : num(t.target)}</Value><Value k="Contracts">{num(t.contracts)}</Value><Value k="Planned R:R">{rr ? rr.toFixed(2) : "–"}</Value>
      </div>
      <Heading>Result</Heading>
      <div className="group">
        <Value k="Outcome">{t.exits.length ? `Closed in ${t.exits.length} parts` : (endingName(t.ending) || (t.fills.length ? "From the import" : "Picked by hand")) + (t.pnlTyped ? ", P/L typed in" : "")}</Value><Value k="Exit price">{num(t.exit)}</Value>
        {t.exits.map((x, i) => <div className="row" key={i}><span className="grow"><span className="k" style={{ display: "block" }}>{x.kind === "runner" ? "Runner" : `Partial ${i + 1}`}</span>
          <span className="s wrap">{x.price != null && <span>{fmtNum(x.price)}</span>}{x.size != null && <span>{many(x.size, "contract")}</span>}{!x.by && x.ending && <span>{endingName(x.ending)}</span>}{exitFacts(x, t.risk, t.date).map((v) => <span key={v}>{v}</span>)}{x.auto && <span className="src">Imported</span>}</span></span><span className={`v ${toneOf(x.pnl) || "breakeven"}`}>{plain(x.pnl)}</span></div>)}
      </div>
      <Heading>Review</Heading>
      <div className="group"><Value k="Quality">{t.rating ? `${t.rating} / 5` : "–"}</Value><Value k="Reduced risk">{word(t.reduced)}</Value><Value k="Rules followed">{word(t.rules)}</Value>{answers.map((q) => <Value key={q.id} k={q.name}>{answerWords(q, t.answers[q.id])}</Value>)}</div>
      {tags.length > 0 && <><Heading>Tags</Heading><div className="chips inset">{tags.map((g) => <span key={g.id} className="tagx">{g.name}{g.mistake ? " (mistake)" : ""}</span>)}</div></>}
      {(t.notes || t.other) && <><Heading>Notes</Heading><div className="group"><div className="prose">{[t.notes, t.other].filter(Boolean).join("\n\n")}</div></div></>}
      {t.images.length > 0 && <><Heading>Screenshots</Heading><Shots images={t.images} /></>}
      {t.fills.length > 0 && <><Heading>Imported fills</Heading><div className="group">{t.fills.map((x) => <div className="row" key={x.key}><span className="grow">{x.side === "buy" ? "Buy" : "Sell"} {fmtNum(x.qty)}<span className="s"><span>{momentWords(x.at.slice(0, 10), x.at.slice(11, 16))}</span></span></span><span className="val">{fmtNum(x.price)}</span></div>)}</div></>}
      <ErrorBox text={task.error} />
      <Heading />
      <div className="group"><button className="row act" disabled={task.busy} onClick={() => { if (confirm("Delete this trade for good?")) void task.run(async () => { await save({ remove: [id] }); go("/"); }); }}>Delete trade</button></div>
    </Screen>
  );
}

// ---- the form -----------------------------------------------------------------------------------------------------------

/** Thumbnails with a timeframe each, then a button to add more. */
export function ShotEditor({ images, onChange, timeframes }: { images: Shot[]; onChange: (i: Shot[]) => void; timeframes?: string[] }) {
  // Adding takes a moment: what is changed meanwhile is added to, not undone.
  const task = useTask(), now = useRef(images), change = (i: Shot[]) => { now.current = i; onChange(i); };
  now.current = images;
  const add = (files: File[]) => task.run(async () => { const out: Shot[] = []; try { for (const f of files) out.push(await addPicture(f)); } finally { if (out.length) change([...now.current, ...out]); } });
  return (
    <div className="group">
      {images.length > 0 && <div className="row stack"><div className="editshots">{images.map((im, i) => (
        <div className="cell" key={im.id}><Picture id={im.id} alt={im.timeframe} /><button type="button" className="x" aria-label="Remove screenshot" onClick={() => change(images.filter((x) => x !== im))}><Cross /></button>
          {timeframes && <select aria-label="Timeframe" value={im.timeframe} onChange={(e) => change(images.map((x, j) => (j === i ? { ...x, timeframe: e.target.value } : x)))}><option value="">Timeframe</option>{[...new Set([...timeframes, im.timeframe].filter(Boolean))].map((f) => <option key={f}>{f}</option>)}</select>}</div>
      ))}</div></div>}
      <label className="row act" style={{ cursor: "pointer" }}>{task.busy ? "Adding…" : "Add screenshot"}<input type="file" accept="image/*" multiple className="hid" disabled={task.busy} onChange={(e) => { const f = [...(e.target.files ?? [])]; e.target.value = ""; void add(f); }} /></label>
      {task.error && <div className="row"><span className="note" style={{ color: "var(--text)" }}>{task.error}</span></div>}
    </div>
  );
}

const Answer = ({ q, f }: { q: Question; f: Form }) => <Stack label={q.name}><Chips optional options={answerOptions(q)} value={q.id in f.d.answers ? String(f.d.answers[q.id]) : null} onChange={(v) => f.answer(q, v == null ? null : +v)} /></Stack>;

function Parts({ f }: { f: Form }) {
  const { d, set, w } = f, row = (name: string, p: Part, change: (v: Partial<Part>) => void, i: number, end?: React.ReactNode) => (
    <div key={i}>
      <div className="row"><span className="grow"><span className="t">{name}</span><span className="s wrap">{exitFacts(w.exits[i], w.n.risk, d.date).map((v) => <span key={v}>{v}</span>)}{w.exits[i].auto && <span className="src">Imported</span>}</span></span>{end}</div>
      <Field label="Exit price" inputMode="decimal" value={i === d.parts.length && w.level != null ? fmtNum(w.level) : p.price} readOnly={i === d.parts.length && w.level != null} onChange={(e) => change({ price: e.target.value })} />
      <Field label="Contracts" inputMode="decimal" value={p.size} onChange={(e) => change({ size: e.target.value })} />
      <Field label="P/L ($)" inputMode="text" placeholder={w.exits[i]?.pnl != null ? `Worked out ${money(w.exits[i].pnl!)}` : "Type it"} value={p.pnl} onChange={(e) => change({ pnl: e.target.value })} />
    </div>);
  return (
    <>
      {d.parts.map((p, i) => row(`Partial ${i + 1}`, p, (v) => set({ parts: d.parts.map((x, j) => (j === i ? { ...x, ...v } : x)) }), i, <button type="button" className="link" onClick={() => set({ parts: d.parts.filter((_, j) => j !== i) })}>Remove</button>))}
      <button type="button" className="row act" onClick={() => set({ parts: [...d.parts, noPart()] })}>Add partial</button>
      <Stack label="Runner, the final exit"><Chips<Ending> options={ENDINGS} value={d.runner.ending || null} optional onChange={(v) => set({ runner: { ...d.runner, ending: v ?? "" } })} /></Stack>
      {row("Runner", d.runner, (v) => set({ runner: { ...d.runner, ...v } }), d.parts.length)}
      <div className="row"><span className="k">Total P/L</span><span className="val">{w.pnl == null ? <span className="note">Each exit needs a P/L</span> : <span className={`v ${w.result}`}>{plain(w.pnl)}</span>}</span></div>
    </>
  );
}

export function TradeForm({ id }: { id: string }) {
  const f = useTradeForm(id, (t) => go(`/trade/${t.id}`)), { d, set, w, base } = f, { config: c } = current();
  if (id && !base) return <Missing />;
  const strategy = c.strategies.find((s) => s.id === d.strategyId), checklist = asked(strategy?.checklist ?? [], d.answers), auto = w.mode === "auto";
  const number = (k: NumberField, label: string, more: object = {}) => <Field label={label} inputMode="decimal" value={d[k]} onChange={(e) => set({ [k]: e.target.value })} {...more} />;
  const cancel = () => { if (!f.dirty || confirm("Leave without saving your changes?")) { setUnsaved(false); go(base ? `/trade/${id}` : "/"); } };
  return (
    <Screen tab="" editor left={<button className="tbtn" onClick={cancel}>Cancel</button>} title={base ? "Edit trade" : "New trade"} right={<button className="tbtn strong" disabled={f.busy} onClick={f.submit}>{f.busy ? "Saving" : "Save"}</button>}
      below={f.error && <div className="err" role="alert">{f.error}</div>}>
      <div className="group first">
        <Field label="Date" type="date" value={d.date} onChange={(e) => set({ date: e.target.value })} /><Field label="Entry time" type="time" value={d.time} onChange={(e) => set({ time: e.target.value })} /><Field label="Exit time" type="time" value={d.exitTime} onChange={(e) => set({ exitTime: e.target.value })} />
      </div>
      <div className="group next">
        <Stack label="Account"><Chips options={offered(c.accounts, d.accountId).map((a) => [a.id, a.name])} value={d.accountId} onChange={(v) => set({ accountId: v! })}><AddChip list="accounts" one="an account" onAdd={(v) => set({ accountId: v })} /></Chips></Stack>
        <Stack label="Symbol"><Chips options={[...offered(c.symbols, "").map((s): [string, string] => [s.id, s.name]), [OTHER, "Other"]]} value={d.symbolId} onChange={(v) => set({ symbolId: v! })}><AddChip list="symbols" one="a symbol" onAdd={(v) => set({ symbolId: v })} /></Chips>
          {d.symbolId === OTHER && <input className="box" aria-label="Symbol" placeholder="Symbol" value={d.symbolOther} onChange={(e) => set({ symbolOther: e.target.value })} />}</Stack>
        <Stack label="Strategy" note={!offered(c.strategies, "").length && "Press + to add your first strategy. Its checklist is set up in Settings."}><Chips options={[...offered(c.strategies, d.strategyId).map((s): [string, string] => [s.id, s.name]), [OTHER, "Other"]]} value={d.strategyId} optional onChange={(v) => set({ strategyId: v ?? "" })}><AddChip list="strategies" one="a strategy" onAdd={(v) => set({ strategyId: v })} /></Chips>
          {d.strategyId === OTHER && <input className="box" aria-label="Strategy name" placeholder="Strategy name" value={d.strategyOther} onChange={(e) => set({ strategyOther: e.target.value })} />}</Stack>
      </div>
      <Heading>Plan</Heading>
      <div className="group">
        {number("risk", "Risk ($)")}{number("contracts", "Contracts")}{number("entry", "Entry")}{number("stop", "Stop loss")}{number("target", "Take profit")}
        {d.rrTyped ? number("rr", "R:R") : <Field label="R:R" readOnly value={w.auto ? w.auto.toFixed(2) : ""} />}
        <Switch label="Type the R:R myself" checked={d.rrTyped} onChange={(on) => set({ rrTyped: on, rr: on && !d.rr && w.auto ? w.auto.toFixed(2) : d.rr })} />
      </div>
      {!d.rrTyped && w.rrNote && <p className="gf">{w.auto ? `R:R is worked out from the prices (${w.rrNote}).` : `R:R: ${w.rrNote}.`}</p>}
      <Heading>Result</Heading>
      <div className="group">
        <Switch label="Took partials" note="Closed the trade in parts" checked={d.partials} onChange={(on) => set({ partials: on, parts: on && !d.parts.length ? [noPart()] : d.parts })} />
        {d.partials ? <Parts f={f} /> : <>
          <Stack label="How did it end?"><Chips<Ending> options={ENDINGS} value={d.ending || null} optional onChange={(v) => set({ ending: v ?? "" })} /></Stack>
          {number("exit", "Exit price")}
          {d.ending && <Switch label="Type the P/L myself" checked={d.override} onChange={(on) => set({ override: on })} note={w.byEnding == null ? `To work it out, add ${w.missing}.` : `Worked out ${money(w.byEnding)}${w.n.risk ? ` ${fmtR(w.byEnding / w.n.risk)}` : ""}`} />}
          <Stack label="Result"><Chips<Result> options={RESULTS} value={w.result} disabled={auto} onChange={(v) => set({ result: v })} /></Stack>
          {auto ? <Field label="P/L ($)" readOnly value={w.pnl == null ? "" : Math.abs(w.pnl).toFixed(2)} /> : number("amount", "P/L ($)", { disabled: d.result === "breakeven", value: d.result === "breakeven" ? "" : d.amount })}
        </>}
      </div>
      <Heading>Review</Heading>
      <div className="group">
        <div className="row"><span className="k">Quality</span><span className="val" style={{ display: "flex", alignItems: "center", gap: 8 }}><Stars value={d.rating} onChange={(rating) => set({ rating })} /><span className="quiet" style={{ minWidth: 26 }}>{d.rating}</span></span></div>
        {asked(c.questions, d.answers).map((q) => <Answer key={q.id} q={q} f={f} />)}
        <Switch label="Reduced risk" checked={d.reduced} onChange={(reduced) => set({ reduced })} />
        <div className="row"><span className="grow">Rules followed</span><Chips optional options={[["yes", "Yes"], ["no", "No"]]} value={d.rules == null ? null : d.rules ? "yes" : "no"} onChange={(v) => set({ rules: v == null ? null : v === "yes" })} /></div>
        <Switch label="Flag for review" checked={d.review} onChange={(review) => set({ review })} />
      </div>
      {checklist.length > 0 && <><Heading>{strategy!.name} checklist</Heading><div className="group">{checklist.map((q) => <Answer key={q.id} q={q} f={f} />)}</div></>}
      {byCategory(offered(c.tags, d.tagIds)).map(([cat, groups]) => <div key={cat}><Heading>{cat}</Heading><div className="group">{groups.map(([g, tags]) => (
        <div key={g} className="row stack">{g && <span className="k">{g}</span>}<div className="chips">{tags.map((t) => { const on = d.tagIds.includes(t.id); return <button type="button" key={t.id} className="chip" aria-pressed={on} onClick={() => set({ tagIds: on ? d.tagIds.filter((x) => x !== t.id) : [...d.tagIds, t.id] })}>{t.name}</button>; })}</div></div>
      ))}</div></div>)}
      <Heading>Notes</Heading>
      <div className="group"><textarea aria-label="Notes" placeholder="What happened, and why" value={d.notes} onChange={(e) => set({ notes: e.target.value })} /><div className="row"><input className="left" aria-label="Other" placeholder="Other" value={d.other} onChange={(e) => set({ other: e.target.value })} /></div></div>
      <Heading>Screenshots</Heading>
      <ShotEditor images={d.images} onChange={(images) => set({ images })} timeframes={c.timeframes} />
      <ErrorBox text={f.error} />
      <div className="btns"><button className="btn primary" disabled={f.busy} onClick={f.submit}>Save trade</button></div>
    </Screen>
  );
}
