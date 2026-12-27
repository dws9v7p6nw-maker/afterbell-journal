// Numbers and words, written the same way everywhere in the app.

/** Rounds like the PC app: to the nearest, and an exact tie to the even digit. */
export function round(value: number, places = 0): number {
  if (!Number.isFinite(value)) return value;
  const text = Math.abs(value).toFixed(60);              // the exact decimal value of this number
  const dot = text.indexOf(".");
  const rest = text.slice(dot + 1 + places);
  let out = Number(Math.abs(value).toFixed(places));
  if (/^50*$/.test(rest)) {
    const kept = text.slice(0, dot) + text.slice(dot + 1, dot + 1 + places);
    const up = BigInt(kept) + (BigInt(kept) % 2n);       // to the even neighbour
    const s = up.toString().padStart(places + 1, "0");
    out = Number(places ? `${s.slice(0, -places)}.${s.slice(-places)}` : s);
  }
  return value < 0 ? -out : out;
}

/** A price or amount with every digit kept: 29875.25 -> "29875.25". */
export const fmtNum = (v: number): string => v.toFixed(10).replace(/0+$/, "").replace(/\.$/, "");

const grouped = (v: number) => Math.abs(v).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

/** "$122.00"; signed adds a plus or a minus. */
export function money(v: number, signed = false): string {
  const text = `$${grouped(v)}`;
  return round(v, 2) < 0 ? `−${text}` : signed && round(v, 2) > 0 ? `+${text}` : text;
}

/** "1,220.50" / "−30.00": a P/L figure where the colour already says which way. */
export const plain = (v: number): string => (round(v, 2) < 0 ? "−" : "") + grouped(v);

export const fmtR = (r: number): string => `${r < -0.005 ? "−" : r > 0.005 ? "+" : ""}${Math.abs(r).toFixed(2)}R`;

export const many = (n: number, word: string, more = `${word}s`): string => `${n} ${n === 1 ? word : more}`;

export const capital = (s: string): string => s.charAt(0).toUpperCase() + s.slice(1).toLowerCase();

/** A reason as a sentence: the first letter big, a full stop at the end. */
export const sentence = (s: string): string => (s ? s[0].toUpperCase() + s.slice(1) + (/[.!?]$/.test(s) ? "" : ".") : "");

/** A number typed by a person ("25,600.50"), or null. */
export function typedNumber(text: string): number | null {
  const t = text.trim().replace(/−/g, "-").replace(/[$\s]/g, "");
  if (!/^[-+]?(\d{1,3}(,\d{3})+|\d+)?(\.\d*)?$/.test(t) || !/\d/.test(t)) return null;
  const n = Number(t.replace(/,/g, ""));
  return Number.isFinite(n) ? n : null;
}
