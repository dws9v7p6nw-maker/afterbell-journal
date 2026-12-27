// The Stats tab on a computer: the review report, then every number, the equity curve and the tables for the chosen trades.
import { useState, type ReactNode } from "react";
import { many, money } from "../../core/text";
import { momentWords } from "../../core/time";
import { answerOptions, rrOf, SESSIONS, sessionOf } from "../../data/calc";
import { best, byAccount, byAnswer, byHour, byRating, byRisk, bySession, byStrategy, bySymbol, byTag, clean, DASH, focus, inOrder, inPeriod, mistakeCosts, NONE, numbers, OTHER, periodName, periodStart, periodsSince, rText, shiftPeriod, strategyKey, tiles, tone,
  type Numbers, type Period, type Row, type Tile } from "../../data/stats";
import { current } from "../../data/store";
import type { Trade } from "../../data/types";
import { byCategory } from "../form";
import { Frame } from "../frame";
import { Back, Chips, Next } from "../kit";
import { today } from "../months";
import { Pick } from "./review";

const FREE = { strategy: [] as string[], symbol: [] as string[], session: [] as string[], from: "", to: "", rr: "", flagged: false, tags: [] as string[], any: false, answers: {} as Record<string, string> };
type Filters = typeof FREE;
const RRS: [string, string, (v: number) => boolean][] = [["lt1", "Below 1R", (v) => v < 1], ["1", "1R to 2R", (v) => v >= 1 && v < 2], ["2", "2R to 3R", (v) => v >= 2 && v < 3], ["3", "3R and above", (v) => v >= 3]];
const toggle = (l: string[], v: string) => (l.includes(v) ? l.filter((x) => x !== v) : [...l, v]);
const hourName = (h: number) => `${h % 12 || 12} ${h % 24 < 12 ? "am" : "pm"}`;

function filter(ts: Trade[], f: Filters): Trade[] {
  const zone = current().config.zone;
  return ts.filter((t) => {
    const h = t.time ? +t.time.slice(0, 2) : null, rr = rrOf(t), from = f.from === "" ? 0 : +f.from, to = f.to === "" ? 24 : +f.to;
    return (!f.strategy.length || f.strategy.includes(strategyKey(t))) && (!f.symbol.length || f.symbol.includes(t.symbolId)) && (!f.session.length || f.session.includes(sessionOf(t, zone)))
      && ((f.from === "" && f.to === "") || (h != null && (from < to ? h >= from && h < to : h >= from || h < to))) && (!f.rr || (rr != null && RRS.find(([k]) => k === f.rr)![2](rr))) && (!f.flagged || t.review)
      && Object.entries(f.answers).every(([q, v]) => (v === NONE ? !(q in t.answers) : String(t.answers[q]) === v)) && (!f.tags.length || (f.any ? f.tags.some((g) => t.tagIds.includes(g)) : f.tags.every((g) => t.tagIds.includes(g))));
  });
}

const Card = ({ title, sub, className = "", children }: { title: string; sub?: string; className?: string; children: ReactNode }) => <section className={`card panel ${className}`}><h3>{title}</h3>{sub && <p className="cap">{sub}</p>}{children}</section>;
const TileCard = ({ t, children }: { t: Tile; children?: ReactNode }) => <section className="card panel tile" title={t.title}><h3>{t.name}</h3><strong className={t.tone}>{t.value}</strong><p className="cap">{children ?? t.sub}</p></section>;

// ---- tables ---------------------------------------------------------------------------------------------------------------

type Col = [head: string, value: (n: Numbers) => number | null, show: (v: number) => string, coloured?: (v: number) => string];
const usd = (v: number) => money(v, true), rate = (v: number) => (v >= 0.5 ? "win" : "loss");
const COL: Record<string, Col> = {
  trades: ["Trades", (n) => n.trades, String], win: ["Win rate", (n) => n.winRate, (v) => `${(v * 100).toFixed(0)}%`, rate], avgWin: ["Avg win", (n) => n.avgWin, usd], avgLoss: ["Avg loss", (n) => (n.avgLoss == null ? null : -n.avgLoss), usd], rr: ["Avg RR", (n) => n.avgRR, (v) => `${v.toFixed(2)}R`],
  r: ["Avg R", (n) => n.avgR, rText, tone], exp: ["Expectancy", (n) => n.expectancy, usd, tone], net: ["Net P&L", (n) => n.net, usd, tone], risk: ["Avg risk", (n) => n.avgRisk, (v) => money(v)], back: ["Return", (n) => n.back, (v) => `${v < 0 ? "−" : "+"}${Math.abs(v).toFixed(2)}%`, tone], quality: ["Avg quality", (n) => n.quality, (v) => v.toFixed(1)],
};

/** Click a heading to sort; pick a row to filter by it. */
function Table({ first, rows, cols, pick, group }: { first: string; rows: Row[]; cols: (keyof typeof COL)[]; pick?: (key: string) => void; group?: string }) {
  const [sort, setSort] = useState<{ col: string; up: boolean } | null>(null);
  const by = (r: Row) => (sort!.col === first ? r.label : sort!.col === group ? r.group ?? "" : Object.values(COL).find(([h]) => h === sort!.col)![1](r.n));
  const list = !sort ? rows : [...rows].sort((a, b) => { const x = by(a), y = by(b); if (x == null || y == null) return +(x == null) - +(y == null); const d = typeof x === "string" ? x.localeCompare(y as string) : x - (y as number); return sort.up ? d : -d; });
  const head = (h: string, n = false) => <th key={h} className={n ? "n" : ""} aria-sort={sort?.col === h ? (sort.up ? "ascending" : "descending") : undefined}><button onClick={() => setSort({ col: h, up: sort?.col === h ? !sort.up : !n })}>{h}{sort?.col === h && (sort.up ? " ↑" : " ↓")}</button></th>;
  if (!rows.length) return <p className="cap">Nothing yet.</p>;
  return (
    <table className="tab"><thead><tr>{head(first)}{group && head(group)}{cols.map((k) => head(COL[k][0], true))}</tr></thead>
      <tbody>{list.map((r, i) => <tr key={i} className={pick && r.key ? "can" : ""} onDoubleClick={() => pick && r.key && pick(r.key)}><td>{r.label}</td>{group && <td>{r.group}</td>}
        {cols.map((k) => { const [, value, show, colour] = COL[k], v = r.n.trades || k === "trades" ? value(r.n) : null; return <td key={k} className={`n ${v != null && colour ? colour(v) : ""}`}>{v == null ? DASH : show(v)}</td>; })}</tr>)}</tbody></table>
  );
}

// ---- equity curve -----------------------------------------------------------------------------------------------------------

/** The running total after each trade, from zero. Move over it, or use the arrow keys, to read one trade. */
function Equity({ trades }: { trades: Trade[] }) {
  const list = inOrder(trades.filter((t) => t.pnl != null)), [at, setAt] = useState<number | null>(null);
  if (!list.length) return <p className="cap">Nothing to draw yet.</p>;
  const points = [0];
  for (const t of list) points.push(points.at(-1)! + t.pnl!);
  const hi = Math.max(...points), lo = Math.min(...points), range = hi - lo || 1, x = (i: number) => (i / list.length) * 1000, y = (v: number) => 4 + ((hi - v) / range) * 192, end = points.at(-1)!, line = points.map((v, i) => `${x(i).toFixed(1)},${y(v).toFixed(1)}`).join(" ");
  const on = at == null ? null : Math.max(1, Math.min(list.length, at)), t = on && list[on - 1];
  return (
    <div className={`equity ${tone(end)}`}>
      <div className="ys cap">{hi > 0 && <span style={{ top: 0 }}>{money(hi)}</span>}<span style={{ top: `${y(0) / 2}%` }}>{Math.min(y(0), 200 - y(0)) > 18 || hi <= 0 || lo >= 0 ? "$0.00" : ""}</span>{lo < 0 && <span style={{ top: "100%" }}>{money(lo)}</span>}</div>
      <div className="plot" tabIndex={0} role="img" aria-label={`Equity curve over ${many(list.length, "trade")}, ending at ${money(end, true)}`} onPointerMove={(e) => { const b = e.currentTarget.getBoundingClientRect(); setAt(Math.round(((e.clientX - b.left) / b.width) * list.length)); }} onPointerLeave={() => setAt(null)} onBlur={() => setAt(null)}
        onKeyDown={(e) => { const by = e.key === "ArrowRight" ? 1 : e.key === "ArrowLeft" ? -1 : 0; if (by) { e.preventDefault(); setAt((on ?? (by > 0 ? 0 : list.length + 1)) + by); } }}>
        <svg viewBox="0 0 1000 200" preserveAspectRatio="none" aria-hidden="true"><polygon points={`0,${y(0)} ${line} 1000,${y(0)}`} /><line x1="0" x2="1000" y1={y(0)} y2={y(0)} /><polyline points={line} />{on && <line className="at" x1={x(on)} x2={x(on)} y1="0" y2="200" />}</svg>
        {on && t && <><i className="dot" style={{ left: `${x(on) / 10}%`, top: `${y(points[on]) / 2}%` }} /><div className="tip" style={x(on) > 600 ? { right: `${100 - x(on) / 10}%` } : { left: `${x(on) / 10}%` }}><b>{money(points[on])}</b><span>{momentWords(t.date, t.time)}</span><span>This trade {money(t.pnl!, true)}</span></div></>}
      </div>
      <div className="xs cap"><span>{momentWords(list[0].date, "")}</span><span>{momentWords(list.at(-1)!.date, "")} · {many(list.length, "trade")}</span></div>
    </div>
  );
}

// ---- the review report ---------------------------------------------------------------------------------------------------------

function Report({ all, ts, p, c }: { all: Trade[]; ts: Trade[]; p: Period; c: ReturnType<typeof current>["config"] }) {
  const n = numbers(ts, c), whole = numbers(all, c), spans = periodsSince(all, p, today()) || 1, word = p === "week" ? "week" : "month", costs = mistakeCosts(ts, c.tags), worst = [...costs].sort((a, b) => b.n - a.n)[0], [free, broken] = clean(ts, c.tags);
  const pct = (v: number) => `${(v * 100).toFixed(1)}%`, factor = (v: number) => (v === Infinity ? "No losses" : v.toFixed(2));
  const tile = (name: string, v: number | null, usual: number | null, show: (v: number) => string, t: string, per = false) => {
    const d = v != null && usual != null && Number.isFinite(v) && Number.isFinite(usual) ? Number((v - usual).toFixed(3)) : 0;
    return <TileCard key={name} t={{ name, value: v == null || !ts.length ? DASH : show(v), sub: "", tone: v == null || !ts.length ? "" : (t as Tile["tone"]) }}>
      {p === "all" ? "All time" : usual == null ? "No all-time average yet" : <>{d !== 0 && <b className={name === "Trades" ? "" : d > 0 ? "win" : "loss"}>{d > 0 ? "▴ Above" : "▾ Below"} </b>}{d === 0 ? "Same as " : ""}all-time avg {name === "Trades" ? usual.toFixed(1) : show(usual)}{per && ` / ${word}`}</>}</TileCard>;
  };
  const top = [["Strategy", best(byStrategy(ts, c))], ["Symbol", best(bySymbol(ts, c))], ["Session", best(bySession(ts, c))]] as const;
  return (
    <>
      {ts.length < 5 && <p className="notice">{ts.length ? `Only ${many(ts.length, "trade")}` : "No trades"} {{ week: "this week", month: "this month", all: "so far" }[p]}: results aren’t meaningful yet (at least 5 needed).</p>}
      <div className="cards three">
        {tile("Trades", n.trades, all.length / spans, String, "", true)}{tile("Win rate", n.winRate, whole.winRate, pct, n.winRate == null ? "" : rate(n.winRate))}{tile("Net P&L", n.net, whole.net / spans, usd, tone(n.net), true)}
        {tile("Average R", n.avgR, whole.avgR, rText, tone(n.avgR))}{tile("Profit factor", n.factor, whole.factor, factor, (n.factor ?? 0) >= 1 ? "win" : "loss")}{tile("Expectancy", n.expectancy, whole.expectancy, usd, tone(n.expectancy))}
      </div>
      <div className="cards wide-left">
        <Card title="What’s costing you the most" sub="Mistake tags ranked by the net P&L of the trades they’re on">{costs.length ? <table className="tab"><thead><tr><th>Mistake</th><th className="n">Trades</th><th className="n">Net P&L</th></tr></thead><tbody>{costs.slice(0, 6).map((x) => <tr key={x.tag.id}><td>{x.tag.name}</td><td className="n">{x.n}</td><td className={`n ${tone(x.net)}`}>{usd(x.net)}</td></tr>)}</tbody></table> : <p className="cap">No mistakes logged.</p>}</Card>
        <TileCard t={{ name: "Most frequent mistake", value: worst?.tag.name ?? "None logged", sub: worst ? `Logged ${worst.n}× · net ${usd(worst.net)} on those trades` : "From your mistake tags", tone: worst ? "loss" : "" }} />
      </div>
      <div className="cards two">
        <Card title="What’s working" sub="Best by net P&L">{top.map(([k, r]) => <div className="best" key={k}><span className="cap">{k}</span><b>{r?.label ?? DASH}</b>{r && <><span className="cap">{many(r.n.trades, "trade")}</span><span className={`pl ${tone(r.n.net)}`}>{usd(r.n.net)}</span></>}</div>)}</Card>
        <Card title="Ratings check" sub="Low versus high setup quality"><Table first="Setup quality" rows={byRating(ts, c)} cols={["trades", "win", "r", "net"]} /></Card>
        <Card title="Rules followed vs rules broken" sub="Trades with no mistake tags against trades with at least one"><Table first="Group" rows={[{ key: null, label: "Rules followed", n: numbers(free, c) }, { key: null, label: "Rules broken", n: numbers(broken, c) }]} cols={["trades", "win", "r", "net"]} /></Card>
        <Card title="Focus for next period"><p className="focus">{focus(ts, c, p)}</p></Card>
      </div>
    </>
  );
}

let keptFilters = FREE;
export function Stats() {
  const { trades, config: c } = current(), [account, setAccount] = useState(""), [year, setYear] = useState(""), [p, setP] = useState<Period>("week"), [day, setDay] = useState(today), [f, setF] = useState(keptFilters);
  const set = (v: Partial<Filters>) => { keptFilters = { ...f, ...v }; setF(keptFilters); }, start = p === "all" ? "" : periodStart(p, day), mine = trades.filter((t) => (!account || t.accountId === account) && (p !== "all" || !year || t.date.startsWith(year)));
  const all = filter(mine, f), ts = inPeriod(all, p, start), whole = inPeriod(mine, p, start), name = p === "all" && year ? year : periodName(p, start), numbersAll = tiles(ts, c), active = JSON.stringify(f) !== JSON.stringify(FREE);
  const years = [...new Set(trades.map((t) => t.date.slice(0, 4)))], questions = [...c.questions, ...c.strategies.flatMap((s) => s.checklist)].filter((q) => trades.some((t) => q.id in t.answers));
  const line = (label: string, children: ReactNode) => <div className="tagrow named" key={label}><span className="cap">{label}</span><div className="chips">{children}</div></div>;
  const chip = (on: boolean, label: string, click: () => void, key = label) => <button key={key} className="chip tag" aria-pressed={on} onClick={click}>{label}</button>;
  const many_ = (field: "strategy" | "symbol" | "session", options: [string, string][]) => options.map(([v, l]) => chip(f[field].includes(v), l, () => set({ [field]: toggle(f[field], v) }), v));
  const pickOne = (field: "strategy" | "symbol" | "session") => (v: string) => set({ [field]: toggle(f[field], v) }), help = "Double-click a row to filter by it. Click a column header to sort.";
  const hours: [string, string][] = [["", "Any time"], ...Array.from({ length: 24 }, (_, h): [string, string] => [String(h), hourName(h)])], long = ["trades", "win", "avgWin", "avgLoss", "rr", "exp", "net"] as const, short = ["trades", "win", "exp", "net"] as const;
  return (
    <Frame tab="stats"><div className="scroll stats">
      <div className="top"><h1>Stats</h1><div className="acts"><Chips options={[["", "All accounts"], ...c.accounts.filter((a) => !a.hidden || trades.some((t) => t.accountId === a.id)).map((a): [string, string] => [a.id, a.name])]} value={account} onChange={(v) => setAccount(v ?? "")} />
        <select className="field" aria-label="Year" disabled={p !== "all"} value={p === "all" ? year : ""} onChange={(e) => setYear(e.target.value)}><option value="">All time</option>{years.map((y) => <option key={y}>{y}</option>)}</select></div></div>
      <div className="top second"><div><h2>Review report</h2><p className="cap">{many(ts.length, "trade")} in {name} · uses the account and every filter below</p></div>
        <Chips<Period> options={[["week", "Weekly Review"], ["month", "Monthly Review"], ["all", "All Time"]]} value={p} onChange={(v) => setP(v!)} />
        {p !== "all" && <div className="acts"><button className="btn" onClick={() => setDay(today())}>Today</button><button className="btn sq" aria-label="Earlier" onClick={() => setDay(shiftPeriod(p, start, -1))}><Back /></button><b>{name}</b><button className="btn sq" aria-label="Later" disabled={start >= periodStart(p, today())} onClick={() => setDay(shiftPeriod(p, start, 1))}><Next /></button></div>}</div>
      <Report all={all} ts={ts} p={p} c={c} />

      <div className="top second"><div><h2>Stats for {name}</h2><p className="cap">Showing {ts.length} of {many(whole.length, "trade")}</p></div></div>
      <section className="panel filterbox">
        <div className="top"><h3>Filters</h3><div className="acts"><Pick label="Tags" value={f.any ? "any" : "all"} set={(v) => set({ any: v === "any" })} options={[["all", "Tags: trades with ALL selected"], ["any", "Tags: trades with ANY selected"]]} /><button className="btn" disabled={!active} onClick={() => set(FREE)}>Clear all</button></div></div>
        <h3>Trade</h3>
        {line("Strategy", many_("strategy", [...c.strategies.filter((s) => !s.hidden || trades.some((t) => t.strategyId === s.id)).map((s): [string, string] => [s.id, s.name]), [OTHER, "Other"], [NONE, "None"]]))}
        {line("Symbol", many_("symbol", c.symbols.filter((s) => !s.hidden || trades.some((t) => t.symbolId === s.id)).map((s) => [s.id, s.name])))}
        {line("Session", many_("session", SESSIONS.map((s) => [s, s])))}
        {line("Time of day", <><Pick label="From" value={f.from} set={(from) => set({ from })} options={hours} /><Pick label="To" value={f.to} set={(to) => set({ to })} options={hours} /></>)}
        {line("Risk : reward", <Pick label="Risk : reward" value={f.rr} set={(rr) => set({ rr })} options={[["", "Any RR"], ...RRS.map(([k, l]): [string, string] => [k, l])]} />)}
        {line("Flagged", chip(f.flagged, "Needs review only", () => set({ flagged: !f.flagged })))}
        {questions.map((q) => line(q.name, [...answerOptions(q), [NONE, "Not answered"]].map(([v, l]) => chip(f.answers[q.id] === v, l, () => { const { [q.id]: was, ...rest } = f.answers; set({ answers: was === v ? rest : { ...rest, [q.id]: v } }); }, q.id + v))))}
        {byCategory(c.tags.filter((g) => !g.hidden || trades.some((t) => t.tagIds.includes(g.id)))).map(([cat, groups]) => <div key={cat}><h3>{cat}</h3>{groups.map(([g, tags]) => <div key={g} className={g ? "tagrow named" : "tagrow"}>{g && <span className="cap">{g}</span>}<div className="chips">{tags.map((t) => chip(f.tags.includes(t.id), t.name, () => set({ tags: toggle(f.tags, t.id) }), t.id))}</div></div>)}</div>)}
      </section>
      <div className="cards four">{numbersAll.slice(0, 16).map((t) => <TileCard key={t.name} t={t} />)}</div>
      <div className="cards three">{numbersAll.slice(16).map((t) => <TileCard key={t.name} t={t} />)}</div>
      <Card title="Equity curve"><Equity trades={ts} /></Card>
      <Card title="By account" sub={help}><Table first="Account" rows={byAccount(ts, c)} cols={["trades", "win", "risk", "exp", "back", "net"]} pick={(v) => setAccount(account === v ? "" : v)} /></Card>
      <Card title="By strategy" sub={help}><Table first="Strategy" rows={byStrategy(ts, c)} cols={[...long]} pick={pickOne("strategy")} /></Card>
      <Card title="By symbol" sub={help}><Table first="Symbol" rows={bySymbol(ts, c)} cols={[...long]} pick={pickOne("symbol")} /></Card>
      <div className="cards two">
        <Card title="By session" sub={help}><Table first="Session" rows={bySession(ts, c)} cols={[...short]} pick={pickOne("session")} /></Card>
        <Card title="By time of day" sub={help}><Table first="Time" rows={byHour(ts, c)} cols={[...short]} pick={(v) => set(f.from === v ? { from: "", to: "" } : { from: v, to: String((+v + 1) % 24) })} /></Card>
        {questions.map((q) => <Card key={q.id} title={q.name} sub="Click a column header to sort."><Table first="Answer" rows={byAnswer(q, ts, c)} cols={["trades", "win", "r", "net"]} /></Card>)}
        <Card title="Reduced vs full risk" sub="Reduced risk = a valid setup taken at smaller size."><Table first="Risk" rows={byRisk(ts, c)} cols={["trades", "win", "r", "net"]} /></Card>
      </div>
      <Card title="By tag" sub={help}><Table first="Tag" group="Category" rows={byTag(ts, c)} cols={["trades", "win", "exp", "net", "quality"]} pick={(v) => set({ tags: toggle(f.tags, v) })} /></Card>
    </div></Frame>
  );
}
