/** One entry of an editable list. Hidden ones stay on old trades but aren't offered for new ones. */
export interface Item { id: string; name: string; hidden: boolean }
export interface Account extends Item { size: number | null }       // dollars, for the risk as a share of the account
export interface SymbolItem extends Item { point: number | null }   // dollars one contract makes when the price moves 1.00
/** Answers are numbers: 1 / 0 for yes / no, 1 to 5 for a rating, and 1, 2, 3… for the first, second, third… option. */
export interface Question extends Item { kind: "yesno" | "rating" | "choice"; options: string[] }
export interface Strategy extends Item { checklist: Question[] }
export interface Tag extends Item { category: string; group: string; mistake: boolean }

export interface Config {
  zone: string;                              // every date and time in the journal is in this time zone
  accounts: Account[]; strategies: Strategy[]; symbols: SymbolItem[]; tags: Tag[];
  questions: Question[];                     // asked on every trade, whatever the strategy
  timeframes: string[];                      // offered for each screenshot
  lastBackup: string | null;                 // when a backup was last saved (ISO, UTC)
  changes: number;                           // trades added, changed or deleted since then
}

/** One buy or sell of a trade that an earlier version brought in from a file. */
export interface StoredFill {
  key: string; orderId: string; symbol: string; root: string; side: "buy" | "sell"; qty: number; price: number; at: string; opens: boolean;
}

export type Result = "win" | "loss" | "breakeven";
export type Side = "long" | "short" | "";
export type Source = "typed" | "sample" | "tradovate" | "deepcharts" | "generic";
/** How a trade ended. The P/L follows from it; "" when the result was picked by hand or, in an earlier version, came from a file. */
export type Ending = "tp" | "sl" | "manual" | "be" | "";
export interface Shot { id: string; timeframe: string }             // the picture itself is kept apart (see store.ts)
/** One exit of a trade closed in parts. The last one is the runner. One from a file (an earlier version read them) also knows when it was (`at`) and what closed
 *  it (`by`: "TP 1", "SL"; "" when the file doesn't say); `auto`: filled in from the file and not changed by hand since. */
export interface Exit { kind: "partial" | "runner"; price: number | null; size: number | null; pnl: number; typed: boolean; ending: Ending; at?: string; by?: string; auto?: boolean }

export interface Trade {
  id: string;
  date: string; time: string;                // "2026-12-03", "13:05" ("" when not known)
  exitTime: string; exitDays: number;        // exitDays: how many days after the entry it was closed
  accountId: string; symbolId: string; tagIds: string[];
  strategyId: string; strategyOther: string; // one of the list, or a name typed for this trade only; both "" = none chosen
  contract: string;                          // "MNQZ2026", "" = worked out from the date
  direction: Side;
  contracts: number | null; entry: number | null; exit: number | null; stop: number | null; target: number | null;
  targets: number[];                         // every take-profit order known, nearest first; the last (furthest) is the Take profit
  rr: number | null;                         // planned risk : reward, only when it was typed in
  risk: number | null;                       // dollars
  ending: Ending; pnlTyped: boolean;         // pnlTyped: an ending was picked, but the amount was typed in
  exits: Exit[];
  pnl: number | null;                        // dollars; null when it isn't known (never guessed)
  result: Result;                            // follows the P/L; from the price move when that isn't known
  rating: number;                            // setup quality, in half stars; 0 = not rated
  reduced: boolean; rules: boolean | null;   // taken at reduced risk; rules followed
  review: boolean;                           // flagged to look at again
  notes: string; other: string;
  images: Shot[];
  answers: Record<string, number>;           // question id -> answer
  check: string;                             // something to look at ("" = nothing)
  fills: StoredFill[];
  source: Source; importId: string;
  created: string; updated: string;          // ISO, UTC
}

export type MissedOutcome = "stopped" | "partial_tp" | "partial_be" | "partial_sl" | "full" | "";
/** A setup that was read but not taken. Never part of the trade stats. */
export interface Missed {
  id: string; date: string; time: string; symbolId: string; strategyId: string; direction: Side;
  entry: number | null; stop: number | null; target: number | null; partial: number | null; share: number | null;   // share: % closed at the partial
  outcome: MissedOutcome; notes: string; images: Shot[]; created: string; updated: string;
}

/** How the journal looks. Kept apart from the journal (per browser), but part of its backup. */
export interface Choices { look: string; mode: string }
export interface Journal { config: Config; trades: Trade[]; missed: Missed[]; choices?: Choices }
