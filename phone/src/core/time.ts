// Times. A "wall" time is what a clock on the wall shows, kept as a number: the milliseconds that moment would be
// if the clock were in UTC. The journal stores wall times in its own time zone (Settings > Time zone).

export type Wall = number;
export const DAY = 86_400_000;
const p2 = (n: number) => String(n).padStart(2, "0");

/** A wall time from its parts, or null when there is no such date or time (30 February). */
export function wall(y: number, m: number, d: number, h = 0, mi = 0, s = 0): Wall | null {
  if (y < 1 || y > 9999 || m < 1 || m > 12 || d < 1 || h > 23 || mi > 59 || s > 59) return null;
  const date = new Date(0);
  date.setUTCFullYear(y, m - 1, d);
  date.setUTCHours(h, mi, s, 0);
  return date.getUTCMonth() === m - 1 && date.getUTCDate() === d ? date.getTime() : null;
}
export const yearOf = (w: Wall) => new Date(w).getUTCFullYear();
export const isoDay = (w: Wall): string => {
  const d = new Date(w);
  return `${String(d.getUTCFullYear()).padStart(4, "0")}-${p2(d.getUTCMonth() + 1)}-${p2(d.getUTCDate())}`;
};
export const hhmm = (w: Wall): string => `${p2(new Date(w).getUTCHours())}:${p2(new Date(w).getUTCMinutes())}`;
export function fromIso(text: string): Wall | null {
  const m = /^(\d{4})-(\d\d)-(\d\d)(?:T(\d\d):(\d\d)(?::(\d\d))?)?$/.exec(text);
  return m ? wall(+m[1], +m[2], +m[3], +(m[4] ?? 0), +(m[5] ?? 0), +(m[6] ?? 0)) : null;
}

/** "1:15:01 pm" / "1:15 pm". */
export function fmtClock(w: Wall, seconds = true): string {
  const d = new Date(w), h = d.getUTCHours();
  return `${h % 12 || 12}:${p2(d.getUTCMinutes())}${seconds ? `:${p2(d.getUTCSeconds())}` : ""} ${h < 12 ? "am" : "pm"}`;
}
export const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
  "November", "December"];
const DAYS = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];
/** "13:05" -> "1:05 pm". */
export const fmtTime = (t: string): string => { const w = fromIso(`2000-01-01T${t}`); return w == null ? t : fmtClock(w, false); };
/** "2026-12-03" -> "Thursday 3 December". */
export function dayWords(day: string): string {
  const w = fromIso(day);
  if (w == null) return day;
  const d = new Date(w);
  return `${DAYS[d.getUTCDay()]} ${d.getUTCDate()} ${MONTHS[d.getUTCMonth()]}`;
}
/** "2026-12-03", "10:00" -> "3 Dec 2026, 10:00 am". */
export function momentWords(day: string, time: string): string {
  const w = fromIso(day);
  if (w == null) return day;
  const d = new Date(w);
  return `${d.getUTCDate()} ${MONTHS[d.getUTCMonth()].slice(0, 3)} ${d.getUTCFullYear()}${time ? `, ${fmtTime(time)}` : ""}`;
}

// ---- time zones -----------------------------------------------------------------------------------------------

const formats = new Map<string, Intl.DateTimeFormat>();
const offsets = new Map<string, number>();

export function zoneExists(zone: string): boolean {
  try { new Intl.DateTimeFormat("en-US", { timeZone: zone }); return !!zone; } catch { return false; }
}
export const deviceZone = (): string => Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";

/** Milliseconds a zone is ahead of UTC at a real moment. */
export function offsetAt(zone: string, utc: number): number {
  const quarter = Math.floor(utc / 900_000);            // clocks only ever change on a quarter hour
  const key = `${zone}|${quarter}`;
  const known = offsets.get(key);
  if (known !== undefined) return known;
  let f = formats.get(zone);
  if (!f) {
    f = new Intl.DateTimeFormat("en-US", { timeZone: zone, hourCycle: "h23", year: "numeric", month: "numeric",
      day: "numeric", hour: "numeric", minute: "numeric", second: "numeric", era: "short" });
    formats.set(zone, f);
  }
  const at = quarter * 900_000;
  const part: Record<string, string> = {};
  for (const x of f.formatToParts(at)) part[x.type] = x.value;
  const offset = Date.UTC(+part.year, +part.month - 1, +part.day, +part.hour, +part.minute, +part.second) - at;
  if (offsets.size > 50_000) offsets.clear();
  offsets.set(key, offset);
  return offset;
}

/** The real moment a zone's clock shows this wall time. Twice in a night (clocks going back): the first. Never
 *  (clocks going forward): as if they had not changed yet. */
export function toUtc(w: Wall, zone: string): number {
  const before = offsetAt(zone, w - DAY), after = offsetAt(zone, w + DAY);
  if (offsetAt(zone, w - before) === before) return w - before;
  if (offsetAt(zone, w - after) === after) return w - after;
  return w - before;
}
export const fromUtc = (utc: number, zone: string): Wall => utc + offsetAt(zone, utc);

export const ZONE_NAMES: Record<string, string> = {
  "Australia/Sydney": "Sydney time", UTC: "UTC", "America/New_York": "New York time",
  "America/Chicago": "Chicago time (CME)", "Europe/London": "London time", "Europe/Berlin": "Central European time",
  "Asia/Singapore": "Singapore time", "Asia/Tokyo": "Tokyo time", "America/Los_Angeles": "Los Angeles time",
};
/** "Australia/Perth" -> "Perth time". */
export const zoneName = (zone: string): string =>
  ZONE_NAMES[zone] ?? (zone.includes("/") ? `${zone.split("/").pop()!.replace(/_/g, " ")} time` : zone);
