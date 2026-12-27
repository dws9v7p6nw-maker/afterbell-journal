// The computer's window: the menus, the tabs, and the screen under them.
import { useEffect, useRef, useState, type ReactNode } from "react";
import { current } from "../data/store";
import { exportCsv } from "./files";
import { go, SampleBar } from "./kit";
import { BackupBar } from "./settings";

export type MenuItem = [label: string, act: string | (() => void), key?: string] | null;
/** A button with a list under it. Closes on a choice, a click elsewhere or Esc; the arrow keys move in it. */
export function Menu({ label, items, className = "" }: { label: string; items: MenuItem[]; className?: string }) {
  const [open, setOpen] = useState(false), box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    box.current?.querySelector<HTMLElement>("[role=menuitem]")?.focus();
    const away = (e: Event) => { if (!box.current?.contains(e.target as Node)) setOpen(false); };
    addEventListener("pointerdown", away); addEventListener("focusin", away);
    return () => { removeEventListener("pointerdown", away); removeEventListener("focusin", away); };
  }, [open]);
  const keys = (e: React.KeyboardEvent) => {
    if (!open) return;
    const all = [...box.current!.querySelectorAll<HTMLElement>("[role=menuitem]")], at = all.indexOf(document.activeElement as HTMLElement);
    if (e.key === "Escape") { e.stopPropagation(); setOpen(false); box.current!.querySelector("button")!.focus(); }
    if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); all[(at + (e.key === "ArrowDown" ? 1 : -1) + all.length) % all.length]?.focus(); }
  };
  return (
    <div className="menu" ref={box} onKeyDown={keys}>
      <button type="button" className={className} aria-haspopup="menu" aria-expanded={open} onClick={() => setOpen(!open)}>{label}</button>
      {open && <div role="menu" aria-label={label}>{items.map((x, i) => (x ? <button type="button" role="menuitem" key={x[0]} onClick={() => { setOpen(false); if (typeof x[1] === "string") go(x[1]); else x[1](); }}><span>{x[0]}</span>{x[2] && <kbd>{x[2]}</kbd>}</button> : <hr key={i} />))}</div>}
    </div>
  );
}

const TABS = [["", "Journal"], ["gallery", "Review"], ["stats", "Stats"], ["settings", "Settings"]] as const;
const tabOf = (t: string) => (t === "calendar" || t === "missed" ? "gallery" : t);

export function Frame({ tab, children }: { tab: string; children: ReactNode }) {
  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      if (!e.altKey || e.ctrlKey || e.metaKey) return;
      const at = ["Digit1", "Digit2", "Digit3", "Digit4"].indexOf(e.code);
      if (at >= 0) { e.preventDefault(); go(`/${TABS[at][0]}`); }
      if (e.code === "KeyN") { e.preventDefault(); go("/new"); }
    };
    addEventListener("keydown", key);
    return () => removeEventListener("keydown", key);
  }, []);
  return (
    <div className="pc">
      <header>
        <div className="menus">
          <Menu label="File" items={[["Export trades to CSV…", exportCsv], null, ["Backup and restore…", "/settings"]]} />
          <Menu label="Accounts" items={[["Manage accounts…", "/settings/accounts"]]} />
          <Menu label="Tags" items={[["Manage tags…", "/settings/tags"], ["Manage strategies and checklists…", "/settings/strategies"], ["Manage symbols…", "/settings/symbols"], ["Manage questions…", "/settings/questions"], ["Manage screenshot timeframes…", "/settings/timeframes"]]} />
          <Menu label="View" items={[...TABS.map(([to, l], i): MenuItem => [l, `/${to}`, `Alt+${i + 1}`]), null, ["Look…", "/settings/look"], ["Time zone…", "/settings/zone"]]} />
        </div>
        <nav className="ptabs" aria-label="Sections">{TABS.map(([to, label]) => <a key={to} href={`#/${to}`} aria-current={tabOf(tab) === to ? "page" : undefined}>{label}</a>)}</nav>
        <SampleBar />{current().trades.length > 0 && <BackupBar />}
      </header>
      {children}
    </div>
  );
}
