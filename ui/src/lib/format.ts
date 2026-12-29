// Dates, times and sizes in the reader's locale. The API gives dates in UTC.

const day = new Intl.DateTimeFormat(undefined, { day: "numeric", month: "short" });
const dayAndYear = new Intl.DateTimeFormat(undefined, { day: "numeric", month: "short", year: "numeric" });
const monthAndYear = new Intl.DateTimeFormat(undefined, { month: "short", year: "numeric" });
const justYear = new Intl.DateTimeFormat(undefined, { year: "numeric" });
const full = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });
const clock = new Intl.DateTimeFormat(undefined, { timeStyle: "short" });
const whole = new Intl.NumberFormat(undefined);
const short = new Intl.NumberFormat(undefined, { notation: "compact", maximumFractionDigits: 1 });
const percent = new Intl.NumberFormat(undefined, { style: "percent" });

function read(iso: string): Date | null {
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? null : date;
}

/** "2026", in the reader's calendar as the day beside it is, and without its era. */
function yearOf(date: Date): string {
  return justYear.formatToParts(date).find(({ type }) => type === "year")?.value ?? justYear.format(date);
}

/**
 * "14 Nov", with the year when it isn't this one. The years are compared as they are
 * written, with their era: in Japan's calendar 1996 and 2026 are both the 8th of theirs.
 */
export function formatDay(iso: string, now = new Date()): string {
  const date = read(iso);
  if (!date) {
    return "No date";
  }
  return (justYear.format(date) === justYear.format(now) ? day : dayAndYear).format(date);
}

/** "14 Nov 2026" */
export function formatDate(iso: string): string {
  const date = read(iso);
  return date ? dayAndYear.format(date) : "";
}

/** The two lines of a postmark: "29 Dec" and "2026". */
export function formatPostmark(iso: string): { day: string; year: string } {
  const date = read(iso);
  return date ? { day: day.format(date), year: yearOf(date) } : { day: "", year: "" };
}

/** A date with no time of day, such as "2025-03-01", as "Mar 2025". */
export function formatMonth(isoDay: string): string {
  const [year, month] = isoDay.split("-").map(Number);
  return year && month ? monthAndYear.format(new Date(year, month - 1, 1)) : isoDay;
}

/** "14 Nov 2026, 09:14" */
export function formatDateTime(iso: string): string {
  const date = read(iso);
  return date ? full.format(date) : "";
}

/** "today at 09:14" or "on 14 Nov at 09:14" */
export function formatWhen(iso: string, now = new Date()): string {
  const date = read(iso);
  if (!date) {
    return "";
  }
  const time = clock.format(date);
  return date.toDateString() === now.toDateString() ? `today at ${time}` : `on ${formatDay(iso, now)} at ${time}`;
}

/** "Today, 09:14" or "14 Nov, 09:14" */
export function formatStamp(iso: string, now = new Date()): string {
  const date = read(iso);
  if (!date) {
    return "";
  }
  const shown = date.toDateString() === now.toDateString() ? "Today" : formatDay(iso, now);
  return `${shown}, ${clock.format(date)}`;
}

export function formatNumber(value: number): string {
  return whole.format(value);
}

/** "1.2M" */
export function formatCompact(value: number): string {
  return short.format(value);
}

export function formatPercent(part: number, all: number): string {
  return percent.format(all > 0 ? Math.min(1, part / all) : 0);
}

export function formatBytes(bytes: number): string {
  const steps = [
    [1024 ** 3, "gigabyte"],
    [1024 ** 2, "megabyte"],
    [1024, "kilobyte"]
  ] as const;
  const [size, unit] = steps.find(([limit]) => bytes >= limit) ?? [1, "byte"];
  return new Intl.NumberFormat(undefined, { style: "unit", unit, maximumFractionDigits: 1 }).format(bytes / size);
}
