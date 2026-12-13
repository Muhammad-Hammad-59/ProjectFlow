// Timeline drawing helpers: day numbers, the visible range, working days for shading and
// snapping, and header segments. Only for drawing: every task date comes from the server, and
// nothing here decides when a task starts or ends.

import type { Project } from "@/lib/projects";
import type { Task } from "@/lib/tasks";
import type { Holiday, Weekday } from "@/lib/workspace";

export type TimelineScale = "days" | "weeks";

/** Pixels per day. */
export const DAY_WIDTH: Record<TimelineScale, number> = { days: 32, weeks: 12 };
/** Pixels per row, shared by the rows and the arrows. */
export const ROW_HEIGHT = 36;

const MS_PER_DAY = 86_400_000;

// ---- days ----

/** "2026-11-02" → a whole number of days, the same in every timezone. */
export function dayNumber(iso: string): number {
  const [y, m, d] = iso.split("-").map(Number);
  return Date.UTC(y, m - 1, d) / MS_PER_DAY;
}

export function isoDay(day: number): string {
  return new Date(day * MS_PER_DAY).toISOString().slice(0, 10);
}

/** Today on this computer, as "YYYY-MM-DD". */
export function todayIso(): string {
  const now = new Date();
  return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}-${String(now.getDate()).padStart(2, "0")}`;
}

/** 1 = Monday ... 7 = Sunday, like the API. */
export function weekday(day: number): Weekday {
  const d = new Date(day * MS_PER_DAY).getUTCDay();
  return (d === 0 ? 7 : d) as Weekday;
}

// ---- the workspace calendar, for shading and snapping ----

export interface TimelineCalendar {
  workingDays: ReadonlySet<Weekday>;
  /** "YYYY-MM-DD" → the holiday's name. */
  holidays: ReadonlyMap<string, string>;
}

export function timelineCalendar(workingDays: readonly Weekday[], holidays: readonly Holiday[]): TimelineCalendar {
  return { workingDays: new Set(workingDays), holidays: new Map(holidays.map((h) => [h.date, h.name])) };
}

export function isWorkingDay(day: number, cal: TimelineCalendar): boolean {
  return cal.workingDays.has(weekday(day)) && !cal.holidays.has(isoDay(day));
}

/**
 * The day `count` working days after `day`, to draw a task's slack after its end. The slack
 * itself comes from the server; this only finds where to stop drawing it.
 */
export function afterWorkingDays(day: number, count: number, cal: TimelineCalendar): number {
  let left = count;
  let current = day;
  // A calendar always has a working weekday, so this ends; the cap guards against bad data.
  for (let guard = 0; left > 0 && guard < 10_000; guard++) {
    current += 1;
    if (isWorkingDay(current, cal)) left -= 1;
  }
  return current;
}

// ---- the visible range ----

export interface TimelineRange {
  first: number; // a Monday
  last: number; // a Sunday
}

/**
 * From the Monday before the project start (or the earliest bar), to the Sunday after the
 * latest of the target, the projected end and every bar, with a little room on both sides.
 */
export function timelineRange(project: Project, tasks: readonly Task[], extraDays: readonly number[]): TimelineRange {
  const starts = [project.start_date, ...tasks.flatMap((t) => (t.scheduled_start ? [t.scheduled_start] : []))];
  const ends = [
    project.target_end_date,
    ...(project.projected_end_date ? [project.projected_end_date] : []),
    ...tasks.flatMap((t) => (t.scheduled_end ? [t.scheduled_end] : [])),
  ];
  const first = Math.min(...starts.map(dayNumber)) - 3;
  const last = Math.max(...ends.map(dayNumber), ...extraDays) + 7;
  return { first: first - (weekday(first) - 1), last: last + (7 - weekday(last)) };
}

export interface HeaderSpan {
  label: string;
  start: number; // index of its first day in the range
  days: number;
}

/** One span per month, cut to the range. */
export function monthSpans(range: TimelineRange): HeaderSpan[] {
  const spans: HeaderSpan[] = [];
  for (let day = range.first; day <= range.last; day++) {
    const date = new Date(day * MS_PER_DAY);
    const label = date.toLocaleDateString("en-GB", { month: "short", year: "numeric", timeZone: "UTC" });
    const last = spans.at(-1);
    if (last && last.label === label) last.days += 1;
    else spans.push({ label, start: day - range.first, days: 1 });
  }
  return spans;
}
