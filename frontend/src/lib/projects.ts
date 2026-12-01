// Projects API client: types for projects and their managers, projectsApi calls, and the project key rules.

import { api } from "@/lib/api";
import { stripAccents } from "@/lib/utils";

export interface ProjectManager {
  user_id: string;
  full_name: string;
}

export interface Project {
  id: string;
  key: string;
  name: string;
  description: string | null;
  start_date: string; // YYYY-MM-DD
  target_end_date: string;
  /** Null until the project is scheduled. */
  projected_end_date: string | null;
  archived_at: string | null;
  version: number;
  managers: ProjectManager[];
  /** Whether you can edit, archive or restore it. Only decides what to show; the server checks every change. */
  can_manage: boolean;
}

export interface ProjectCreate {
  name: string;
  key: string;
  description: string;
  start_date: string;
  target_end_date: string;
}

/** Send the `version` you loaded, plus only the fields to change. The key can't be changed. */
export type ProjectUpdate = Pick<Project, "version"> & Partial<Omit<ProjectCreate, "key">>;

/** Only the fields that differ from `project`. Empty if nothing changed. */
export function changedFields(
  project: Project,
  values: Omit<ProjectCreate, "key">,
): Omit<ProjectUpdate, "version"> {
  const changes: Omit<ProjectUpdate, "version"> = {};
  // The server trims text, so extra spaces at either end aren't a change.
  if (values.name.trim() !== project.name) changes.name = values.name;
  if (values.description.trim() !== (project.description ?? "")) changes.description = values.description;
  if (values.start_date !== project.start_date) changes.start_date = values.start_date;
  if (values.target_end_date !== project.target_end_date) changes.target_end_date = values.target_end_date;
  return changes;
}

function projectsPath(ws: string): string {
  return `/workspaces/${ws}/projects`;
}

/** The id can come from the page address, so it's encoded. */
function projectPath(ws: string, id: string): string {
  return `${projectsPath(ws)}/${encodeURIComponent(id)}`;
}

export const projectsApi = {
  /** Either the active projects or the archived ones, sorted by name. */
  list: (ws: string, archived: boolean) => api.get<Project[]>(`${projectsPath(ws)}?archived=${archived}`),
  get: (ws: string, id: string) => api.get<Project>(projectPath(ws, id)),
  create: (ws: string, body: ProjectCreate) => api.post<Project>(projectsPath(ws), body),
  update: (ws: string, id: string, body: ProjectUpdate) => api.patch<Project>(projectPath(ws, id), body),
  archive: (ws: string, id: string) => api.post<Project>(`${projectPath(ws, id)}/archive`),
  restore: (ws: string, id: string) => api.post<Project>(`${projectPath(ws, id)}/restore`),
  assignManager: (ws: string, id: string, userId: string) =>
    api.put<Project>(`${projectPath(ws, id)}/managers/${userId}`),
  removeManager: (ws: string, id: string, userId: string) =>
    api.delete(`${projectPath(ws, id)}/managers/${userId}`),
};

// ---- Project key ----

/** Matches the server's key rule. */
export const PROJECT_KEY_PATTERN = "[A-Z][A-Z0-9]{1,9}";

/** "Website Redesign" → "WR", "Website" → "WEB". Empty if that doesn't make a valid key. */
export function suggestKey(name: string): string {
  const words = stripAccents(name)
    .toUpperCase()
    .replace(/['’]/g, "") // "Sara's app" is two words, not three
    .split(/[^A-Z0-9]+/)
    .filter(Boolean);
  const key = words.length > 1 ? words.map((word) => word[0]).join("").slice(0, 10) : (words[0] ?? "").slice(0, 3);
  return new RegExp(`^${PROJECT_KEY_PATTERN}$`).test(key) ? key : "";
}
