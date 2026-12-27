import { useEffect, useRef, useState } from "react";
import { fmtNum, many, typedNumber } from "../core/text";
import { deviceZone, fromUtc, hhmm, isoDay, momentWords, zoneExists, zoneName } from "../core/time";
import { fileLines, makeBackup, readBackup, type Backup } from "../data/backup";
import { answered, backupDue, mergeChecklist, nameProblem, nowKnown, usedBy, type ListName } from "../data/lists";
import { note } from "../data/errors";
import { current, eachImage, forgetSafety, freshConfig, item, keepSafe, newId, replaceAll, save, stored, undoReplace } from "../data/store";
import type { Account, Config, Item, Journal, Question, Strategy, SymbolItem, Tag } from "../data/types";
import { About, Report } from "./about";
import { apple, giveFile, installed } from "./files";
import { BackTo, Empty, ErrorBox, Field, go, Heading, Next, Plus, Screen, setUnsaved, Switch, useTask, useUnsaved } from "./kit";
import { choices, LookPicker, lookName, putChoices } from "./look";
import { setView } from "./months";

const LISTS: Record<ListName, [title: string, one: string]> = { accounts: ["Accounts", "account"], strategies: ["Strategies", "strategy"], symbols: ["Symbols", "symbol"], tags: ["Tags", "tag"] };
const when = (at: string) => { const w = fromUtc(Date.parse(at), current().config.zone); return momentWords(isoDay(w), hhmm(w)); };

// On an iPhone or iPad, Safari clears what a website stored after a week without a visit, unless it is on the Home Screen.
export const mayBeCleared = apple && !installed;

export function useBackup() {
  const task = useTask(), [saved, setSaved] = useState(""), ready = useRef<Awaited<ReturnType<typeof make>> | null>(null);
  const make = async () => {
    const of = current(), [trades, missed, config = of.config] = await stored(), at = new Date(), journal: Journal = { config, trades, missed, choices: choices() }, pictures: [string, string][] = [];
    const lost = await eachImage(journal, (id, data) => pictures.push([id, data]));
    const { name, lines } = makeBackup(journal, pictures, at);
    let problem = "";
    try { readBackup(lines); } catch (e) { note("backup", e); problem = (e as Error).message.replace(" Your journal wasn’t touched.", ""); }
    return { of, at, name, problem, lost, changes: config.changes, file: new File(lines.flatMap((l, i) => (i ? ["\n", l] : [l])), name, { type: "application/json" }) };
  };
  return { ...task, saved, backUp: () => task.run(async () => {
    setSaved("");
    if (ready.current?.of !== current()) ready.current = await make();        // the same file again, when the device only took the second tap
    const { at, name, problem, lost, changes, file } = ready.current!, given = await giveFile(file);
    ready.current = null;
    if (!given) return;
    if (problem) throw new Error(`“${name}” is saved with everything in it, but this version of the journal can’t restore it yet: ${problem} Keep the file, and save a report for the developer too.`);
    await save({ config: (c) => ({ ...c, lastBackup: at.toISOString(), changes: Math.max(0, c.changes - changes) }) });
    setSaved(`“${name}” went to your ${apple ? "chosen place" : "downloads"}.${lost ? ` ${many(lost, "screenshot")} couldn’t be put in it, because this browser can’t read ${lost === 1 ? "it" : "them"} any more. Everything else is in it.` : ""} Keep a copy somewhere other than this device.`);
  }) };
}

export function BackupBar() {
  const { config } = current(), b = useBackup();
  if (b.error) return <ErrorBox text={b.error} />;
  if (b.saved) return <p className="gf">{b.saved}</p>;
  return backupDue(config) ? <div className="bar" role="status" style={{ borderTop: ".5px solid var(--sep)" }}><span>{many(config.changes, "change")} not in a backup yet.</span><button disabled={b.busy} onClick={b.backUp}>Save a backup</button></div> : null;
}

const Link = ({ to, label, value }: { to: string; label: string; value?: string }) => <a className="row" href={`#/settings/${to}`}><span className="grow">{label}</span><span className="k">{value}</span><span className="chev"><Next /></span></a>;

function Settings() {
  const { config, trades, missed, safety } = current(), b = useBackup(), task = useTask(), [persisted, setPersisted] = useState<boolean | null>(null);
  const [file, setFile] = useState<Backup | null>(null), [erase, setErase] = useState(false), input = useRef<HTMLInputElement>(null), [done, setDone] = useState("");
  useEffect(() => { void (navigator.storage?.persisted?.() ?? Promise.resolve(null)).then(setPersisted, () => {}); }, [trades]);
  const act = (f: () => Promise<void>, said: string) => task.run(async () => { setDone(""); await f(); setFile(null); setErase(false); setView({ month: "", account: "" }); setDone(said); });
  const replace = async (journal: Journal, why: string, images?: [string, string][]) => { await replaceAll(journal, why, images, choices()); if (journal.choices) putChoices(journal.choices); };
  const choose = (f: File | undefined) => task.run(async () => {
    setFile(null); setDone("");
    if (!f) return;
    setFile(readBackup(await fileLines(f)));
  });
  const shown = (k: ListName | "questions") => String((config[k] as Item[]).filter((x) => !x.hidden).length);
  return (
    <Screen tab="settings" title="Settings">
      <Heading>Your lists</Heading>
      <div className="group">
      {(Object.keys(LISTS) as ListName[]).map((k) => <Link key={k} to={k} label={LISTS[k][0]} value={shown(k)} />)}
      <Link to="questions" label="Questions on every trade" value={shown("questions")} />
      <Link to="timeframes" label="Screenshot timeframes" value={String(config.timeframes.length)} />
      <Link to="zone" label="Time zone" value={zoneName(config.zone)} />
      <Link to="look" label="Look" value={lookName()} />
      </div>

      <Heading>Backup</Heading>
      <div className="group words">
      <p className="gf" style={{ paddingBottom: 4 }}>Your journal is kept only in this browser, on this device. A backup file is the one way to get it back if the device is lost or the browser’s data is cleared, and to move it to another device.</p>
      {mayBeCleared && <p className="error">Safari may delete this journal after a week without a visit. To keep it, use Share &gt; Add to Home Screen and open it from there. The Home Screen app starts empty, so save a backup here first and restore it there.</p>}
      {persisted === false && !mayBeCleared && trades.some((t) => t.source !== "sample") && <p className="gf">This browser may clear the journal if the device runs out of space. <button onClick={() => void keepSafe().then((ok) => { setPersisted(ok); if (!ok) setDone("The browser didn’t agree to that yet, so save a backup regularly."); })}>Ask it not to</button></p>}
      <p className="gf">{config.lastBackup ? `Last backup: ${when(config.lastBackup)}. ${config.changes ? `${many(config.changes, "change")} since.` : "Nothing has changed since."}` : "No backup saved yet."}</p>
      <div className="btns">
        <button className="btn primary" disabled={b.busy} onClick={b.backUp}>Save a backup file</button>
        <button className="btn" disabled={task.busy} onClick={() => input.current!.click()}>Restore from a backup file</button>
        <input ref={input} type="file" hidden aria-label="Backup file" onChange={(e) => { const f = e.target.files?.[0]; e.target.value = ""; void choose(f); }} />
      </div>
      {b.saved && <p className="gf" role="status">{b.saved}</p>}<ErrorBox text={b.error} />
      {file && (
        <div className="error"><b>{many(file.journal.trades.length, "trade")}{file.images.length > 0 && ` and ${many(file.images.length, "screenshot")}`}</b>{file.saved && `, saved ${when(file.saved)}`}. Restoring it replaces everything in this journal ({many(trades.length, "trade")}). You can undo that afterwards.
          <div className="btns" style={{ marginLeft: 0, marginRight: 0 }}>
            <button className="btn primary" disabled={task.busy} onClick={() => act(() => replace({ ...file.journal, config: { ...file.journal.config, lastBackup: file.saved || null, changes: 0 } }, "restoring a backup", file.images), "The backup is restored.")}>Replace my journal with it</button>
            <button className="btn" onClick={() => setFile(null)}>Cancel</button>
          </div></div>
      )}
      <ErrorBox text={task.error} />{done && <p className="gf" role="status">{done}</p>}
      {safety && <p className="gf">The journal as it was before {safety.why} ({when(safety.at)}) is still kept here.<br />
        <button disabled={task.busy} onClick={() => act(async () => { const { choices: was } = await undoReplace(choices()); if (was) putChoices(was); }, "The earlier journal is back.")}>Put it back</button> &nbsp; <button disabled={task.busy} onClick={() => act(forgetSafety, "That copy is deleted for good.")}>Delete that copy for good</button></p>}

      </div>
      <Heading>Start again</Heading>
      <div className="group words"><div className="btns">
        {!erase ? <button className="btn" onClick={() => setErase(true)}>Erase this journal</button> : <>
          <button className="btn primary" disabled={task.busy} onClick={() => act(() => replace({ config: freshConfig(), trades: [], missed: [] }, "erasing the journal"), "The journal is erased.")}>Yes, erase {many(trades.length, "trade")}{missed.length > 0 && `, ${many(missed.length, "missed read")}`} and all lists</button>
          <button className="btn" onClick={() => setErase(false)}>Keep it</button></>}
      </div></div>
      <Heading>If something goes wrong</Heading>
      <Report />
      <About />
    </Screen>
  );
}

const back = () => <BackTo to="settings">Settings</BackTo>;

function ZonePage() {
  const { config } = current(), task = useTask(), [find, setFind] = useState("");
  const all = [...new Set([deviceZone(), config.zone, "UTC", ...(Intl.supportedValuesOf?.("timeZone") ?? [])])].filter(zoneExists), q = find.trim().toLowerCase().replace(/ /g, "_");
  return (
    <Screen tab="settings" left={back()} title="Time zone">
      <p className="gf">New trades and today’s date use this time zone. Times already in the journal stay as they are written.</p>
      <div className="group first"><div className="row"><input className="left" type="search" aria-label="Find a city" placeholder="Find a city" value={find} onChange={(e) => setFind(e.target.value)} /></div></div>
      <ErrorBox text={task.error} />
      {all.filter((z) => z.toLowerCase().includes(q)).slice(0, 60).map((z) => (
        <button className="row" key={z} disabled={task.busy} onClick={() => task.run(async () => { await save({ config: (c) => ({ ...c, zone: z }) }); go("/settings"); })}><span className="grow">{z.replace(/_/g, " ")}</span>{z === config.zone && <span className="k">Chosen</span>}</button>
      ))}
    </Screen>
  );
}

function ListPage({ list }: { list: ListName }) {
  const journal = current(), { config } = journal, [title, one] = LISTS[list], items = [...(config[list] as Item[])].sort((a, b) => +a.hidden - +b.hidden);
  const about = (x: Item) => { const n = usedBy(list, x.id, journal), tag = x as Tag; return [x.hidden && "Hidden", list === "tags" && [tag.category, tag.group].filter(Boolean).join(" > "), list === "tags" && tag.mistake && "Mistake", list === "accounts" && (x as Account).size != null && `$${(x as Account).size!.toLocaleString("en-US")}`, list === "strategies" && (x as Strategy).checklist.some((q) => !q.hidden) && many((x as Strategy).checklist.filter((q) => !q.hidden).length, "question"), list === "symbols" && ((x as SymbolItem).point == null ? "No dollar value" : `$${fmtNum((x as SymbolItem).point!)} a point`), n > 0 && many(n, "trade")].filter(Boolean).join("  ·  "); };
  return (
    <Screen tab="settings" left={back()} right={<a className="ibtn" href={`#/settings/${list}/new`} aria-label={`Add a ${one}`}><Plus /></a>} title={title}>
      <div className="group first" hidden={!items.length}>{items.map((x) => <a className="row" key={x.id} href={`#/settings/${list}/${x.id}`}><span className="grow">{x.name}<span className="note">{about(x)}</span></span><span className="chev"><Next /></span></a>)}</div>
      {!items.length && <Empty title="Nothing here yet.">{list === "strategies" ? "Add the setups you trade, each with its own checklist." : null}</Empty>}
      <div className="btns"><a className="btn" href={`#/settings/${list}/new`}>Add a {one}</a></div>
    </Screen>
  );
}

/** Questions with their kind of answer. What trades already answered keeps its kind, and its options can be renamed or added to. */
function Questions({ list, change }: { list: Question[]; change: (l: Question[]) => void }) {
  const { trades } = current(), edit = (q: Question, v: Partial<Question>) => change(list.map((x) => (x.id === q.id ? { ...x, ...v } : x)));
  return (
    <>
      {list.map((q) => { const fixed = answered(q.id, trades); return (
        <div className="row question" key={q.id}>
          <input className="left" aria-label="Question" placeholder="Question" value={q.name} onChange={(e) => edit(q, { name: e.target.value })} />
          <select aria-label="Answer" value={q.kind} disabled={fixed} onChange={(e) => edit(q, { kind: e.target.value as Question["kind"], options: e.target.value === "choice" ? ["", ""] : [] })}><option value="yesno">Yes / no</option><option value="rating">1 to 5</option><option value="choice">Pick one</option></select>
          <button className="k" aria-label={`Remove ${q.name || "question"}`} onClick={() => change(list.filter((x) => x.id !== q.id))}>Remove</button>
          {q.kind === "choice" && q.options.map((o, i) => <input key={i} className="left opt" aria-label={`Option ${i + 1}`} placeholder={`Option ${i + 1}`} value={o} onChange={(e) => edit(q, { options: q.options.map((x, j) => (j === i ? e.target.value : x)) })} />)}
          {q.kind === "choice" && <button className="k" onClick={() => edit(q, { options: [...q.options, ""] })}>Add an option</button>}
        </div>); })}
      <div className="btns"><button className="btn" onClick={() => change([...list, { id: newId(), name: "", hidden: false, kind: "yesno", options: [] }])}>Add a question</button></div>
    </>
  );
}
/** The questions as typed, ready to be saved. */
function finished(before: Question[], after: Question[]): Question[] {
  const { trades } = current();
  return mergeChecklist(before, after.map((q) => {
    if (q.kind !== "choice") return q;
    const options = q.options.map((o) => o.trim()), kept = before.find((x) => x.id === q.id)?.options.length ?? 0;
    if (answered(q.id, trades) && options.slice(0, kept).some((o) => !o)) throw new Error(`“${q.name}” has answers on your trades, so its options can be renamed but not left empty.`);
    const full = options.filter(Boolean);
    if (q.name.trim() && full.length < 2) throw new Error(`“${q.name.trim()}” needs at least two options to pick from.`);
    return { ...q, options: full };
  }), trades);
}

function QuestionsPage() {
  const { config } = current(), [list, setList] = useState(() => config.questions.filter((q) => !q.hidden)), [dirty, setDirty] = useState(false), task = useTask();
  useUnsaved(dirty);
  const submit = () => task.run(async () => { const questions = finished(config.questions, list); await save({ config: (c) => ({ ...c, questions }) }); setUnsaved(false); go("/settings"); });
  return (
    <Screen tab="settings" left={back()} right={<button className="tbtn strong" disabled={task.busy} onClick={submit}>Save</button>} title="Questions">
      <p className="gf edge">Asked on every trade, whatever the strategy. Questions for one strategy go in its checklist.</p>
      <Questions list={list} change={(l) => { setDirty(true); setList(l); }} />
      <ErrorBox text={task.error} /><div className="btns"><button className="btn primary" disabled={task.busy} onClick={submit}>Save</button></div>
    </Screen>
  );
}

function TimeframesPage() {
  const { config } = current(), [list, setList] = useState(config.timeframes), [dirty, setDirty] = useState(false), task = useTask(), change = (l: string[]) => { setDirty(true); setList(l); };
  useUnsaved(dirty);
  const submit = () => task.run(async () => { await save({ config: (c) => ({ ...c, timeframes: [...new Set(list.map((x) => x.trim()).filter(Boolean))] }) }); setUnsaved(false); go("/settings"); });
  return (
    <Screen tab="settings" left={back()} right={<button className="tbtn strong" disabled={task.busy} onClick={submit}>Save</button>} title="Timeframes">
      <p className="gf edge">Offered for each screenshot. Screenshots keep the timeframe they already have.</p>
      <div className="group first">{list.map((x, i) => <div className="row" key={i}><input className="left" aria-label={`Timeframe ${i + 1}`} placeholder="Timeframe" value={x} onChange={(e) => change(list.map((y, j) => (j === i ? e.target.value : y)))} /><button className="k" aria-label={`Remove ${x}`} onClick={() => change(list.filter((_, j) => j !== i))}>Remove</button></div>)}</div>
      <ErrorBox text={task.error} /><div className="btns"><button className="btn" onClick={() => change([...list, ""])}>Add a timeframe</button><button className="btn primary" disabled={task.busy} onClick={submit}>Save</button></div>
    </Screen>
  );
}

function ItemPage({ list, id }: { list: ListName; id: string }) {
  const journal = current(), { config, trades } = journal, one = LISTS[list][1], items = config[list] as Item[], base = items.find((x) => x.id === id), fresh = id === "new";
  const value0 = list === "accounts" ? (base as Account | undefined)?.size : (base as SymbolItem | undefined)?.point, tag = base as Tag | undefined;
  const [d, setD] = useState({ name: base?.name ?? "", value: value0 == null ? "" : fmtNum(value0), category: tag?.category ?? "Tags", group: tag?.group ?? "", mistake: tag?.mistake ?? false }), [dirty, setDirty] = useState(false), task = useTask();
  const first = (base as Strategy | undefined)?.checklist ?? [], [questions, setQuestions] = useState<Question[]>(() => first.filter((q) => !q.hidden)), set = (v: Partial<typeof d>) => { setDirty(true); setD({ ...d, ...v }); };
  useUnsaved(dirty);
  const up = <BackTo to={`settings/${list}`}>{LISTS[list][0]}</BackTo>;
  if (!fresh && !base) return <Screen tab="settings" left={up} title="Not found"><Empty title={`This ${one} isn’t in your list any more.`} /></Screen>;
  const used = base ? usedBy(list, id, journal) : 0, last = base && !base.hidden && (list === "accounts" || list === "symbols") && items.filter((x) => !x.hidden).length === 1;
  const write = (f: (l: Item[]) => Item[]) => (c: Config): Config => ({ ...c, [list]: f(c[list] as Item[]) });
  const leave = () => { setUnsaved(false); go(`/settings/${list}`); };
  const submit = () => task.run(async () => {
    const problem = nameProblem(items, id, d.name), value = typedNumber(d.value);
    if (problem) throw new Error(problem);
    if (d.value.trim() && (value == null || value <= 0)) throw new Error(`The ${list === "accounts" ? "account size" : "dollar value"} has to be a number above 0, or blank.`);
    const x: Item = { ...(base ?? item("")), name: list === "symbols" ? d.name.trim().toUpperCase() : d.name.trim() };
    if (list === "accounts") (x as Account).size = value;
    if (list === "symbols") (x as SymbolItem).point = value;
    if (list === "strategies") (x as Strategy).checklist = finished(first, questions);
    if (list === "tags") Object.assign(x, { category: d.category.trim() || "Tags", group: d.group.trim(), mistake: d.mistake });
    await save({ config: write((l) => (l.some((y) => y.id === x.id) ? l.map((y) => (y.id === x.id ? x : y)) : [...l, x])), put: list === "symbols" ? nowKnown(x.id, value, trades) : [] });
    leave();
  });
  const unknown = list === "symbols" && base && typedNumber(d.value) != null ? nowKnown(id, typedNumber(d.value), trades).length : 0;
  return (
    <Screen tab="settings" left={up} right={<button className="tbtn strong" disabled={task.busy} onClick={submit}>Save</button>} title={fresh ? `New ${one}` : base!.name}>
      <div className="group first">
        <Field label="Name" value={d.name} onChange={(e) => set({ name: e.target.value })} />
        {list === "accounts" && <Field label="Size ($)" note="For the risk as a share of the account" inputMode="decimal" value={d.value} onChange={(e) => set({ value: e.target.value })} />}
        {list === "symbols" && <Field label="Dollars a point" note="What one contract makes when the price moves 1.00" inputMode="decimal" value={d.value} onChange={(e) => set({ value: e.target.value })} />}
        {list === "tags" && <><Field label="Category" list="cats" value={d.category} onChange={(e) => set({ category: e.target.value })} /><datalist id="cats">{[...new Set(config.tags.map((t) => t.category))].map((x) => <option key={x} value={x} />)}</datalist>
          <Field label="Group" placeholder="Optional" value={d.group} onChange={(e) => set({ group: e.target.value })} /><Switch label="This is a mistake" note="Counted in what your mistakes cost" checked={d.mistake} onChange={(mistake) => set({ mistake })} /></>}
      </div>
      {unknown > 0 && <p className="gf">Saving works out the missing P/L of {many(unknown, "trade")}.</p>}
      {list === "strategies" && <><Heading>Checklist</Heading><Questions list={questions} change={(l) => { setDirty(true); setQuestions(l); }} /></>}
      <ErrorBox text={task.error} />
      <div className="btns">
        <button className="btn primary" disabled={task.busy} onClick={submit}>Save</button>
        {base && !last && (used || base.hidden ? <button className="btn" disabled={task.busy} onClick={() => task.run(async () => { await save({ config: write((l) => l.map((y) => (y.id === id ? { ...y, hidden: !y.hidden } : y))) }); leave(); })}>{base.hidden ? "Show it again" : "Hide it"}</button>
          : <button className="btn" disabled={task.busy} onClick={() => task.run(async () => { await save({ config: write((l) => l.filter((y) => y.id !== id)) }); leave(); })}>Delete it</button>)}
      </div>
      {used > 0 && !last && !base?.hidden && <p className="gf">{many(used, "entry", "entries")} in your journal use{used === 1 ? "s" : ""} it, so it can be hidden but not deleted. They keep it.</p>}
      {last && <p className="gf">This is the only {one} you have, so it can’t be removed.</p>}
    </Screen>
  );
}

export function SettingsPage({ page, id }: { page: string; id: string }) {
  if (page === "zone") return <ZonePage />;
  if (page === "look") return <Screen tab="settings" left={back()} title="Look"><LookPicker /></Screen>;
  if (page === "questions") return <QuestionsPage />;
  if (page === "timeframes") return <TimeframesPage />;
  if (!Object.keys(LISTS).includes(page)) return <Settings />;
  return id ? <ItemPage key={id} list={page as ListName} id={id} /> : <ListPage list={page as ListName} />;
}
