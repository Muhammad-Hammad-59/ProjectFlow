// Tasks API client: types that mirror the task schemas, tasksApi calls, and the helpers the
// List, Board and task panel share (who can edit, the Done rule, estimates, sorting and filters).

import { PRIORITY_LABEL, STATUS_LABEL, type Priority, type TaskStatus } from "@/components/ui/badge";
import { api } from "@/lib/api";
import type { Project } from "@/lib/projects";
import { stripAccents } from "@/lib/utils";

export { PRIORITY_LABEL, STATUS_LABEL, type Priority, type TaskStatus };

export type EstimateUnit = "hours" | "days";
/** A milestone is a point in time: it takes no days and has no estimate. */
export type TaskKind = "task" | "milestone";

/** In their logical order, for sorting and dropdowns. */
export const STATUSES: readonly TaskStatus[] = ["todo", "in_progress", "in_review", "done"];
export const PRIORITIES: readonly Priority[] = ["low", "medium", "high", "urgent"];

export interface Task {
  id: string;
  number: number;
  key: string; // such as WEB-24
  parent_id: string | null;
  title: string;
  description: string | null;
  owner: { user_id: string; full_name: string } | null;
  status: TaskStatus;
  priority: Priority;
  estimate: number; // 0 means there isn't one
  estimate_unit: EstimateUnit;
  /** Card order in its column. Compare with < and >, never localeCompare, to match the server. */
  position: string;
  subtasks_total: number;
  subtasks_done: number;
  kind: TaskKind;
  // Worked out by the server after every change that moves dates; null only until the
  // project is first recalculated. A parent shows its subtasks' summary.
  scheduled_start: string | null;
  scheduled_end: string | null;
  slack_days: number | null; // working days it can slip without moving the project's end
  is_critical: boolean;
  /** "Don't start before" (YYYY-MM-DD), set by dragging its timeline bar; null if not set. */
  start_no_earlier_than: string | null;
  waits_for: string[]; // ids of the tasks it can't start before
  version: number;
}

export interface TaskCreate {
  title: string;
  description?: string;
  parent_id?: string;
  owner_id?: string;
  status?: TaskStatus;
  priority?: Priority;
  estimate?: number;
  estimate_unit?: EstimateUnit;
  kind?: TaskKind;
}

/**
 * Send the `version` you loaded, plus only the fields to change. A null owner unassigns the
 * task. `close_subtasks` is only used when a parent moves to Done.
 */
export interface TaskUpdate {
  version: number;
  title?: string;
  description?: string;
  owner_id?: string | null;
  status?: TaskStatus;
  priority?: Priority;
  estimate?: number;
  estimate_unit?: EstimateUnit;
  kind?: TaskKind;
  /** "Don't start before" (YYYY-MM-DD); null clears it. Only for tasks without subtasks. */
  start_no_earlier_than?: string | null;
  close_subtasks?: boolean;
}

/** `after_id`: the card it goes after. Null means the top of the column; leave it out for the end. */
export interface TaskMove {
  version: number;
  status: TaskStatus;
  after_id?: string | null;
  close_subtasks?: boolean;
}

function tasksPath(ws: string, projectId: string): string {
  return `/workspaces/${ws}/projects/${encodeURIComponent(projectId)}/tasks`;
}

function taskPath(ws: string, projectId: string, id: string): string {
  return `${tasksPath(ws, projectId)}/${encodeURIComponent(id)}`;
}

export const tasksApi = {
  /** Every task and subtask that isn't deleted, in card order. */
  list: (ws: string, projectId: string) => api.get<Task[]>(tasksPath(ws, projectId)),
  get: (ws: string, projectId: string, id: string) => api.get<Task>(taskPath(ws, projectId, id)),
  create: (ws: string, projectId: string, body: TaskCreate) => api.post<Task>(tasksPath(ws, projectId), body),
  update: (ws: string, projectId: string, id: string, body: TaskUpdate) =>
    api.patch<Task>(taskPath(ws, projectId, id), body),
  move: (ws: string, projectId: string, id: string, body: TaskMove) =>
    api.post<Task>(`${taskPath(ws, projectId, id)}/move`, body),
  /** Also deletes its subtasks. */
  remove: (ws: string, projectId: string, id: string) => api.delete(taskPath(ws, projectId, id)),
};

/** "Task waits for predecessor". Both recalculate the project's dates. */
export const linksApi = {
  /** Returns the waiting task with its new dates. A loop, a parent or a duplicate gives 409. */
  add: (ws: string, projectId: string, taskId: string, predecessorId: string) =>
    api.post<Task>(`${taskPath(ws, projectId, taskId)}/links`, { predecessor_id: predecessorId }),
  remove: (ws: string, projectId: string, taskId: string, predecessorId: string) =>
    api.delete(`${taskPath(ws, projectId, taskId)}/links/${encodeURIComponent(predecessorId)}`),
};

/** Opens the task's panel in the List (`?task=`); the List clears the query once it opens. */
export function taskLink(projectId: string, taskId: string): string {
  return `/projects/${encodeURIComponent(projectId)}/list?task=${encodeURIComponent(taskId)}`;
}

// ---- rules ----

/**
 * Whether to show task controls. Uses the role in this project, never the workspace role:
 * a workspace member can be a viewer here. The server checks every change.
 */
export function canEditTasks(project: Project): boolean {
  return project.my_role !== "viewer" && project.archived_at === null;
}

/** A parent can only be Done when these are too. List, Board and the panel ask before closing them. */
export function openSubtasks(task: Task, tasks: readonly Task[]): Task[] {
  return tasks.filter((t) => t.parent_id === task.id && t.status !== "done");
}

/**
 * Whether a saved "don't start before" date is what holds the task back. Only compares dates the
 * server sent (never works out a date): the date matters when it's after the project start and
 * every task this one waits for ends before it.
 */
export function heldByStartDate(task: Task, tasks: readonly Task[], projectStart: string): boolean {
  const day = task.start_no_earlier_than;
  if (!day || !task.scheduled_start || day <= projectStart) return false;
  return task.waits_for.every((id) => {
    const end = tasks.find((t) => t.id === id)?.scheduled_end;
    return !end || end < day;
  });
}

/**
 * Open, without subtasks, and ending before `today` (the project's `today`, from the server).
 * The same rule as the dashboard's count. A parent isn't marked: its subtasks are.
 */
export function isOverdue(task: Task, today: string): boolean {
  return task.status !== "done" && task.subtasks_total === 0 && task.scheduled_end !== null && task.scheduled_end < today;
}

// ---- estimates ----

function subtasksOf(task: Task, tasks: readonly Task[]): Task[] {
  return tasks.filter((t) => t.parent_id === task.id);
}

/** In hours, for sorting. A parent with subtasks uses their total. */
export function estimateHours(task: Task, tasks: readonly Task[], hoursPerDay: number): number {
  const subs = subtasksOf(task, tasks);
  if (subs.length > 0) return subs.reduce((sum, t) => sum + estimateHours(t, tasks, hoursPerDay), 0);
  return task.estimate * (task.estimate_unit === "days" ? hoursPerDay : 1);
}

function amount(value: number, unit: EstimateUnit): string {
  const n = Math.round(value * 100) / 100;
  return `${n} ${n === 1 ? unit.slice(0, -1) : unit}`;
}

/** "3 days", "4 hours", or "—" for none. A parent shows its subtasks' totals: "3 days + 4 hours". */
export function estimateLabel(task: Task, tasks: readonly Task[]): string {
  if (task.kind === "milestone") return "Milestone";
  const subs = subtasksOf(task, tasks);
  if (subs.length === 0) return task.estimate > 0 ? amount(task.estimate, task.estimate_unit) : "—";
  const total = (unit: EstimateUnit) =>
    subs.filter((t) => t.estimate_unit === unit).reduce((sum, t) => sum + t.estimate, 0);
  const parts = (["days", "hours"] as const).filter((u) => total(u) > 0).map((u) => amount(total(u), u));
  return parts.length > 0 ? parts.join(" + ") : "—";
}

// ---- sorting and filters ----

export type SortKey = "key" | "title" | "status" | "owner" | "priority" | "estimate" | "start" | "end" | "slack";

export interface TaskSort {
  key: SortKey;
  descending: boolean;
}

export interface TaskFilters {
  text: string;
  /** "overdue" keeps open tasks that ended before today (`isOverdue()`). */
  status: TaskStatus | "overdue" | "";
  /** A user id, "none" for unassigned, or "" for anyone. */
  owner: string;
  priority: Priority | "";
}

export const NO_FILTERS: TaskFilters = { text: "", status: "", owner: "", priority: "" };

export function hasFilters(filters: TaskFilters): boolean {
  return Object.values(filters).some((v) => v.trim() !== "");
}

function normalise(text: string): string {
  return stripAccents(text).toLowerCase().trim();
}

function matches(task: Task, filters: TaskFilters, today: string): boolean {
  const text = normalise(filters.text);
  if (text && !normalise(task.title).includes(text) && !task.key.toLowerCase().includes(text)) return false;
  if (filters.status === "overdue") {
    if (!isOverdue(task, today)) return false;
  } else if (filters.status && task.status !== filters.status) return false;
  if (filters.priority && task.priority !== filters.priority) return false;
  if (filters.owner === "none") return task.owner === null;
  return !filters.owner || task.owner?.user_id === filters.owner;
}

function comparator(sort: TaskSort, tasks: readonly Task[], hoursPerDay: number) {
  const compare = (a: Task, b: Task): number => {
    switch (sort.key) {
      case "key":
        return a.number - b.number;
      case "title":
        return a.title.localeCompare(b.title);
      case "status":
        return STATUSES.indexOf(a.status) - STATUSES.indexOf(b.status);
      case "priority":
        return PRIORITIES.indexOf(a.priority) - PRIORITIES.indexOf(b.priority);
      case "estimate":
        return estimateHours(a, tasks, hoursPerDay) - estimateHours(b, tasks, hoursPerDay);
      case "owner":
        return (a.owner?.full_name ?? "").localeCompare(b.owner?.full_name ?? "");
      case "start":
        return (a.scheduled_start ?? "").localeCompare(b.scheduled_start ?? "");
      case "end":
        return (a.scheduled_end ?? "").localeCompare(b.scheduled_end ?? "");
      case "slack":
        return (a.slack_days ?? 0) - (b.slack_days ?? 0);
    }
  };
  return (a: Task, b: Task): number => {
    // Unassigned tasks, and tasks not scheduled yet, stay last either way.
    const missing = (t: Task) => (sort.key === "owner" ? t.owner : scheduleValue(t, sort.key)) === null;
    if (missing(a) !== missing(b)) return missing(a) ? 1 : -1;
    const result = compare(a, b) * (sort.descending ? -1 : 1);
    return result || a.number - b.number;
  };
}

function scheduleValue(task: Task, key: SortKey): string | number | null | undefined {
  if (key === "start") return task.scheduled_start;
  if (key === "end") return task.scheduled_end;
  if (key === "slack") return task.slack_days;
  return undefined;
}

export interface TaskRow {
  task: Task;
  isSubtask: boolean;
  /** Shown only because one of its subtasks matches the filters. */
  dimmed: boolean;
}

/**
 * Top-level tasks, each followed by its subtasks. Sorting applies within each level.
 * `today` (the project's) is only needed for the Overdue filter.
 */
export function buildRows(
  tasks: readonly Task[],
  sort: TaskSort,
  filters: TaskFilters,
  hoursPerDay: number,
  today = "",
): TaskRow[] {
  const byOrder = comparator(sort, tasks, hoursPerDay);
  const ids = new Set(tasks.map((t) => t.id));
  // A subtask whose parent isn't loaded (it changed meanwhile) is shown at the top level.
  const top = tasks.filter((t) => t.parent_id === null || !ids.has(t.parent_id)).sort(byOrder);
  const rows: TaskRow[] = [];
  for (const task of top) {
    const subs = subtasksOf(task, tasks)
      .filter((t) => matches(t, filters, today))
      .sort(byOrder);
    const own = matches(task, filters, today);
    if (!own && subs.length === 0) continue;
    rows.push({ task, isSubtask: false, dimmed: !own });
    rows.push(...subs.map((t) => ({ task: t, isSubtask: true, dimmed: false })));
  }
  return rows;
}
