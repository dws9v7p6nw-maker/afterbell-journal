// The Gallery on a phone: every trade as a picture card, one trade with its pictures large, and the filters.
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { fmtNum, fmtR, many, money, plain } from "../core/text";
import { DAY, fmtTime, fromIso, isoDay, momentWords } from "../core/time";
import { endingName, heldFor, inR, nameOf, qualityWords, rrOf, sideWord, starsText, strategyOf, summarise } from "../data/calc";
import { current, save } from "../data/store";
import type { Result, Trade } from "../data/types";
import { BackTo, Empty, ErrorBox, Filter, Flag, Grid, Heading, Next, OneRow, Pnl, Screen, Switch, useTask, Value } from "./kit";
import { today } from "./months";
import { Picture, Viewer } from "./pictures";
import { Missing, toneOf } from "./trades";

interface Filters { symbol: string; result: Result | ""; strategy: string; account: string; tags: string[]; flagged: boolean; shots: boolean; date: "all" | "7d" | "month" | "custom"; from: string; to: string; oldest: boolean }
const FRESH: Filters = { symbol: "", result: "", strategy: "", account: "", tags: [], flagged: false, shots: false, date: "all", from: "", to: "", oldest: false };
let filters = FRESH, place = 0;                        // as they were left, until the page is closed
const COLS = "journal-gallery-two";
const twoKept = () => { try { return localStorage.getItem(COLS) === "1"; } catch { return false; } };
const shortDay = (d: string) => momentWords(d, "").replace(` ${today().slice(0, 4)}`, "");

function apply(trades: Trade[], f: Filters): Trade[] {
  const c = current().config, from = f.date === "7d" ? isoDay(fromIso(today())! - 6 * DAY) : f.date === "month" ? `${today().slice(0, 7)}-01` : f.date === "custom" ? f.from : "", to = f.date === "custom" ? f.to : "";
  const list = trades.filter((t) => (f.flagged ? t.review : !f.shots || t.images.length > 0) && (!f.symbol || t.symbolId === f.symbol) && (!f.result || t.result === f.result) && (!f.strategy || strategyOf(c, t) === f.strategy) && (!f.account || t.accountId === f.account)
    && f.tags.every((g) => t.tagIds.includes(g)) && (!from || t.date >= from) && (!to || t.date <= to));
  return f.oldest ? list.reverse() : list;
}
function describe(f: Filters): string {
  const c = current().config;
  return [nameOf(c.symbols, f.symbol), f.result && { win: "Wins", loss: "Losses", breakeven: "Breakeven" }[f.result], f.strategy, nameOf(c.accounts, f.account), ...f.tags.map((g) => nameOf(c.tags, g)), f.flagged && "Flagged", f.shots && !f.flagged && "With screenshots",
    f.date === "7d" && "Last 7 days", f.date === "month" && "This month", f.date === "custom" && (f.from || f.to) && `${f.from ? shortDay(f.from) : "Start"} to ${f.to ? shortDay(f.to) : "today"}`, f.oldest && "Oldest first"].filter(Boolean).join(", ");
}

/** A row of pictures to swipe through, and which one is showing. */
function useStrip(start = 0) {
  const [at, setAt] = useState(start), strip = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => { if (strip.current) strip.current.scrollLeft = start * strip.current.clientWidth; }, []);
  return { at, strip, onScroll: () => { const s = strip.current; if (s?.clientWidth) setAt(Math.round(s.scrollLeft / s.clientWidth)); }, show: (i: number) => { strip.current?.scrollTo({ left: i * strip.current.clientWidth, behavior: "smooth" }); setAt(i); } };
}

function Card({ t }: { t: Trade }) {
  const c = current().config, s = useStrip(), r = inR(t), strategy = strategyOf(c, t), tf = t.images[s.at]?.timeframe, open = () => { place = scrollY; location.hash = `/gallery/${t.id}/${s.at}`; };
  return (
    <div className="gcard" role="link" tabIndex={0} onClick={open} onKeyDown={(e) => { if (e.key === "Enter") open(); }} aria-label={`${nameOf(c.symbols, t.symbolId)}, ${shortDay(t.date)}`}>
      <div className="gpager">
        <div className="gstrip" ref={s.strip} onScroll={s.onScroll}>{t.images.length ? t.images.map((im) => <Picture key={im.id} id={im.id} alt={im.timeframe} />) : <div className="gnone">No screenshot</div>}</div>
        {tf && <span className="gtf">{tf}</span>}
        {t.images.length > 1 && <span className="gdots">{t.images.map((im, i) => <button key={im.id} className={i === s.at ? "on" : ""} aria-label={`Show ${im.timeframe || `picture ${i + 1}`}`} onClick={(e) => { e.stopPropagation(); s.show(i); }} />)}</span>}
      </div>
      <div className="gl1"><span className="gs">{nameOf(c.symbols, t.symbolId)}<span> {sideWord(t.direction)}</span></span><Pnl t={t} /></div>
      <div className="gl2"><span>{shortDay(t.date)}{t.time && ` · ${fmtTime(t.time)}`}</span>{r != null && <span>{fmtR(r)}</span>}</div>
      <div className="gl3"><span className="gl3t">{t.rating > 0 && <><span className="gq">{starsText(t.rating)}</span> {qualityWords(t.rating)}</>}{strategy && `${t.rating ? " · " : ""}${strategy}`}</span>{t.review && <span className="gfl" aria-label="Flagged for review"><Flag on /></span>}</div>
    </div>
  );
}

export function GalleryTrade({ id, start }: { id: string; start: number }) {
  const { trades, config: c } = current(), t = trades.find((x) => x.id === id), s = useStrip(start), [view, setView] = useState<number | null>(null), task = useTask();
  if (!t) return <Missing tab="gallery" to="gallery" up="Gallery" />;
  const r = inR(t), rr = rrOf(t), held = heldFor(t), num = (v: number | null) => (v == null ? "–" : fmtNum(v)), tags = c.tags.filter((g) => t.tagIds.includes(g.id));
  const flag = () => void task.run(() => save({ put: [{ ...t, review: !t.review, updated: new Date().toISOString() }], base: t }));
  return (
    <Screen tab="gallery" left={<BackTo to="gallery">Gallery</BackTo>} title={nameOf(c.symbols, t.symbolId)} right={<><button className="ibtn" disabled={task.busy} aria-pressed={t.review} aria-label={t.review ? "Clear the review flag" : "Flag for review"} onClick={flag}><Flag on={t.review} /></button><a className="tbtn" href={`#/trade/${id}/edit`}>Edit</a></>}>
      <div className="gbig"><div className="gstrip" ref={s.strip} onScroll={s.onScroll}>{t.images.length ? t.images.map((im, i) => <Picture key={im.id} id={im.id} alt={im.timeframe} onClick={() => setView(i)} />) : <div className="gnone">No screenshot</div>}</div></div>
      {t.images.length > 0 && <div className="gtfs">{t.images.map((im, i) => <button key={im.id} className={i === s.at ? "on" : ""} onClick={() => s.show(i)}>{im.timeframe || `Picture ${i + 1}`}</button>)}<span className="hint">Tap to zoom</span></div>}
      <div className="sum" style={{ marginTop: 14 }}><b className={t.result}>{t.pnl == null ? "P/L not set" : t.result === "breakeven" ? "Breakeven" : plain(t.pnl)}</b>{r != null && <span>{fmtR(r)}</span>}<span>{sideWord(t.direction)}</span><span>{momentWords(t.date, "")}</span>{t.time && <span>{[t.time, t.exitTime].filter(Boolean).map(fmtTime).join(" to ")}</span>}</div>
      <ErrorBox text={task.error} />
      <Heading>Setup</Heading>
      <div className="group"><Value k="Quality">{t.rating ? <><span className="gq">{starsText(t.rating)}</span> {qualityWords(t.rating)}</> : "–"}</Value><Value k="Strategy">{strategyOf(c, t) || "–"}</Value><Value k="Account">{nameOf(c.accounts, t.accountId)}</Value>{held && <Value k="Held for">{held}</Value>}<Value k="Planned R:R">{rr ? rr.toFixed(2) : "–"}</Value></div>
      <Heading>Prices</Heading>
      <div className="group"><Value k="Entry">{num(t.entry)}</Value><Value k="Stop loss">{num(t.stop)}</Value><Value k="Take profit">{num(t.target)}</Value><Value k="Exit">{num(t.exit)}<span className="quiet gsmall"> {endingName(t.ending)}</span></Value><Value k="Risk">{t.risk == null ? "–" : money(t.risk)}</Value>{t.contracts != null && <Value k="Contracts">{num(t.contracts)}</Value>}</div>
      <Heading>Tags</Heading>
      {tags.length ? <div className="chips inset">{tags.map((g) => <span key={g.id} className="tagx">{g.name}{g.mistake ? " (mistake)" : ""}</span>)}</div> : <div className="group"><div className="row"><span className="k">No tags</span></div></div>}
      <Heading>Review notes</Heading>
      <div className="group"><div className="prose">{[t.notes, t.other].filter(Boolean).join("\n\n") || <span className="quiet">No review notes yet.</span>}</div></div>
      <Heading>Review</Heading>
      <div className="group"><Switch label="Needs review" checked={t.review} disabled={task.busy} onChange={flag} /><a className="row" href={`#/trade/${id}`}><span className="grow">Open in Trades</span><span className="chev"><Next /></span></a></div>
      {view != null && <Viewer images={t.images} start={view} onClose={(i) => { setView(null); s.show(i); }} />}
    </Screen>
  );
}

function Sheet({ value: f, onChange, onClose, count }: { value: Filters; onChange: (f: Filters) => void; onClose: () => void; count: number }) {
  const { trades, config: c } = current(), set = (v: Partial<Filters>) => onChange({ ...f, ...v }), done = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    const root = document.documentElement, was = root.style.overflow, key = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    root.style.overflow = "hidden"; done.current?.focus(); addEventListener("keydown", key);
    return () => { root.style.overflow = was; removeEventListener("keydown", key); };
  }, []);
  const chip = (on: boolean, label: string, click: () => void, key = label) => <button key={key} className="chip" aria-pressed={on} onClick={click}>{label}</button>;
  const pick = (title: string, field: "symbol" | "strategy" | "account" | "result", options: [string, string][]) => options.length > 0 && <><Heading>{title}</Heading><div className="chips inset">{chip(!f[field], "All", () => set({ [field]: "" }))}{options.map(([v, l]) => chip(f[field] === v, l, () => set({ [field]: f[field] === v ? "" : v }), v))}</div></>;
  const used = (k: "symbolId" | "accountId") => { const n = new Map<string, number>(); for (const t of trades) n.set(t[k], (n.get(t[k]) ?? 0) + 1); return [...n.keys()].sort((a, b) => n.get(b)! - n.get(a)!); };
  const accounts = used("accountId"), tags = c.tags.filter((g) => trades.some((t) => t.tagIds.includes(g.id)));
  return createPortal(<>
    <div className="gdim" onClick={onClose} />
    <div className="gsheet" role="dialog" aria-modal="true" aria-label="Filters">
      <div className="ggrab" /><div className="gsh"><button className="tbtn quiet" style={{ justifySelf: "start" }} onClick={() => onChange(FRESH)}>Reset</button><h1>Filters</h1><button className="tbtn strong" ref={done} onClick={onClose}>Done</button></div>
      <div className="gsbody">
        {pick("Symbol", "symbol", used("symbolId").map((id) => [id, nameOf(c.symbols, id)]))}
        {pick("Result", "result", [["win", "Wins"], ["loss", "Losses"], ["breakeven", "Breakeven"]])}
        {pick("Strategy", "strategy", [...new Set(trades.map((t) => strategyOf(c, t)).filter(Boolean))].map((s) => [s, s]))}
        {accounts.length > 1 && pick("Account", "account", accounts.map((id) => [id, nameOf(c.accounts, id)]))}
        {tags.length > 0 && <><Heading>Tags</Heading><div className="chips inset">{tags.map((g) => chip(f.tags.includes(g.id), g.name, () => set({ tags: f.tags.includes(g.id) ? f.tags.filter((x) => x !== g.id) : [...f.tags, g.id] }), g.id))}</div></>}
        <Heading>Date</Heading>
        <div className="chips inset">{([["all", "All time"], ["7d", "Last 7 days"], ["month", "This month"], ["custom", "Pick dates"]] as const).map(([v, l]) => chip(f.date === v, l, () => set({ date: v })))}</div>
        {f.date === "custom" && <div className="group gdates"><label className="row"><span className="k">From</span><input type="date" value={f.from} onChange={(e) => set({ from: e.target.value })} /></label><label className="row"><span className="k">To</span><input type="date" value={f.to} onChange={(e) => set({ to: e.target.value })} /></label></div>}
        <Heading>Show</Heading>
        <div className="group"><Switch label="Flagged for review only" checked={f.flagged} onChange={(flagged) => set({ flagged })} /><Switch label="Only trades with screenshots" checked={f.shots} disabled={f.flagged} onChange={(shots) => set({ shots })} /></div>
        <Heading>Order</Heading>
        <div className="chips inset">{chip(!f.oldest, "Newest first", () => set({ oldest: false }))}{chip(f.oldest, "Oldest first", () => set({ oldest: true }))}</div>
      </div>
      <div className="gsfoot"><button className="btn primary block" onClick={onClose}>{count ? `Show ${many(count, "trade")}` : "No trades match"}</button></div>
    </div></>, document.body);
}

export function Gallery() {
  const { trades } = current(), [f, setF] = useState(filters), [two, setTwo] = useState(twoKept), [sheet, setSheet] = useState(false), list = apply(trades, f), active = describe(f), s = summarise(list);
  useLayoutEffect(() => { scrollTo(0, place); place = 0; }, []);
  const change = (v: Filters) => { filters = v; setF(v); };
  const cols = () => { setTwo(!two); try { localStorage.setItem(COLS, two ? "0" : "1"); } catch { /* it still applies until the page is closed */ } };
  return (
    <>
      <Screen tab="gallery" title="Gallery" right={<><button className="ibtn" onClick={cols} aria-label={two ? "One card per row" : "Two cards per row"}>{two ? <OneRow /> : <Grid />}</button><button className="ibtn" onClick={() => setSheet(true)} aria-label={active ? `Filters: ${active}` : "Filters"}><Filter />{active && <span className="gdot" />}</button></>}>
        {list.length > 0 && <div className="sum"><b className={toneOf(s.total)}>{plain(s.total)}</b><span>{many(list.length, "trade")}</span>{s.winRate != null && <span>{s.winRate.toFixed(0)}% win</span>}{s.r != null && <span>{fmtR(s.r)}</span>}</div>}
        {active && <div className="gactive"><span>{active}</span><button onClick={() => change(FRESH)}>Clear</button></div>}
        {!trades.length ? <Empty title="No trades yet.">Add one on the Trades tab.</Empty> : !list.length ? (active === "Flagged" ? <Empty title="Nothing is flagged for review.">You’re all caught up.</Empty> : <Empty title="No trades match these filters.">Tap Clear to see every trade.</Empty>)
          : <div className={`gcards${two ? " two" : ""}`}>{list.map((t) => <Card key={t.id} t={t} />)}</div>}
      </Screen>
      {sheet && <Sheet value={f} onChange={change} onClose={() => setSheet(false)} count={list.length} />}
    </>
  );
}
