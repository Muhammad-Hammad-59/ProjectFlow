// Workload API client: each person's planned hours per day, and display helpers. The server
// spreads the hours and decides which cells are over the limit; nothing here works out hours.

import { api } from "@/lib/api";
import type { EstimateUnit, TaskStatus } from "@/lib/tasks";
import { dayNumber, isoDay, weekday } from "@/lib/timeline";

export interface WorkloadDay {
  day: string;
  working: boolean;
  holiday: string | null; // the holiday's name
}

export interface WorkloadCell {
  day: string;
  hours: number;
  over: boolean; // more than the limit; never for unassigned work
}

export interface WorkloadRow {
  user_id: string | null; // null for the Unassigned row
  full_name: string | null;
  cells: WorkloadCell[]; // only days with at least one task
  total: number;
}

export interface WorkloadTask {
  id: string;
  project_id: string;
  key: string;
  title: string;
  owner_id: string | null;
  status: TaskStatus;
  estimate: number;
  estimate_unit: EstimateUnit;
  scheduled_start: string;
  scheduled_end: string;
  hours: { day: string; hours: number }[]; // its hours on each shown day it runs
  this_project: boolean;
}

/** Hours from this project and from other active projects the caller can see; never hidden ones. */
export interface Workload {
  limit: number; // the workspace's hours per day
  start: string;
  end: string;
  days: WorkloadDay[];
  people: WorkloadRow[];
  unassigned: WorkloadRow;
  tasks: WorkloadTask[];
}

export const workloadApi = {
  get: (ws: string, projectId: string, start: string, end: string) =>
    api.get<Workload>(
      `/workspaces/${ws}/projects/${encodeURIComponent(projectId)}/workload?start=${start}&end=${end}`,
    ),
};

// ---- the shown weeks ----

/** How many weeks the view shows at a time. */
export const WEEKS = 4;

/** The Monday of the week that `iso` is in. */
export function mondayOf(iso: string): string {
  const day = dayNumber(iso);
  return isoDay(day - (weekday(day) - 1));
}

/** The shown range from a Monday: `WEEKS` whole weeks, Monday to Sunday. */
export function weeksFrom(monday: string, shift = 0): { start: string; end: string } {
  const first = dayNumber(monday) + shift * 7 * WEEKS;
  return { start: isoDay(first), end: isoDay(first + 7 * WEEKS - 1) };
}

// ---- words ----

/** 8 → "8", 6.67 → "6.7": at most one decimal. */
export function formatHours(hours: number): string {
  return String(Math.round(hours * 10) / 10);
}

/** A `?week=` value from a link, as the Monday of its week, or null if it isn't a usable date. */
export function weekFromParam(value: string | string[] | undefined): string | null {
  if (typeof value !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return null;
  if (value < "2000-01-03" || value > "2100-12-31" || Number.isNaN(dayNumber(value))) return null;
  return mondayOf(value);
}

// ---- one cell ----

export interface CellTask {
  task: WorkloadTask;
  hours: number; // its hours on that day
}

/** The tasks behind one person's cell (null for Unassigned), most hours first. */
export function cellTasks(data: Workload, userId: string | null, day: string): CellTask[] {
  return data.tasks
    .filter((t) => t.owner_id === userId && (userId !== null || t.this_project))
    .flatMap((task) => task.hours.filter((h) => h.day === day).map((h) => ({ task, hours: h.hours })))
    .sort((a, b) => b.hours - a.hours || a.task.key.localeCompare(b.task.key));
}
