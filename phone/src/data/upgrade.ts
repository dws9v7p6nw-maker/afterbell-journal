// Journals and backups from the first version of the app -> today's shape. Nothing that was there is changed.
import type { Account, Config, Journal, Question, Tag, Trade } from "./types";

/* eslint-disable-next-line @typescript-eslint/no-explicit-any */
type Old = any;
export const TIMEFRAMES = ["1m", "5m", "15m", "1H", "4H", "Daily", "Weekly"];

export const upgradeConfig = (c: Old): Config => ({
  ...c,
  accounts: c.accounts.map((a: Old): Account => ({ size: null, ...a })),
  strategies: c.strategies.map((s: Old) => ({ ...s, checklist: s.checklist.map((q: Old): Question => ({ options: [], ...q })) })),
  tags: c.tags.map((t: Old): Tag => ({ category: "Tags", group: "", mistake: false, ...t })),
  questions: c.questions ?? [], timeframes: c.timeframes ?? TIMEFRAMES,
});
export const upgradeTrade = (t: Old): Trade => ({
  strategyOther: "", rr: null, ending: "", pnlTyped: false, exits: [], reduced: false, rules: null, review: false, other: "", images: [], ...t,
});
export const upgradeJournal = (j: Old): Journal => ({ config: upgradeConfig(j.config), trades: j.trades.map(upgradeTrade), missed: j.missed ?? [] });
