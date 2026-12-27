// Calendar on a phone.
import { fmtR, many, plain } from "../core/text";
import { dayWords } from "../core/time";
import { strategyOf, summarise } from "../data/calc";
import { current } from "../data/store";
import type { Trade } from "../data/types";
import { go, Heading, Screen } from "./kit";
import { MonthSteps, monthWords, setView, today, useView } from "./months";
import { toneOf } from "./trades";

function Summary({ name, trades }: { name: string; trades: Trade[] }) {
  const s = summarise(trades);
  return <div className="row"><span className="grow"><span className="t">{name}</span><span className="s wrap"><span>{many(s.count, "trade")}</span><span>{s.winRate == null ? "–" : `${s.winRate.toFixed(0)}%`} win</span><span>{s.wins}/{s.losses}/{s.be}</span><span>{s.avgR == null ? "–" : fmtR(s.avgR)} avg</span></span></span>
    <span className={`v ${toneOf(s.total) || "breakeven"}`}>{plain(s.total)}</span></div>;
}

export function Calendar() {
  const { month } = useView(), { trades: all, config: c } = current(), trades = all.filter((t) => t.date.startsWith(month)), s = summarise(trades), [name, year] = monthWords(month), now = today();
  const days = new Date(Date.UTC(+year, +month.slice(5), 0)).getUTCDate(), lead = (new Date(`${month}-01T00:00:00Z`).getUTCDay() + 6) % 7;
  const strategies = [...new Set(all.map((t) => strategyOf(c, t) || "No strategy"))];
  const open = (day: string) => { setView({ month }); go("/"); setTimeout(() => document.getElementById(`day-${day}`)?.scrollIntoView(), 60); };
  return (
    <Screen tab="calendar" right={<MonthSteps month={month} />} title={<>{name} <span>{year}</span></>}>
      <div className="sum"><b className={toneOf(s.total)}>{plain(s.total)}</b><span>{many(s.count, "trade")}</span>{s.winRate != null && <span>{s.winRate.toFixed(0)}% win</span>}{s.avgR != null && <span>{fmtR(s.avgR)} avg</span>}</div>
      <div className="cal">
        {["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"].map((d) => <div key={d} className="h">{d}</div>)}
        {Array.from({ length: lead }, (_, i) => <div key={i} />)}
        {Array.from({ length: days }, (_, i) => {
          const day = `${month}-${String(i + 1).padStart(2, "0")}`, on = trades.filter((t) => t.date === day), p = summarise(on), size = Math.abs(p.total), cls = `d ${on.length ? toneOf(p.total) : ""} ${day === now ? "today" : ""}`;
          if (!on.length) return <div key={day} className={cls}><span className="dn">{i + 1}</span></div>;
          return <button key={day} className={cls} onClick={() => open(day)} aria-label={`${dayWords(day)}: ${plain(p.total)} from ${many(on.length, "trade")}`}><span className="dn">{i + 1}</span>
            <span className={`p ${toneOf(p.total)}`}>{p.unknown === p.count ? "?" : `${p.total < 0 ? "−" : p.total > 0 ? "+" : ""}${size >= 1000 ? `${(size / 1000).toFixed(1)}k` : Math.round(size)}`}</span></button>;
        })}
      </div>
      <Heading>Totals</Heading>
      <div className="group"><Summary name={year} trades={all.filter((t) => t.date.startsWith(year))} /><Summary name="All time" trades={all} /></div>
      {all.length > 0 && <><Heading>By strategy, all time</Heading><div className="group">{strategies.map((n) => <Summary key={n} name={n} trades={all.filter((t) => (strategyOf(c, t) || "No strategy") === n)} />)}</div></>}
      <p className="gf">Full stats and charts show when the journal is open on a computer.</p>
    </Screen>
  );
}
