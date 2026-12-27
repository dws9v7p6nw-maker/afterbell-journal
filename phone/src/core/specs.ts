// Futures the journal knows: size of one tick, and what one tick is worth for one contract (dollars).
// Anything not listed has no dollar value until you give it one in Settings > Symbols. Nothing is guessed.
export const SPECS: Record<string, [tick: number, value: number]> = {
  MGC: [0.1, 1], GC: [0.1, 10], SIL: [0.005, 5], SI: [0.005, 25], MNQ: [0.25, 0.5], NQ: [0.25, 5],
  MES: [0.25, 1.25], ES: [0.25, 12.5], MYM: [1, 0.5], YM: [1, 5], M2K: [0.1, 0.5], RTY: [0.1, 5], MCL: [0.01, 1], CL: [0.01, 10],
};
export const SPEC_NAMES: Record<string, string> = {
  MGC: "Micro Gold", GC: "Gold", SIL: "Micro Silver", SI: "Silver", MNQ: "Micro Nasdaq", NQ: "Nasdaq", MES: "Micro S&P 500",
  ES: "S&P 500", MYM: "Micro Dow", YM: "Dow", M2K: "Micro Russell", RTY: "Russell", MCL: "Micro Crude Oil", CL: "Crude Oil",
};
/** Dollars one contract makes when the price moves 1.00. */
export const specPoint = (root: string): number | null =>
  root in SPECS ? Number((SPECS[root][1] / SPECS[root][0]).toFixed(6)) : null;
