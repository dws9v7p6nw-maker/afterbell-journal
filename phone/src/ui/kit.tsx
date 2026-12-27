// The pieces every screen is built from. On a phone a screen is a bar, its content and the tabs at the bottom; on a computer
// the same content sits in a column inside the menus and tabs of frame.tsx.
import { useEffect, useRef, useState, useSyncExternalStore, type ReactNode } from "react";
import { note } from "../data/errors";
import { current, item, save, symbolItem } from "../data/store";
import { nameProblem } from "../data/lists";
import { plain } from "../core/text";
import type { Config, Trade } from "../data/types";
import { Frame } from "./frame";

const icon = (body: ReactNode, w = 2) => <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={w} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">{body}</svg>;
export const Back = () => icon(<path d="M15 4.5L7.5 12l7.5 7.5" />, 2.4);
export const Next = () => icon(<path d="M9 4.5l7.5 7.5L9 19.5" />, 2.4);
export const Down = () => icon(<path d="M6 9.5l6 6 6-6" />);
export const Plus = () => icon(<path d="M12 5v14M5 12h14" />);
export const Cross = () => icon(<path d="M6 6l12 12M18 6L6 18" />, 2.6);
export const Flag = ({ on = false }: { on?: boolean }) => icon(<path d="M5.5 21V4h12.5l-3 4.5 3 4.5H5.5" fill={on ? "currentColor" : "none"} />);
export const Filter = () => icon(<><path d="M4 7.5h9M17 7.5h3M4 16.5h3M11 16.5h9" /><circle cx="15" cy="7.5" r="2" /><circle cx="9" cy="16.5" r="2" /></>, 1.7);
export const Grid = () => icon(<><rect x="4" y="4" width="7" height="7" rx="1.6" /><rect x="13" y="4" width="7" height="7" rx="1.6" /><rect x="4" y="13" width="7" height="7" rx="1.6" /><rect x="13" y="13" width="7" height="7" rx="1.6" /></>, 1.7);
export const OneRow = () => icon(<><rect x="4.5" y="4.5" width="15" height="9" rx="2" /><path d="M4.5 17.5h15M4.5 20.5h9" /></>, 1.7);

export const go = (to: string) => { location.hash = to; };
const TABS: [string, string, ReactNode][] = [
  ["", "Trades", <path d="M3.5 17.5l5.5-5.5 4 3.5 7.5-8.5" />],
  ["calendar", "Calendar", <><rect x="4" y="5.5" width="16" height="14.5" rx="3" /><path d="M4 10.5h16M8.5 3.5v4M15.5 3.5v4" /></>],
  ["missed", "Missed", <><circle cx="12" cy="12" r="8.5" /><path d="M12 7.5V12l3 2" /></>],
  ["settings", "Settings", <><path d="M4 7.5h9M17 7.5h3M4 16.5h3M11 16.5h9" /><circle cx="15" cy="7.5" r="2" /><circle cx="9" cy="16.5" r="2" /></>],
  ["gallery", "Gallery", <><rect x="4" y="4" width="7" height="7" rx="1.6" /><rect x="13" y="4" width="7" height="7" rx="1.6" /><rect x="4" y="13" width="7" height="7" rx="1.6" /><rect x="13" y="13" width="7" height="7" rx="1.6" /></>],
];

async function removeSamples() {
  try { await save({ remove: current().trades.filter((t) => t.source === "sample").map((t) => t.id) }); go("/"); } catch (e) { alert(e instanceof Error ? e.message : "That didn’t work. Nothing was removed."); }
}
export const SampleBar = () => (current().trades.some((t) => t.source === "sample")
  ? <div className="bar" role="status"><span>These trades are made up, to look around with. They go when you add your own.</span><button onClick={() => void removeSamples()}>Remove</button></div> : null);

/** Asked before leaving a screen that holds something not saved yet. */
let unsaved = false;
export const setUnsaved = (on: boolean) => { unsaved = on; };
export const mayLeave = () => !unsaved || confirm("Leave without saving your changes?");
export function useUnsaved(on: boolean) {
  useEffect(() => {
    setUnsaved(on);
    const warn = (e: BeforeUnloadEvent) => e.preventDefault();
    if (on) addEventListener("beforeunload", warn);
    return () => { removeEventListener("beforeunload", warn); setUnsaved(false); };
  }, [on]);
}

/** Room for the computer layout. (The same width as in pc.css and looks.css.) */
const wideScreen = matchMedia("(min-width: 1000px)");
const widthChanged = (f: () => void) => { wideScreen.addEventListener("change", f); return () => wideScreen.removeEventListener("change", f); };
export const useWide = () => useSyncExternalStore(widthChanged, () => wideScreen.matches);

interface ScreenProps { tab: string; left?: ReactNode; right?: ReactNode; title: ReactNode; children: ReactNode; below?: ReactNode; editor?: boolean; bare?: boolean }
/** editor: a form. On a phone it has Cancel and Save in the bar and no tabs. bare: no way to the rest of the app. */
export function Screen({ tab, left, right, title, children, below, editor = false, bare = false }: ScreenProps) {
  const wide = useWide(), on = tab;
  if (wide) {
    const page = <div className="scroll"><div className="page">
      <div className="page-top"><div>{left}</div><div>{right}</div></div>
      <h1 className="lt">{title}</h1>{below}{children}
    </div></div>;
    return bare ? <div className="pc">{page}</div> : <Frame tab={tab}>{page}</Frame>;
  }
  return (
    <>
      <div className="screen">
        <header className="nav">
          {!bare && <SampleBar />}
          <div className="nav-in"><div className="nl">{left}</div>{editor ? <h1>{title}</h1> : <span />}<div className="nr">{right}</div></div>
          {below}
        </header>
        <main className="main">{!editor && <h1 className="lt">{title}</h1>}{children}</main>
      </div>
      {!editor && !bare && <nav className="tabs" aria-label="Sections"><div className="tabs-in">
        {TABS.map(([to, label, d]) => <a key={to} href={`#/${to}`} aria-current={to === on ? "page" : undefined}>{icon(d, 1.7)}{label}</a>)}
      </div></nav>}
    </>
  );
}
export const BackTo = ({ to, children }: { to: string; children: ReactNode }) => <a className="tbtn" href={`#/${to}`}><Back />{children}</a>;
export const ErrorBox = ({ text }: { text: string }) => (text ? <p className="error" role="alert">{text}</p> : null);
export const Heading = ({ children, end }: { children?: ReactNode; end?: ReactNode }) => <h2 className="gh">{children != null && <><span>{children}</span>{end}</>}</h2>;
export const Value = ({ k, children }: { k: string; children: ReactNode }) => <div className="row"><span className="k">{k}</span><span className="val">{children}</span></div>;
export const pnlText = (t: Pick<Trade, "pnl" | "result">) => (t.pnl == null ? "P/L not set" : plain(t.pnl));
export const Pnl = ({ t }: { t: Pick<Trade, "pnl" | "result"> }) => <span className={`v ${t.result}`}>{pnlText(t)}</span>;

/** When there is nothing to list: a quiet tray, a plain line, and what to do about it. */
export const Empty = ({ title, children }: { title: string; children?: ReactNode }) => (
  <div className="empty">{icon(<><path d="M3.5 13.5l2.7-7.1A1.5 1.5 0 0 1 7.6 5.5h8.8a1.5 1.5 0 0 1 1.4.9l2.7 7.1v4A1.5 1.5 0 0 1 19 19H5a1.5 1.5 0 0 1-1.5-1.5v-4z" /><path d="M3.5 13.5h5l1.2 2.2h4.6l1.2-2.2h5" /></>, 1.5)}
    <b>{title}</b>{children && <span>{children}</span>}</div>
);

interface ChipsProps<T> { options: [T, ReactNode][]; value: T | null; onChange: (v: T | null) => void; optional?: boolean; disabled?: boolean; children?: ReactNode }
export function Chips<T extends string | number>({ options, value, onChange, optional = false, disabled, children }: ChipsProps<T>) {
  return <div className="chips">{options.map(([v, label]) => <button type="button" key={v} data-v={v} className="chip" disabled={disabled} aria-pressed={value === v} onClick={() => onChange(optional && value === v ? null : v)}>{label}</button>)}{children}</div>;
}
export const Stack = ({ label, note, children }: { label: string; note?: ReactNode; children: ReactNode }) => <div className="row stack"><span className="k">{label}</span>{children}{note && <span className="note">{note}</span>}</div>;
export const Field = ({ label, note, ...input }: { label: string; note?: ReactNode } & React.InputHTMLAttributes<HTMLInputElement>) => (
  <label className="row"><span className="k">{label}{note ? <span className="note">{note}</span> : null}</span><input aria-label={label} placeholder="–" autoComplete="off" {...input} /></label>
);
export const Switch = ({ label, note, checked, onChange, disabled }: { label: string; note?: ReactNode; checked: boolean; onChange: (on: boolean) => void; disabled?: boolean }) => (
  <label className="row"><span className="grow">{label}{note && <span className="note">{note}</span>}</span><input type="checkbox" className="sw" checked={checked} disabled={disabled} onChange={(e) => onChange(e.target.checked)} /></label>
);
/** Pick a star for a whole number, and the same star again for a half less. */
export const Stars = ({ value, onChange }: { value: number; onChange: (v: number) => void }) => (
  <div className="stars">{[1, 2, 3, 4, 5].map((i) => (
    <button type="button" key={i} className={value >= i ? "on" : value >= i - 0.5 ? "half" : ""} aria-label={`${i} out of 5`} aria-pressed={Math.ceil(value) === i} onClick={() => onChange(value === i ? i - 0.5 : i)}>★</button>
  ))}</div>
);

/** The + after a row of options: adds one to the list and picks it. */
export function AddChip({ list, one, onAdd }: { list: "accounts" | "strategies" | "symbols"; one: string; onAdd: (id: string) => void }) {
  const [name, setName] = useState<string | null>(null), busy = useRef(false);
  if (name == null) return <button type="button" className="chip plus" aria-label={`Add ${one}`} title={`Add ${one}`} onClick={() => setName("")}>+</button>;
  const add = async () => {
    const text = list === "symbols" ? name.trim().toUpperCase() : name.trim();
    if (!text || busy.current) { if (!text) setName(null); return; }
    const all = current().config[list], known = all.find((x) => x.name.toLowerCase() === text.toLowerCase()), fresh = list === "symbols" ? symbolItem(text) : list === "accounts" ? { ...item(text), size: null } : { ...item(text), checklist: [] };
    busy.current = true;
    try {
      if (known ? known.hidden : !nameProblem(all, "", text)) await save({ config: (c): Config => ({ ...c, [list]: known ? (c[list] as typeof all).map((x) => (x.id === known.id ? { ...x, hidden: false } : x)) : [...c[list], fresh] }) });
      onAdd(known?.id ?? fresh.id);
      setName(null);
    } catch (e) { alert(e instanceof Error ? e.message : "That didn’t work. Nothing was added."); }
    busy.current = false;
  };
  return <input className="box addbox" autoFocus aria-label={`Name of the ${one.replace(/^an? /, "")}`} placeholder="Name, then Enter" value={name} onChange={(e) => setName(e.target.value)} onBlur={() => void add()}
    onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); void add(); } if (e.key === "Escape") { e.stopPropagation(); setName(null); } }} />;
}

/** Runs something that may fail: the button waits, and whatever goes wrong is shown. */
export function useTask(): { busy: boolean; error: string; setError: (s: string) => void; run: (f: () => Promise<void> | void) => Promise<void> } {
  const [busy, setBusy] = useState(false), [error, setError] = useState("");
  return { busy, error, setError, run: async (f) => {
    setBusy(true); setError("");
    try { await f(); } catch (e) { console.error(e); if (!(e instanceof Error) || e.name !== "Error") note("button", e); setError(e instanceof Error && e.message ? e.message : "That didn’t work, and nothing was saved."); }
    setBusy(false);
  } };
}
