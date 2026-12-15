// Notifications for the bell: types mirroring app/notifications/schemas.py, the API, and the
// sentence and link for each one. The server decides who gets what and what they may see.

import { api } from "@/lib/api";
import { formatShortDay } from "@/lib/workspace";

export type NotificationType =
  | "task_assigned"
  | "mentioned"
  | "predecessor_late"
  | "task_overdue"
  | "project_late"
  | "invited"
  | "role_changed"
  | "task_moved"
  | "invite_accepted";

interface TaskRef {
  id: string;
  number: number;
  title: string;
}

export interface NotificationItem {
  id: string;
  type: NotificationType;
  created_at: string;
  read_at: string | null;
  /** Null for the system (the daily late check), or someone since deleted. */
  actor: { id: string; full_name: string } | null;
  project: { id: string; key: string; name: string } | null;
  task: TaskRef | null;
  comment_id: string | null;
  /** predecessor_late: the late task, unless it was deleted. */
  waits_for: TaskRef | null;
  data: Record<string, unknown>;
}

export interface Inbox {
  unread: number;
  /** The latest 20, newest first. */
  items: NotificationItem[];
}

const base = (ws: string) => `/workspaces/${ws}/notifications`;

export const notificationsApi = {
  inbox: (ws: string) => api.get<Inbox>(base(ws)),
  unread: (ws: string) => api.get<{ unread: number }>(`${base(ws)}/unread`),
  read: (ws: string, id: string) => api.post<void>(`${base(ws)}/${encodeURIComponent(id)}/read`),
  readAll: (ws: string) => api.post<void>(`${base(ws)}/read-all`),
};

/** How often the bell asks for the unread count while the tab is visible. */
export const CHECK_EVERY_MS = 60_000;

// ---- words ----

/** "WEB-12 Build" */
function taskName(n: NotificationItem, task: TaskRef | null = n.task): string {
  if (!task) return "a task";
  return n.project ? `${n.project.key}-${task.number} ${task.title}` : task.title;
}

const A_ROLE: Record<string, string> = {
  admin: "an admin",
  manager: "a manager",
  member: "a member",
  viewer: "a viewer",
};

function text(value: unknown): string {
  return typeof value === "string" ? value : "";
}

function day(value: unknown): string {
  const iso = text(value);
  return iso ? formatShortDay(iso) : "";
}

/** The sentence for one notification, as in Plan F section F2. */
export function notificationText(n: NotificationItem): string {
  const who = n.actor?.full_name ?? "Someone";
  const d = n.data;
  switch (n.type) {
    case "task_assigned":
      return `${who} assigned you ${taskName(n)}`;
    case "mentioned":
      return `${who} mentioned you on ${taskName(n)}`;
    case "task_moved": {
      const others = Number(d.count ?? 1) - 1;
      const more = others > 0 ? ` and ${others} other ${others === 1 ? "task" : "tasks"} of yours` : "";
      const first = others > 0 && n.task && n.project ? `${n.project.key}-${n.task.number}` : "It";
      return `${who}'s change moved ${taskName(n)}${more}. ${first} now ends ${day(d.new_end)}.`;
    }
    case "predecessor_late": {
      const late = n.waits_for ? taskName(n, n.waits_for) : "A task it waits for";
      return `${late} was due ${day(d.due)} and isn't done. ${taskName(n)} waits for it.`;
    }
    case "role_changed": {
      const role = A_ROLE[text(d.new)] ?? text(d.new);
      if (n.project) {
        return d.old
          ? `${who} made you ${role} in ${n.project.key}`
          : `${who} added you to ${n.project.key} as ${role}`;
      }
      return `${who} changed your workspace role to ${text(d.new)}`;
    }
    case "invite_accepted":
      return `${who} accepted your invite and joined as ${A_ROLE[text(d.role)] ?? text(d.role)}`;
    default:
      return n.project ? `Update in ${n.project.key}` : "Update";
  }
}

/** Where opening it goes: a task's panel in the List, the project, or the Team page. */
export function notificationLink(n: NotificationItem): string {
  if (n.project && n.task) {
    const list = `/projects/${encodeURIComponent(n.project.id)}/list?task=${encodeURIComponent(n.task.id)}`;
    return n.type === "mentioned" ? `${list}&at=comments` : list;
  }
  if (n.project) return `/projects/${encodeURIComponent(n.project.id)}`;
  return "/team";
}

/** The badge's number: "9+" above 9. The button's label always says the real count. */
export function badgeCount(unread: number): string {
  return unread > 9 ? "9+" : String(unread);
}
