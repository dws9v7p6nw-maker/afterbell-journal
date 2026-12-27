// The month (and account) being looked at, shared by Trades and Calendar.
import { useSyncExternalStore } from "react";
import { fromUtc, isoDay, MONTHS } from "../core/time";
import { current } from "../data/store";
import { Back, Next } from "./kit";

let view: { month: string; account: string } = { month: "", account: "" };
const heard = new Set<() => void>();
const listen = (f: () => void) => { heard.add(f); return () => { heard.delete(f); }; };
export const setView = (v: Partial<typeof view>) => { view = { ...view, ...v }; heard.forEach((f) => f()); };
export const today = () => isoDay(fromUtc(Date.now(), current().config.zone));

/** Month "" is the newest trade's. */
export function useView() {
  const v = useSyncExternalStore(listen, () => view);
  const { trades, config } = current(), account = config.accounts.some((a) => a.id === v.account) ? v.account : "";
  const all = account ? trades.filter((t) => t.accountId === account) : trades, month = v.month || (all[0]?.date ?? today()).slice(0, 7);
  return { account, all, month, trades: all.filter((t) => t.date.startsWith(month)) };
}
export const monthWords = (m: string) => [MONTHS[+m.slice(5) - 1], m.slice(0, 4)];
export const stepMonth = (m: string, by: number) => isoDay(Date.UTC(+m.slice(0, 4), +m.slice(5) - 1 + by, 1)).slice(0, 7);

export const MonthSteps = ({ month }: { month: string }) => (
  <>
    <button className="ibtn" aria-label="Previous month" onClick={() => setView({ month: stepMonth(month, -1) })}><Back /></button>
    <button className="ibtn" aria-label="Next month" onClick={() => setView({ month: stepMonth(month, 1) })}><Next /></button>
  </>
);
