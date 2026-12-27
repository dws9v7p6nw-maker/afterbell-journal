// Contract names: "MNQZ6", "MNQZ26" and "CME_MINI:MNQZ2026" are all December 2026 Micro Nasdaq.
import { specPoint } from "./specs";
import { yearOf } from "./time";

// Dollars per 1.00 point for symbols of your own (Settings > Symbols), on top of the built-in list.
let own: Record<string, number> = {};
export const setOwnPoints = (points: Record<string, number>) => { own = points; };
export const pointValue = (root: string): number | null => (Object.hasOwn(own, root) ? own[root] : specPoint(root));

type Contract = [root: string, month: string, year: number];
const bare = (text: string) => { const t = text.replace(/ /g, "").toUpperCase(); return t.includes(":") ? t.slice(t.indexOf(":") + 1) : t; };

function parse(text: string, near: number): Contract | null {
  const m = /^([A-Z][A-Z0-9]*?)([FGHJKMNQUVXZ])(\d{4}|\d{1,2})$/.exec(bare(text));
  if (!m) return null;
  if (m[3].length === 4) return [m[1], m[2], +m[3]];
  const step = 10 ** m[3].length, base = near - (near % step) + +m[3];   // Z6 in 2026 is 2026, G7 is 2027
  const year = [base - step, base, base + step].sort((a, b) => Math.abs(a - near) - Math.abs(b - near) || b - a)[0];
  return [m[1], m[2], year];
}
/** HK50 and SQ3 look like root + month + year but aren't: only believed for a known root or a near year. */
function believed(text: string, near: number): Contract | null {
  const p = parse(text, near);
  return p && (pointValue(p[0]) != null || (p[0].length >= 2 && Math.abs(p[2] - near) <= 3)) ? p : null;
}

export function symbolRoot(text: string, near = yearOf(Date.now())): string {
  const s = text.replace(/\s+/g, "").toUpperCase().split(":").pop()!.replace(/\d+!$/, "");
  const m = /^([A-Z0-9]{1,6}?)[FGHJKMNQUVXZ](\d{1,2}|\d{4})$/.exec(s);
  return m && (believed(s, near) || !parse(s, near)) ? m[1] : s;
}
/** The stored form of a contract: "MGCZ6" -> "MGCZ2026"; "" if it isn't one. */
export function canonical(text: string, near: number): string { const p = parse(text, near); return p ? p.join("") : ""; }
