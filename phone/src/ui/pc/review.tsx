// The Review tab on a computer: Gallery, Calendar and Missed Reads.
import { useState, type ReactNode } from "react";
import { fmtR, many, money } from "../../core/text";
import { dayWords, DAY, fmtTime, fromIso, isoDay, momentWords } from "../../core/time";
import { inR, MISSED, missedR, nameOf, PARTIAL_SHARE, qualityWords, RESULTS, rrOf, sessionOf, sideWord, starsText, strategyOf, summarise } from "../../data/calc";
import { OTHER } from "../../data/draft";
import { missedNumbers, missedRows, periodStart, rText } from "../../data/stats";
import { current, save } from "../../data/store";
import type { MissedOutcome, Side, Trade } from "../../data/types";
import { offered } from "../form";
import { Frame } from "../frame";
import { Back, Chips, Down, ErrorBox, Flag, go, Next, useTask } from "../kit";
import { useMissedForm } from "../missed";
import { monthWords, setView, stepMonth, today, useView } from "../months";
import { Picture, Viewer } from "../pictures";
import { toneOf } from "../trades";
import { Box, ChartLink, Clearable, ShotBox, signed, Tick, weekday } from "./journal";

export const Pick = ({ label, value, set, options }: { label: string; value: string; set: (v: string) => void; options: [string, string][] }) => <select className="field" aria-label={label} value={value} onChange={(e) => set(e.target.value)}>{options.map(([v, l]) => <option key={v} value={v}>{l}</option>)}</select>;
const VIEWS = [["gallery", "Gallery"], ["calendar", "Calendar"], ["missed", "Missed Reads"]] as const;
let chosen = "";                                       // the account, for Gallery and Calendar

function Review({ on, children }: { on: (typeof VIEWS)[number][0]; children: (trades: Trade[]) => ReactNode }) {
  const { trades, config: c } = current(), [account, setAccount] = useState(chosen), known = c.accounts.some((a) => a.id === account) ? account : "";
  return (
    <Frame tab={on}><div className="scroll"><div className="sub">
      <nav aria-label="Review">{VIEWS.map(([to, l]) => <a key={to} href={`#/${to}`} aria-current={on === to ? "page" : undefined}>{l}</a>)}</nav>
      {on !== "missed" && <label className="cap">Account<Pick label="Account" value={known} set={(v) => { chosen = v; setAccount(v); }} options={[["", "All accounts"], ...c.accounts.map((a): [string, string] => [a.id, a.name])]} /></label>}
    </div>{children(known ? trades.filter((t) => t.accountId === known) : trades)}</div></Frame>
  );
}

// ---- gallery ------------------------------------------------------------------------------------------------------------

function Card({ t }: { t: Trade }) {
  const c = current().config, [at, setAt] = useState(0), [view, setView_] = useState(false), task = useTask(), shown = t.images[Math.min(at, t.images.length - 1)], r = inR(t), rr = rrOf(t), tags = c.tags.filter((g) => t.tagIds.includes(g.id)), strategy = strategyOf(c, t);
  return (
    <article className="gc panel">
      {t.images.length > 0 && <div className="tfs">{t.images.map((im, i) => <button key={im.id} className="chip tag" aria-pressed={im === shown} onClick={() => setAt(i)}>{im.timeframe || `Picture ${i + 1}`}</button>)}</div>}
      <div className="shot">{shown ? <Picture key={shown.id} id={shown.id} alt={shown.timeframe} onClick={() => setView_(true)} /> : <span className="cap">No screenshot</span>}</div>
      <div className="line"><b>{nameOf(c.symbols, t.symbolId)}</b><span className="cap">{weekday(t.date)} {momentWords(t.date, "")}{t.time && ` · ${fmtTime(t.time)}`}</span><span className={`pl ${t.result}`}>{RESULTS.find(([k]) => k === t.result)![1].toUpperCase()}</span><span className={`pl ${t.result}`}>{signed(t)}</span></div>
      <p className="cap one"><span className="gq">{starsText(t.rating)}</span> {t.rating > 0 && `${qualityWords(t.rating)} · `}{[nameOf(c.accounts, t.accountId), r != null && fmtR(r), rr && `${rr.toFixed(2)}R planned`, sessionOf(t, c.zone)].filter(Boolean).join(" · ")}</p>
      {(t.review || strategy || tags.length > 0) && <div className="chips">{t.review && <span className="tagx warn line1"><Flag on /> Needs review</span>}{strategy && <span className="tagx strong">{strategy}</span>}{tags.map((g) => <span key={g.id} className={g.mistake ? "tagx warn" : "tagx"}>{g.name}</span>)}</div>}
      {(t.notes || t.other) && <p className="words">{[t.notes, t.other].filter(Boolean).join("\n")}</p>}
      <div className="links"><a className="link" href={`#/trade/${t.id}`}>Open entry →</a><ChartLink className="link" t={t}>View on chart ↗</ChartLink>
        {t.review && <button className="link" disabled={task.busy} onClick={() => task.run(() => save({ put: [{ ...t, review: false, updated: new Date().toISOString() }], base: t }))}>Mark as reviewed ✓</button>}</div>
      <ErrorBox text={task.error} />
      {view && shown && <Viewer images={t.images} start={t.images.indexOf(shown)} onClose={(i) => { setView_(false); setAt(i); }} />}
    </article>
  );
}

const ALL = { review: false, shots: true, result: "", strategy: "", symbol: "", tag: "", year: "" };
let kept = ALL;
export function GalleryPc() {
  const c = current().config, [f, setF] = useState(kept), [big, setBig] = useState(false), set = (v: Partial<typeof ALL>) => { kept = { ...f, ...v }; setF(kept); };
  return <Review on="gallery">{(trades) => {
    const list = trades.filter((t) => (f.review ? t.review : !f.shots || t.images.length > 0) && (!f.result || t.result === f.result) && (!f.strategy || strategyOf(c, t) === f.strategy) && (!f.symbol || t.symbolId === f.symbol) && (!f.tag || t.tagIds.includes(f.tag)) && (!f.year || t.date.startsWith(f.year)));
    const s = summarise(list), review = trades.filter((t) => t.review).length, names = [...new Set(trades.map((t) => strategyOf(c, t)).filter(Boolean))];
    return <>
      <div className="top"><div><h1>Gallery <button className="chip tag" aria-pressed={big} title="One trade at a time, large" onClick={() => setBig(!big)}>Isolate</button></h1>
        <p className="cap">{list.length} of {many(trades.length, "trade")} · {many(s.wins, "win")} · {many(s.losses, "loss", "losses")} · {money(s.total)}{review > 0 && ` · ${review} need${review === 1 ? "s" : ""} review`}</p></div>
        <div className="filters"><div className="ticks"><Tick label="Needs review only" on={f.review} set={(v) => set({ review: v })} /><Tick label="Only with screenshots" on={f.shots} set={(v) => set({ shots: v })} /></div>
          <Pick label="Result" value={f.result} set={(v) => set({ result: v })} options={[["", "Wins & losses"], ["win", "Wins"], ["loss", "Losses"], ["breakeven", "Breakeven"]]} />
          <Pick label="Strategy" value={f.strategy} set={(v) => set({ strategy: v })} options={[["", "All strategies"], ...names.map((n): [string, string] => [n, n])]} />
          <Pick label="Symbol" value={f.symbol} set={(v) => set({ symbol: v })} options={[["", "All symbols"], ...c.symbols.filter((x) => trades.some((t) => t.symbolId === x.id)).map((x): [string, string] => [x.id, x.name])]} />
          <Pick label="Tag" value={f.tag} set={(v) => set({ tag: v })} options={[["", "Any tag"], ...c.tags.map((g): [string, string] => [g.id, g.name])]} />
          <Pick label="Year" value={f.year} set={(v) => set({ year: v })} options={[["", "All years"], ...[...new Set(trades.map((t) => t.date.slice(0, 4)))].map((y): [string, string] => [y, y])]} /></div></div>
      {!list.length && <p className="nothing">{!trades.length ? "No trades yet. They show here once you log some." : f.shots && !f.review && !trades.some((t) => t.images.length) ? "No trade has a screenshot yet. Untick “Only with screenshots” to see them all." : "No trades match these filters."}</p>}
      <div className={big ? "gallery big" : "gallery"}>{list.map((t) => <Card key={t.id} t={t} />)}</div>
    </>;
  }}</Review>;
}

// ---- calendar -----------------------------------------------------------------------------------------------------------

function Day({ day, trades, out }: { day: string; trades: Trade[]; out: boolean }) {
  const c = current().config, s = summarise(trades), [open, setOpen] = useState(false), known = s.count > s.unknown;
  return (
    <div className={`day ${out ? "out" : trades.length ? toneOf(s.total) : ""}${day === today() ? " today" : ""}`} onBlur={(e) => { if (!e.currentTarget.contains(e.relatedTarget)) setOpen(false); }} onKeyDown={(e) => { if (e.key === "Escape") setOpen(false); }}>
      <div><b>{+day.slice(8)}</b>{trades.length > 0 && <button aria-expanded={open} aria-label={`Trades on ${dayWords(day)}`} onClick={() => setOpen(!open)}><Down /></button>}</div>
      {trades.length > 0 && <><strong className={toneOf(s.total)}>{known ? money(s.total, true) : "P/L not set"}</strong><span className="cap">{many(s.count, "trade")}</span></>}
      {open && <div className="pop">{trades.map((t) => <a key={t.id} href={`#/trade/${t.id}`}><span>{t.time && `${fmtTime(t.time)} · `}{nameOf(c.symbols, t.symbolId)}</span><span className={`pl ${t.result}`}>{signed(t)}</span></a>)}</div>}
    </div>
  );
}

export function CalendarPc() {
  const { month } = useView(), [name, year] = monthWords(month), first = fromIso(periodStart("week", `${month}-01`))!, last = fromIso(`${stepMonth(month, 1)}-01`)!, days = Array.from({ length: Math.ceil((last - first) / DAY / 7) * 7 }, (_, i) => isoDay(first + i * DAY));
  return <Review on="calendar">{(trades) => {
    const on = trades.filter((t) => t.date.startsWith(month)), s = summarise(on), totals = [...new Set(on.map((t) => t.date))].map((d) => summarise(on.filter((t) => t.date === d)).total);
    return <>
      <div className="top"><div><h1>{name} {year}</h1><p className="cap">{many(s.count, "trade")} · {many(totals.length, "trading day")} · {totals.filter((x) => x > 0).length} green / {totals.filter((x) => x < 0).length} red · {money(s.total)}</p></div>
        <div className="acts"><button className="btn" onClick={() => setView({ month: today().slice(0, 7) })}>Today</button><button className="btn sq" aria-label="Previous month" onClick={() => setView({ month: stepMonth(month, -1) })}><Back /></button><button className="btn sq" aria-label="Next month" onClick={() => setView({ month: stepMonth(month, 1) })}><Next /></button></div></div>
      <div className="days">{["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"].map((d) => <span key={d} className="cap">{d}</span>)}{days.map((d) => <Day key={d} day={d} trades={trades.filter((t) => t.date === d)} out={!d.startsWith(month)} />)}</div>
    </>;
  }}</Review>;
}

// ---- missed reads -------------------------------------------------------------------------------------------------------

export function MissedPc({ id }: { id: string }) {
  const { missed, config: c } = current(), s = missedNumbers(missed), pct = (v: number | null, d = 0) => (v == null ? "–" : `${(v * 100).toFixed(d)}%`);
  return <Review on="missed">{() => <>
    <div className="top"><div><h1>Missed reads</h1><p className="cap">{missed.length} logged · {s.waiting} waiting for an outcome · hypothetical only, never part of your trade stats</p></div><a className="btn primary" href="#/missed/new">+&ensp;New missed read</a></div>
    <div className="mstats">
      <section className="card panel"><h3>Missed reads by outcome · {missed.length}</h3><table className="plain"><thead><tr><th /><th>Reads</th><th>Win rate</th><th>Avg R</th></tr></thead><tbody>{missedRows(missed).map((x) => <tr key={x.label}><th>{x.label}</th><td>{x.count}</td><td>{pct(x.winRate)}</td><td>{x.avgR == null ? "–" : rText(x.avgR)}</td></tr>)}</tbody></table></section>
      <section className="card panel"><h3>Hypothetical win rate</h3><strong className={s.winRate == null ? "" : s.winRate >= 0.5 ? "win" : "loss"}>{pct(s.winRate, 1)}</strong><p className="cap">Reads above 0R ÷ reads above or below 0R · {s.decided} counted</p></section>
      <section className="card panel"><h3>Hypothetical average R</h3><strong className={toneOf(s.avgR ?? 0)}>{rText(s.avgR)}</strong><p className="cap">Over {many(s.withR, "read")} with an outcome</p></section>
    </div>
    <div className="journal flow"><aside aria-label="Missed reads"><div className="panel list">{missed.map((m) => { const r = missedR(m); return (
      <a key={m.id} className="item" href={`#/missed/${m.id}`} aria-current={m.id === id ? "true" : undefined}><span className="grow"><b>{weekday(m.date)} {momentWords(m.date, "").replace(/ \d{4}$/, "")}{m.time && ` · ${fmtTime(m.time)}`} · {nameOf(c.symbols, m.symbolId)}</b>
        <small>{[nameOf(c.strategies, m.strategyId), sideWord(m.direction), MISSED.find(([k]) => k === m.outcome)?.[1] ?? "Outcome not set"].filter(Boolean).map((x) => <span key={x}>{x}</span>)}</small></span><span className={`pl ${toneOf(r ?? 0)}`}>{r == null ? "–" : rText(r)}</span></a>); })}
      {!missed.length && <p className="cap none">No missed reads yet. Log a setup you read but didn’t take.</p>}</div></aside>
      <MissedEditor key={id || "new"} id={id} /></div>
  </>}</Review>;
}

function MissedEditor({ id }: { id: string }) {
  const f = useMissedForm(id, (m) => go(m ? `/missed/${m.id}` : "/missed")), { d, set, base } = f, c = current().config;
  const text = (k: "entry" | "stop" | "target" | "partial" | "share", label: string, placeholder = label) => <Box label={label}><input className="field" inputMode="decimal" aria-label={label} placeholder={placeholder} value={d[k]} onChange={(e) => set({ [k]: e.target.value })} /></Box>;
  if (id && !base) return <section className="edit"><h1>Not found</h1><p className="cap">This missed read isn’t in your journal any more.</p></section>;
  return (
    <section className="edit" aria-label="Missed read">
      <div className="top"><div><h1>{base ? `${nameOf(c.symbols, base.symbolId)} · ${dayWords(base.date)}` : "New missed read"}</h1><p className="cap">{f.dirty && base ? "Unsaved changes" : "A setup you read but didn’t take, never counted in your trade stats"}</p></div>
        <div className="acts"><button className="btn danger" disabled={!base || f.busy} onClick={f.remove}>Delete</button><button className="btn primary" disabled={f.busy} onClick={f.submit}>Save missed read</button></div></div>
      <ErrorBox text={f.error} />
      <div className="panel form">
        <div className="sec"><h3>The read</h3><div className="grid">
          <Box label="Instrument" span={4}><Chips options={[...offered(c.symbols, "").map((s): [string, string] => [s.id, s.name]), [OTHER, "Other"]]} value={d.symbolId} onChange={(v) => set({ symbolId: v! })}>{d.symbolId === OTHER && <input className="field addbox" aria-label="Symbol" placeholder="Symbol" value={d.symbolOther} onChange={(e) => set({ symbolOther: e.target.value })} />}</Chips></Box>
          <Box label="Date"><input className="field" type="date" aria-label="Date" value={d.date} onChange={(e) => set({ date: e.target.value })} /></Box><Box label="Time"><input className="field" type="time" aria-label="Time" value={d.time} onChange={(e) => set({ time: e.target.value })} /></Box>
          <Box label="Direction" span={2}><Chips<Side> optional options={[["long", "Long"], ["short", "Short"]]} value={f.side || null} onChange={(v) => set({ direction: v ?? "" })} /></Box>
          <Box label="Setup" span={4}>{offered(c.strategies, d.strategyId).length ? <Chips optional options={offered(c.strategies, d.strategyId).map((s) => [s.id, s.name])} value={d.strategyId} onChange={(v) => set({ strategyId: v ?? "" })} /> : <p className="cap">Your strategies show here. <a className="link" href="#/settings/strategies/new">Add one</a></p>}</Box>
          {text("entry", "Planned entry")}{text("stop", "Planned stop loss")}{text("target", "Planned take profit")}<Box label="Planned risk : reward"><div className="field out">{f.rr ? f.rr.toFixed(2) : <i>–</i>}</div></Box>
          {text("partial", "Planned partial TP", "Optional")}{text("share", "% closed at the partial", String(PARTIAL_SHARE))}
        </div></div>
        <div className="sec"><h3>Screenshots</h3><ShotBox images={d.images} set={(images) => set({ images })} /></div>
        <div className="sec"><h3>Outcome</h3><Clearable shown={!!d.outcome} clear={() => set({ outcome: "" })}><Chips<MissedOutcome> options={MISSED} value={d.outcome || null} onChange={(v) => set({ outcome: v ?? "" })} /></Clearable>
          <p className="cap">{f.r != null ? `Would have made ${rText(f.r)}` : d.outcome ? "Add the prices to work out the R." : "Set this once you know what price did."}</p></div>
        <div className="sec"><h3>Notes</h3><textarea className="field" aria-label="Notes" value={d.notes} onChange={(e) => set({ notes: e.target.value })} /></div>
      </div>
    </section>
  );
}
