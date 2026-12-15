// Activity API client and words: types that mirror app/activity/schemas.py, the three feeds,
// grouping rows of one change, and one sentence per row. Display only: the server decides which
// rows the caller may see, and comment text is never in the log.

import { api } from "@/lib/api";
import { PRIORITY_LABEL, STATUS_LABEL, type Priority, type TaskStatus } from "@/lib/tasks";
import { WEEKDAYS, formatShortDay } from "@/lib/workspace";

export interface ActivityItem {
  id: number;
  request_id: string | null; // rows sharing it are one change
  created_at: string;
  actor_id: string | null; // null: a deleted account
  entity_type: string;
  entity_id: string;
  action: string;
  task_id: string | null;
  changes: Record<string, unknown>;
}

export interface FeedTask {
  number: number;
  title: string;
  deleted: boolean;
}

export interface Feed {
  items: ActivityItem[]; // newest first
  people: Record<string, string>; // id → name; a missing id is a deleted account
  tasks: Record<string, FeedTask>;
  next_before: number | null;
}

function page(before?: number | null): string {
  return before ? `?before=${before}` : "";
}

export const activityApi = {
  project: (ws: string, projectId: string, before?: number | null) =>
    api.get<Feed>(`/workspaces/${ws}/projects/${encodeURIComponent(projectId)}/activity${page(before)}`),
  task: (ws: string, projectId: string, taskId: string, before?: number | null) =>
    api.get<Feed>(
      `/workspaces/${ws}/projects/${encodeURIComponent(projectId)}/tasks/${encodeURIComponent(taskId)}/activity${page(before)}`,
    ),
  /** Admins only: settings, holidays, roles and invites. */
  workspace: (ws: string, before?: number | null) => api.get<Feed>(`/workspaces/${ws}/activity${page(before)}`),
};

/** An older page added to the end. Names from both pages are kept. */
export function mergeFeeds(newer: Feed, older: Feed): Feed {
  const seen = new Set(newer.items.map((i) => i.id));
  return {
    items: [...newer.items, ...older.items.filter((i) => !seen.has(i.id))],
    people: { ...newer.people, ...older.people },
    tasks: { ...newer.tasks, ...older.tasks },
    next_before: older.next_before,
  };
}

// ---- groups ----

export interface ActivityGroup {
  key: string;
  actorId: string | null;
  createdAt: string; // the newest row's
  rows: ActivityItem[]; // what was changed, oldest first
  moved: ActivityItem[]; // `rescheduled` rows: the dates that followed
}

/**
 * Rows of one change (same `request_id`) become one entry, where its newest row was. A page can
 * split a change; grouping the merged pages joins it again.
 */
export function groupByRequest(items: readonly ActivityItem[]): ActivityGroup[] {
  const groups: ActivityGroup[] = [];
  const byRequest = new Map<string, ActivityGroup>();
  for (const item of items) {
    let group = item.request_id ? byRequest.get(item.request_id) : undefined;
    if (!group) {
      group = { key: item.request_id ?? `row-${item.id}`, actorId: item.actor_id, createdAt: item.created_at, rows: [], moved: [] };
      groups.push(group);
      if (item.request_id) byRequest.set(item.request_id, group);
    }
    (item.action === "rescheduled" ? group.moved : group.rows).unshift(item);
  }
  return groups;
}

// ---- words ----

export interface ActivityNames {
  feed: Feed;
  projectKey: string | null; // for task keys such as WEB-12
}

export function personName(id: string | null | undefined, names: ActivityNames): string {
  if (!id) return "Deleted user";
  return names.feed.people[id] ?? "a deleted user";
}

export function taskName(id: unknown, names: ActivityNames): string {
  const task = typeof id === "string" ? names.feed.tasks[id] : undefined;
  if (!task) return "a task";
  const key = names.projectKey ? `${names.projectKey}-${task.number} ` : "";
  return `${key}${task.title}${task.deleted ? " (deleted)" : ""}`;
}

/** `{old, new}` from an "updated" row, or a plain value from a "created" one as `new`. */
function change(value: unknown): { old: unknown; new: unknown } {
  if (value && typeof value === "object" && !Array.isArray(value) && "new" in value) {
    return value as { old: unknown; new: unknown };
  }
  return { old: undefined, new: value };
}

function day(value: unknown): string {
  return typeof value === "string" && value ? formatShortDay(value.slice(0, 10)) : "none";
}

function days(value: unknown): string {
  if (!Array.isArray(value)) return "none";
  return WEEKDAYS.filter((w) => value.includes(w.day)).map((w) => w.short).join(", ") || "none";
}

function list(ids: unknown, names: ActivityNames): string {
  return Array.isArray(ids) ? ids.map((id) => personName(String(id), names)).join(", ") : "";
}

const quoted = (v: unknown) => `“${String(v ?? "")}”`;

/** One phrase per changed field of a task, project or workspace. Unknown fields stay general. */
function fieldPhrase(field: string, value: unknown, names: ActivityNames): string {
  const c = change(value);
  switch (field) {
    case "title":
    case "name":
      return `renamed it from ${quoted(c.old)} to ${quoted(c.new)}`;
    case "description":
      return c.new ? "changed the description" : "cleared the description";
    case "owner_id":
      return c.new ? `assigned it to ${personName(String(c.new), names)}` : "unassigned it";
    case "status":
      return `moved it to ${STATUS_LABEL[c.new as TaskStatus] ?? c.new}`;
    case "priority":
      return `set the priority to ${PRIORITY_LABEL[c.new as Priority] ?? c.new}`;
    case "estimate":
      return `changed the estimate from ${c.old || "none"} to ${c.new || "none"}`;
    case "estimate_unit":
      return `changed the estimate's unit to ${c.new}`;
    case "kind":
      return c.new === "milestone" ? "made it a milestone" : "made it a task";
    case "start_no_earlier_than":
      return c.new ? `set it not to start before ${day(c.new)}` : "cleared its start date";
    case "start_date":
      return `changed the start date from ${day(c.old)} to ${day(c.new)}`;
    case "target_end_date":
      return `changed the target end date from ${day(c.old)} to ${day(c.new)}`;
    case "slug":
      return `changed the web address from ${quoted(c.old)} to ${quoted(c.new)}`;
    case "working_days":
      return `changed the working days from ${days(c.old)} to ${days(c.new)}`;
    case "hours_per_day":
      return `changed the hours per day from ${c.old} to ${c.new}`;
    case "timezone":
      return `changed the time zone from ${c.old} to ${c.new}`;
    default:
      return `changed ${field.replaceAll("_", " ")}`;
  }
}

function fields(changes: Record<string, unknown>, names: ActivityNames, skip: readonly string[] = []): string {
  const parts = Object.entries(changes)
    .filter(([f]) => !skip.includes(f))
    .map(([f, v]) => fieldPhrase(f, v, names));
  return parts.join(", ");
}

function taskPhrase(item: ActivityItem, names: ActivityNames): string {
  const name = taskName(item.entity_id, names);
  const c = item.changes;
  switch (item.action) {
    case "created": {
      const what = c.kind === "milestone" ? "milestone" : c.parent_id ? "subtask" : "task";
      const parent = c.parent_id ? ` under ${taskName(c.parent_id, names)}` : "";
      return `created the ${what} ${name}${parent}`;
    }
    case "deleted":
      return `deleted ${name}`;
    case "moved":
      return "status" in c
        ? `moved ${name} to ${STATUS_LABEL[change(c.status).new as TaskStatus]}`
        : `reordered ${name} in its column`;
    case "rescheduled":
      return `${name}: ${movedDates(item)}`;
    default:
      return `changed ${name}: ${fields(c, names)}`;
  }
}

/** "Thu 10 Dec → Fri 11 Dec", or with the start too when only it moved. */
export function movedDates(item: ActivityItem): string {
  const end = change(item.changes.scheduled_end);
  const start = change(item.changes.scheduled_start);
  if (end.old === undefined && end.new === undefined) return `starts ${day(start.old)} → ${day(start.new)}`;
  if (!end.old) return `scheduled to end ${day(end.new)}`;
  return `ends ${day(end.old)} → ${day(end.new)}`;
}

function projectPhrase(item: ActivityItem, names: ActivityNames): string {
  const c = item.changes;
  switch (item.action) {
    case "created":
      return "created the project";
    case "archived":
      return "archived the project";
    case "unarchived":
      return "restored the project";
  }
  if ("person" in c) {
    const person = change(c.person);
    const role = change(c.role);
    const who = personName(String(person.new ?? person.old), names);
    if (!role.old) return `added ${who} to the project as ${role.new}`;
    if (!role.new) return `removed ${who} from the project`;
    return `changed ${who}'s project role from ${role.old} to ${role.new}`;
  }
  return `changed the project: ${fields(c, names)}`;
}

function linkPhrase(item: ActivityItem, names: ActivityNames): string {
  const waits = taskName(item.changes.successor, names);
  const first = taskName(item.changes.predecessor, names);
  return item.action === "deleted"
    ? `removed a link: ${waits} no longer waits for ${first}`
    : `made ${waits} wait for ${first}`;
}

function commentPhrase(item: ActivityItem, names: ActivityNames): string {
  const on = taskName(item.task_id, names);
  const mentions = change(item.changes.mentions);
  const newly = Array.isArray(mentions.new) ? mentions.new.filter((id) => !(Array.isArray(mentions.old) && mentions.old.includes(id))) : [];
  const mentioning = newly.length ? `, mentioning ${list(newly, names)}` : "";
  if (item.action === "created") return `commented on ${on}${mentioning}`;
  if (item.action === "deleted") return `deleted a comment on ${on}`;
  return `edited a comment on ${on}${mentioning}`;
}

function workspacePhrase(item: ActivityItem, names: ActivityNames): string {
  const c = item.changes;
  const person = personName(item.entity_id, names);
  switch (item.entity_type) {
    case "workspace":
      return item.action === "created" ? `created the workspace ${quoted(c.name)}` : `changed the workspace: ${fields(c, names)}`;
    case "holiday":
      return `${item.action === "deleted" ? "removed" : "added"} the holiday ${quoted(c.name)} (${day(c.date)})`;
    case "membership":
      if (item.action === "created") return `joined the workspace as ${c.role}`;
      if (item.action === "deleted") return `removed ${person} from the workspace`;
      return `changed ${person}'s workspace role from ${change(c.role).old} to ${change(c.role).new}`;
    case "invitation":
      if (item.action === "created") return `invited ${c.email} as ${c.role}`;
      if (c.reason === "revoked") return `revoked the invite for ${c.email}`;
      if (c.reason === "replaced") return `replaced the invite for ${c.email}`;
      return "renewed an invite";
    default:
      return `${item.action} a ${item.entity_type.replaceAll("_", " ")}`;
  }
}

/** What one row says, without who did it: "created the task WEB-2 Build". */
export function activityText(item: ActivityItem, names: ActivityNames): string {
  switch (item.entity_type) {
    case "task":
      return taskPhrase(item, names);
    case "dependency":
      return linkPhrase(item, names);
    case "comment":
      return commentPhrase(item, names);
    case "project":
      return projectPhrase(item, names);
    default:
      return workspacePhrase(item, names);
  }
}
