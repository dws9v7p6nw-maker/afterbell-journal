// The Journal tab on a computer: the month's trades on the left, the chosen trade's form on the right.
import { useEffect, useRef, useState, type ReactNode } from "react";
import { fmtNum, fmtR, many, money, sentence } from "../../core/text";
import { dayWords, fmtTime, momentWords, MONTHS, zoneName } from "../../core/time";
import { answerOptions, ENDINGS, endingName, exitFacts, heldFor, inR, nameOf, qualityWords, RESULTS, riskShare, rrOf, sessionOf, shortMoney, starsText, strategyOf, summarise } from "../../data/calc";
import { chartUrl, frontContract } from "../../data/chart";
import { noPart, OTHER, type NumberField, type Part } from "../../data/draft";
import { current } from "../../data/store";
import type { Ending, Question, Result, Shot, Trade } from "../../data/types";
import { asked, byCategory, offered, useTradeForm, type Form } from "../form";
import { Frame } from "../frame";
import { AddChip, Chips, ErrorBox, Flag, go, Stars, useTask } from "../kit";
import { monthWords, setView, today, useView } from "../months";
import { addPicture, Picture, Viewer } from "../pictures";
import { Welcome } from "../trades";

export const weekday = (day: string) => dayWords(day).slice(0, 3);
export const signed = (t: Pick<Trade, "pnl">) => (t.pnl == null ? "P/L not set" : money(t.pnl, true));
export const Box = ({ label, end, span, children }: { label: ReactNode; end?: ReactNode; span?: number; children: ReactNode }) => <div className="f" style={span ? { gridColumn: `span ${span}` } : undefined}><div className="lab"><span>{label}</span>{end}</div>{children}</div>;
export const Tick = ({ label, on, set }: { label: string; on: boolean; set: (v: boolean) => void }) => <label className="tick"><input type="checkbox" checked={on} onChange={(e) => set(e.target.checked)} />{label}</label>;
/** A row of choices with an underlined Clear once something is chosen. */
export const Clearable = ({ shown, clear, children }: { shown: boolean; clear: () => void; children: ReactNode }) => <div className="clearable">{children}{shown && <button type="button" className="link" onClick={clear}>Clear</button>}</div>;

function Row({ t, on }: { t: Trade; on: boolean }) {
  const c = current().config, ref = useRef<HTMLAnchorElement>(null);
  useEffect(() => { if (on) ref.current?.scrollIntoView({ block: "nearest" }); }, [on]);
  return (
    <a ref={ref} className="item" href={`#/trade/${t.id}`} aria-current={on ? "true" : undefined}>
      <span className="grow"><b>{t.review && <i className="fl" title="Needs review"><Flag on /></i>}{weekday(t.date)} {+t.date.slice(8)}{t.time && ` · ${fmtTime(t.time)}`} · {nameOf(c.symbols, t.symbolId)}</b>
        <small>{[nameOf(c.accounts, t.accountId), t.check ? "To check" : strategyOf(c, t), starsText(t.rating), ...t.tagIds.map((g) => nameOf(c.tags, g))].filter(Boolean).map((x, i) => <span key={i}>{x}</span>)}</small></span>
      <span className={`pl ${t.result}`}>{signed(t)}</span>
    </a>
  );
}

export function Journal({ id }: { id: string }) {
  const { trades: every } = current(), v = useView(), now = today(), year = v.month.slice(0, 4), s = summarise(v.trades);
  const years = [...new Set([...every.map((t) => t.date.slice(0, 4)), now.slice(0, 4), year])].sort(), open = every.find((t) => t.id === id), month = open?.date.slice(0, 7);
  useEffect(() => { if (month) setView({ month }); }, [id]);
  const list = v.trades, [name] = monthWords(v.month);
  return (
    <Frame tab="">
      <div className="bars">
        <div><div className="years">{years.map((y) => <button key={y} aria-pressed={y === year} onClick={() => setView({ month: every.find((t) => t.date.startsWith(y))?.date.slice(0, 7) ?? `${y}-${now.slice(5, 7)}` })}>{y}</button>)}</div>
          <div className="months">{MONTHS.map((m, i) => { const key = `${year}-${String(i + 1).padStart(2, "0")}`, n = every.filter((t) => t.date.startsWith(key)).length; return <button key={m} aria-pressed={key === v.month} aria-label={`${m}, ${many(n, "trade")}`} onClick={() => setView({ month: key })}>{m.slice(0, 3)}{n > 0 && <span>{n}</span>}</button>; })}</div></div>
        <div className="acts"><a className="btn primary" href="#/new" title="Alt+N">+&ensp;New trade</a></div>
      </div>
      <div className="journal">
        <aside aria-label={`Trades in ${name} ${year}`}>
          <h2>{name} {year}</h2>
          <p className="cap">{many(s.count, "trade")}{s.winRate != null && ` · ${s.winRate.toFixed(0)}% win rate`}{s.count > 0 && ` · ${money(s.total)}`}</p>
          <div className="panel list">{list.map((t) => <Row key={t.id} t={t} on={t.id === id} />)}{!list.length && <p className="cap none">No trades this month. Press “+ New trade” to log one.</p>}</div>
        </aside>
        {id && !open ? <section className="edit"><h1>Not found</h1><p className="cap">This trade isn’t in your journal any more.</p></section> : !every.length && location.hash !== "#/new" ? <section className="edit"><div className="scroll"><div className="page"><Welcome /></div></div></section> : <Editor key={id || "new"} id={id} />}
      </div>
    </Frame>
  );
}

/** Opens the trade's symbol and timeframe on TradingView, in a new tab. */
export const ChartLink = ({ t, className, children }: { t: Parameters<typeof chartUrl>[0]; className: string; children: ReactNode }) =>
  <a className={className} href={chartUrl(t, current().config)} target="_blank" rel="noreferrer">{children}</a>;

function about(t: Trade): ReactNode {
  const c = current().config, r = inR(t), share = riskShare(c, t), rr = rrOf(t), held = heldFor(t);
  return [nameOf(c.accounts, t.accountId), <span key="r" className={`res ${t.result}`}>{`${RESULTS.find(([k]) => k === t.result)![1]} ${signed(t)}${r == null ? "" : ` (${fmtR(r)})`}`}</span>, t.exits.length ? "Partials" : endingName(t.ending), t.risk != null && `risked ${money(t.risk)}${share == null ? "" : ` (${share.toFixed(2)}%)`}`,
    strategyOf(c, t), rr && `${rr.toFixed(2)}R planned`, sessionOf(t, c.zone), held && `held ${held}`, starsText(t.rating)].filter(Boolean).flatMap((x, i) => (i ? [" · ", x] : [x]));
}

function Editor({ id }: { id: string }) {
  const f = useTradeForm(id, (t) => { if (t.id !== id) go(`/trade/${t.id}`); }), { d, set, w, base } = f, { config: c } = current(), [list, setList] = useState(false);
  const symbol = d.symbolId === OTHER ? d.symbolOther.trim().toUpperCase() : nameOf(c.symbols, d.symbolId), strategy = c.strategies.find((s) => s.id === d.strategyId), checklist = asked(strategy?.checklist ?? [], d.answers), front = frontContract(symbol, d.date);
  const account = c.accounts.find((a) => a.id === d.accountId), share = riskShare(c, { accountId: d.accountId, risk: w.n.risk }), auto = w.mode === "auto" || w.mode === "parts";
  const text = (k: NumberField, placeholder: string, more: object = {}) => <input className="field" inputMode="decimal" autoComplete="off" placeholder={placeholder} value={d[k]} onChange={(e) => set({ [k]: e.target.value })} {...more} />;
  const said = w.mode === "parts" ? "" : !d.ending ? "Pick how the trade ended to work out the P/L automatically (optional)." : w.byEnding == null ? `To work out the P/L, add ${w.missing}.` : [`P/L ${money(w.byEnding)}`, w.n.risk ? fmtR(w.byEnding / w.n.risk) : "", w.side].filter(Boolean).join(" · ");
  const submit = useRef(f.submit);
  submit.current = f.submit;
  useEffect(() => {
    const key = (e: KeyboardEvent) => { if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") { e.preventDefault(); void submit.current(); } };
    addEventListener("keydown", key);
    return () => removeEventListener("keydown", key);
  }, []);
  const question = (q: Question) => <Box key={q.id} label={q.name} span={q.kind === "yesno" ? 1 : 2}><Clearable shown={q.id in d.answers} clear={() => f.answer(q, null)}><Chips options={answerOptions(q)} value={q.id in d.answers ? String(d.answers[q.id]) : null} onChange={(v) => f.answer(q, +v!)} /></Clearable></Box>;
  return (
    <section className="edit" aria-label={base ? "Trade" : "New trade"}>
      <div className="top">
        <div><h1>{base ? `${symbol} · ${dayWords(base.date)} ${base.date.slice(0, 4)}` : "New trade"}</h1><p className="cap">{f.dirty ? "Unsaved changes" : base ? about(base) : "Fill in the details and press Save"}</p></div>
        <div className="acts">
          {symbol ? <ChartLink className="btn" t={{ symbolId: c.symbols.find((s) => s.name === symbol)?.id ?? "", contract: d.contract, date: d.date, images: d.images }}>View on chart</ChartLink> : <button className="btn" disabled>View on chart · add symbol first</button>}
          <button className="btn flag" aria-pressed={d.review} disabled={f.busy} onClick={f.flag}><Flag on={d.review} />{d.review ? "Needs review" : "Flag for review"}</button>
          <button className="btn danger" disabled={!base || f.busy} onClick={() => f.remove(() => go("/"))}>Delete</button>
          <button className="btn primary" disabled={f.busy} title="Ctrl+S" onClick={f.submit}>Save trade</button>
        </div>
      </div>
      <ErrorBox text={f.error} />
      {base?.check && <p className="notice">{sentence(base.check)}</p>}
      <div className="panel form">
        <div className="sec"><h3>Trade</h3><div className="grid">
          <Box label="Account" span={3}><Chips options={offered(c.accounts, d.accountId).map((a) => [a.id, a.name])} value={d.accountId} onChange={(v) => set({ accountId: v! })}><AddChip list="accounts" one="an account" onAdd={(v) => set({ accountId: v })} /></Chips></Box>
          <Box label="Checklist"><button type="button" className="btn wide" disabled={!checklist.length} onClick={() => setList(true)}>✓&ensp;Open checklist</button>
            <p className="cap">{!strategy ? "Pick a strategy first." : !checklist.length ? <>No checklist for {strategy.name} yet. <a className="link" href={`#/settings/strategies/${strategy.id}`}>Make one</a></> : `${checklist.filter((q) => q.id in d.answers).length} of ${checklist.length} answered`}</p></Box>
          <Box label="Strategy" span={3}><Chips options={[...offered(c.strategies, d.strategyId).map((s): [string, string] => [s.id, s.name]), [OTHER, "Other"]]} value={d.strategyId} optional onChange={(v) => set({ strategyId: v ?? "" })}><AddChip list="strategies" one="a strategy" onAdd={(v) => set({ strategyId: v })} />
            {d.strategyId === OTHER && <input className="field addbox" aria-label="Strategy name" placeholder="Strategy name" value={d.strategyOther} onChange={(e) => set({ strategyOther: e.target.value })} />}</Chips>
            {!offered(c.strategies, "").length && <p className="cap">Press + to add your first strategy.</p>}</Box>
          <div className="f" />
          <Box label="Symbol" span={3}><Chips options={[...offered(c.symbols, "").map((s): [string, string] => [s.id, s.name]), [OTHER, "Other"]]} value={d.symbolId} onChange={(v) => set({ symbolId: v! })}><AddChip list="symbols" one="a symbol" onAdd={(v) => set({ symbolId: v })} />
            {d.symbolId === OTHER && <input className="field addbox" aria-label="Symbol" placeholder="Symbol" value={d.symbolOther} onChange={(e) => set({ symbolOther: e.target.value })} />}</Chips></Box>
          <Box label="Contract"><input className="field" aria-label="Contract" autoComplete="off" placeholder={front || "e.g. MGCZ2026"} value={d.contract} onChange={(e) => set({ contract: e.target.value })} />{!d.contract && front && <p className="cap">From the trade date</p>}</Box>

          <Box label="Date"><input className="field" type="date" aria-label="Date" value={d.date} onChange={(e) => set({ date: e.target.value })} /></Box>
          <Box label={`Entry → exit · ${zoneName(c.zone).replace(/ time.*/, "")}`}><div className="two"><input className="field" type="time" aria-label="Entry time" value={d.time} onChange={(e) => set({ time: e.target.value })} /><span>→</span><input className="field" type="time" aria-label="Exit time" value={d.exitTime} onChange={(e) => set({ exitTime: e.target.value })} /></div></Box>
          <Box label="Result"><div className="results"><Chips<Result> options={RESULTS} value={w.result} disabled={auto} onChange={(v) => set({ result: v })} /></div></Box>
          <Box label={`Amount ($)${auto ? " · auto" : ""}`} end={w.mode !== "parts" && d.ending && <Tick label="Override" on={d.override} set={(override) => set({ override })} />}>
            {auto ? <input className="field" aria-label="Amount" readOnly value={w.pnl == null ? "" : Math.abs(w.pnl).toFixed(2)} placeholder="Worked out" /> : text("amount", "0.00", { "aria-label": "Amount", disabled: d.result === "breakeven", value: d.result === "breakeven" ? "0.00" : d.amount })}</Box>

          <Box label="Entry price">{text("entry", "Entry price", { "aria-label": "Entry price" })}</Box><Box label="Stop loss">{text("stop", "Stop-loss price", { "aria-label": "Stop loss" })}</Box><Box label="Take profit">{text("target", "Take-profit price", { "aria-label": "Take profit" })}</Box>
          <Box label={`Risk : reward${w.auto && !d.rrTyped ? ` · ${w.rrNote}` : ""}`} end={<Tick label="Type manually" on={d.rrTyped} set={(on) => set({ rrTyped: on, rr: on && !d.rr && w.auto ? w.auto.toFixed(2) : d.rr })} />}>
            {d.rrTyped ? text("rr", "e.g. 2", { "aria-label": "Risk : reward" }) : <div className="field out">{w.auto ? w.auto.toFixed(2) : <i>{w.rrNote ? sentence(w.rrNote) : "Fill in the prices"}</i>}</div>}</Box>

          <Box label="Risk ($)">{text("risk", "Dollars risked", { "aria-label": "Risk ($)" })}</Box>
          <Box label={`Risk % of account${account?.size ? ` · ${shortMoney(account.size)}` : ""}`}><div className="field out">{share != null ? `${share.toFixed(2)}%` : <i>{account && !account.size ? <a className="link" href={`#/settings/accounts/${account.id}`}>Add the account’s size</a> : "Worked out from the risk"}</i>}</div></Box>
          <Box label="Contracts">{text("contracts", "e.g. 2", { "aria-label": "Contracts" })}</Box>
          <Box label="Setup quality"><div className="quality"><Stars value={d.rating} onChange={(rating) => set({ rating })} /><span className="cap">{d.rating ? `${d.rating}/5 · ` : ""}{qualityWords(d.rating)}</span></div></Box>

          {!d.partials && <Box label="Outcome" span={3}><Clearable shown={!!d.ending} clear={() => set({ ending: "" })}><Chips<Ending> options={ENDINGS} value={d.ending || null} onChange={(v) => set({ ending: v ?? "" })} /></Clearable><p className="cap">{said}</p></Box>}
          {!d.partials && <Box label="Exit price">{text("exit", "Price you closed at", { "aria-label": "Exit price" })}</Box>}
          {asked(c.questions, d.answers).map(question)}
          <Box label="Reduced risk"><Chips options={[["no", "No"], ["yes", "Yes"]]} value={d.reduced ? "yes" : "no"} onChange={(v) => set({ reduced: v === "yes" })} /></Box>
          <Box label="Rules followed"><Clearable shown={d.rules != null} clear={() => set({ rules: null })}><Chips options={[["yes", "Yes"], ["no", "No"]]} value={d.rules == null ? null : d.rules ? "yes" : "no"} onChange={(v) => set({ rules: v === "yes" })} /></Clearable></Box>
        </div></div>
        <div className="sec"><h3>Partials</h3><Tick label="Took partials (closed the trade in parts)" on={d.partials} set={(on) => set({ partials: on, parts: on && !d.parts.length ? [noPart()] : d.parts })} />{d.partials && <Parts f={f} />}</div>
        <div className="sec"><h3>Screenshots</h3><ShotBox images={d.images} set={(images) => set({ images })} timeframes={c.timeframes} /></div>
        <div className="sec">{byCategory(offered(c.tags, d.tagIds)).map(([cat, groups]) => <div key={cat} className="cat"><h3>{cat}</h3>{groups.map(([g, tags]) => (
          <div key={g} className={g ? "tagrow named" : "tagrow"}>{g && <span className="cap">{g}</span>}<div className="chips">{tags.map((t) => { const on = d.tagIds.includes(t.id); return <button type="button" key={t.id} className={t.mistake ? "chip tag bad" : "chip tag"} aria-pressed={on} onClick={() => set({ tagIds: on ? d.tagIds.filter((x) => x !== t.id) : [...d.tagIds, t.id] })}>{t.name}</button>; })}</div></div>))}</div>)}
          <Box label="Other"><input className="field" aria-label="Other" placeholder="Anything the tags above don’t cover…" value={d.other} onChange={(e) => set({ other: e.target.value })} /></Box></div>
        <div className="sec"><h3>Review notes</h3><textarea className="field" aria-label="Review notes" value={d.notes} onChange={(e) => set({ notes: e.target.value })} /></div>
        {base && base.fills.length > 0 && <div className="sec"><h3>Imported fills</h3><table className="tab"><thead><tr><th>Time</th><th>Side</th><th className="n">Contracts</th><th className="n">Price</th></tr></thead><tbody>{base.fills.map((x) => <tr key={x.key}><td>{momentWords(x.at.slice(0, 10), x.at.slice(11, 16))}</td><td>{x.side === "buy" ? "Buy" : "Sell"}</td><td className="n">{fmtNum(x.qty)}</td><td className="n">{fmtNum(x.price)}</td></tr>)}</tbody></table></div>}
      </div>
      {list && <Checklist name={strategy!.name} questions={checklist} f={f} close={() => setList(false)} />}
    </section>
  );
}

function Checklist({ name, questions, f, close }: { name: string; questions: Question[]; f: Form; close: () => void }) {
  const box = useRef<HTMLDialogElement>(null), done = questions.filter((q) => q.id in f.d.answers).length;
  useEffect(() => { box.current!.showModal(); }, []);
  return (
    <dialog ref={box} className="dialog" onClose={close} aria-label={`${name} checklist`}>
      <h1>{name} checklist</h1><p className="cap">{done} of {questions.length} answered</p>
      <ol>{questions.map((q) => <li key={q.id}><p>{q.name}</p><Chips optional options={answerOptions(q)} value={q.id in f.d.answers ? String(f.d.answers[q.id]) : null} onChange={(v) => f.answer(q, v == null ? null : +v)} /></li>)}</ol>
      <div className="acts"><button className="btn" disabled={!done} onClick={() => f.set({ answers: Object.fromEntries(Object.entries(f.d.answers).filter(([k]) => !questions.some((q) => q.id === k))) })}>Clear all</button><button className="btn primary" onClick={() => box.current!.close()}>Close</button></div>
    </dialog>
  );
}

function Parts({ f }: { f: Form }) {
  const { d, set, w } = f, partials = w.exits.slice(0, -1), banked = partials.reduce((s, x) => s + (x.pnl ?? 0), 0);
  const row = (name: string, p: Part, change: (v: Partial<Part>) => void, i: number, remove?: () => void) => {
    const level = i === d.parts.length ? w.level : null, x = w.exits[i], pnl = x.pnl, facts = exitFacts(x, w.n.risk, d.date);
    return <div className="part" key={i}><b>{name}</b>
      <input className="field" aria-label={`${name} exit price`} inputMode="decimal" placeholder="Price" readOnly={level != null} value={level != null ? fmtNum(level) : p.price} onChange={(e) => change({ price: e.target.value })} />
      <input className="field" aria-label={`${name} contracts`} inputMode="decimal" placeholder="Contracts" value={p.size} onChange={(e) => change({ size: e.target.value })} />
      <input className="field" aria-label={`${name} P/L`} placeholder={pnl != null ? `Worked out: ${money(pnl)}` : "Type P/L, or fill price, contracts, risk, entry & stop"} value={p.pnl} onChange={(e) => change({ pnl: e.target.value })} />
      {remove ? <button type="button" className="link" onClick={remove}>Remove</button> : <span />}
      {facts.length > 0 && <p className="cap">{facts.join(" · ")}{x.auto && <span className="src">Imported</span>}</p>}</div>;
  };
  return (
    <div className="parts">
      <div className="part lab"><span /><span>Exit price</span><span>Contracts</span><span>P/L ($), blank = worked out</span><span /></div>
      {d.parts.map((p, i) => row(`Partial ${i + 1}`, p, (v) => set({ parts: d.parts.map((x, j) => (j === i ? { ...x, ...v } : x)) }), i, () => set({ parts: d.parts.filter((_, j) => j !== i) })))}
      <div><button type="button" className="btn" onClick={() => set({ parts: [...d.parts, noPart()] })}>+&ensp;Add partial</button></div>
      <div className="lab"><span>Runner, the final exit</span></div>
      <Chips<Ending> options={ENDINGS} value={d.runner.ending || null} onChange={(v) => set({ runner: { ...d.runner, ending: v ?? "" } })} />
      {row("Runner", d.runner, (v) => set({ runner: { ...d.runner, ...v } }), d.parts.length)}
      <p className="cap">{w.pnl == null ? "Each exit needs a P/L. Type it, or fill in its price and contracts (plus Risk, Entry and Stop loss above) to work it out."
        : `Total P/L ${money(w.pnl)}${w.n.risk ? ` (${fmtR(w.pnl / w.n.risk)})` : ""} from ${many(partials.length, "partial")} + runner · banked ${money(banked)} in partials · runner ${money(w.exits.at(-1)!.pnl ?? 0)}`}</p>
    </div>
  );
}

/** Drop, browse or paste pictures; one is shown large, with a tab for each. */
export function ShotBox({ images, set, timeframes }: { images: Shot[]; set: (i: Shot[]) => void; timeframes?: string[] }) {
  const [at, setAt] = useState(0), [over, setOver] = useState(false), [view, setView_] = useState(false), input = useRef<HTMLInputElement>(null), task = useTask(), shown = images[Math.min(at, images.length - 1)];
  // Adding takes a moment: what is pasted or changed meanwhile is added to, not undone.
  const now = useRef(images), change = (i: Shot[]) => { now.current = i; set(i); };
  now.current = images;
  const add = (files: Blob[]) => task.run(async () => {
    const out: Shot[] = [];
    try { for (const x of files) if (x.type.startsWith("image/")) out.push(await addPicture(x)); else throw new Error("Only pictures can be added here."); } finally { if (out.length) { change([...now.current, ...out]); setAt(now.current.length - 1); } }
  });
  const latest = useRef(add);
  latest.current = add;
  useEffect(() => {
    const paste = (e: ClipboardEvent) => { const files = [...(e.clipboardData?.files ?? [])].filter((x) => x.type.startsWith("image/")); if (files.length) { e.preventDefault(); void latest.current(files); } };
    addEventListener("paste", paste);
    return () => removeEventListener("paste", paste);
  }, []);
  const fromClipboard = () => task.run(async () => {
    const found: Blob[] = [];
    try { for (const x of await navigator.clipboard.read()) { const type = x.types.find((t) => t.startsWith("image/")); if (type) found.push(await x.getType(type)); } } catch { throw new Error("This browser didn’t share the clipboard. Press Ctrl+V instead."); }
    if (!found.length) throw new Error("There is no picture on the clipboard.");
    await latest.current(found);
  });
  return (
    <div className="shotbox">
      {images.length > 0 && <div className="tfs">{images.map((im, i) => <button type="button" key={im.id} className="chip tag" aria-pressed={im === shown} onClick={() => setAt(i)}>{im.timeframe || `Picture ${i + 1}`}</button>)}</div>}
      <div className={`dropbox${over ? " over" : ""}`} onDragOver={(e) => { e.preventDefault(); setOver(true); }} onDragLeave={() => setOver(false)} onDrop={(e) => { e.preventDefault(); setOver(false); void add([...e.dataTransfer.files]); }}>
        {shown ? <Picture id={shown.id} alt={shown.timeframe} onClick={() => setView_(true)} /> : <button type="button" onClick={() => input.current!.click()}>{task.busy ? "Adding…" : <>Drop chart screenshots here, click to browse,<br />or press Ctrl+V to paste from the clipboard</>}</button>}
      </div>
      <ErrorBox text={task.error} />
      <div className="acts">
        <button type="button" className="btn" disabled={task.busy} onClick={() => input.current!.click()}>Add image…</button><button type="button" className="btn" disabled={task.busy} onClick={fromClipboard}>Paste</button><button type="button" className="btn" disabled={!shown} onClick={() => setView_(true)}>View full size</button>
        {shown && timeframes && <select className="field" aria-label="Timeframe" value={shown.timeframe} onChange={(e) => change(images.map((x) => (x === shown ? { ...x, timeframe: e.target.value } : x)))}><option value="">Timeframe</option>{[...new Set([...timeframes, shown.timeframe].filter(Boolean))].map((x) => <option key={x}>{x}</option>)}</select>}
        <button type="button" className="btn end" disabled={!shown} onClick={() => change(images.filter((x) => x !== shown))}>Remove this image</button>
      </div>
      <input ref={input} type="file" accept="image/*" multiple hidden aria-label="Screenshots" onChange={(e) => { const x = [...(e.target.files ?? [])]; e.target.value = ""; void add(x); }} />
      {view && shown && <Viewer images={images} start={images.indexOf(shown)} onClose={(i) => { setView_(false); setAt(i); }} />}
    </div>
  );
}
