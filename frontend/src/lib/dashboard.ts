// Dashboard API client: types that mirror app/dashboard/schemas.py, and the words they need.
// Display only: the server decides which tasks count, which are overdue, and what "today" is.

import { api } from "@/lib/api";
import type { TaskStatus } from "@/lib/tasks";

export interface Progress {
  done: number;
  total: number; // tasks without subtasks that aren't deleted, milestones included
}

export interface OverdueTask {
  id: string;
  number: number;
  title: string;
  owner_id: string | null;
  owner_name: string | null;
  scheduled_end: string;
  days_late: number; // working days after its end, up to today; 0 on a weekend just after it
}

/** One row of tasks per person. `user_id` null is Unassigned. */
export interface PersonCount {
  user_id: string | null;
  full_name: string | null;
  open: number;
  overdue: number;
  done: number;
}

export interface ProjectDashboard {
  today: string;
  progress: Progress;
  by_status: Record<TaskStatus, number>;
  overdue_count: number;
  overdue: OverdueTask[]; // the 20 that ended first
  people: PersonCount[];
  all_done: boolean;
}

export interface ProjectSummary {
  id: string;
  key: string;
  name: string;
  progress: Progress;
  overdue_count: number;
  projected_end_date: string | null;
  target_end_date: string;
  late_by_days: number | null;
}

export interface MyTask {
  id: string;
  project_id: string;
  key: string;
  title: string;
  status: TaskStatus;
  scheduled_end: string | null;
  overdue: boolean;
}

/** Only active projects the caller can see. */
export interface WorkspaceDashboard {
  today: string;
  projects: ProjectSummary[];
  my_open_count: number;
  my_overdue_count: number;
  my_tasks: MyTask[]; // the 10 that end first
}

export const dashboardApi = {
  project: (ws: string, projectId: string) =>
    api.get<ProjectDashboard>(`/workspaces/${ws}/projects/${encodeURIComponent(projectId)}/dashboard`),
  workspace: (ws: string) => api.get<WorkspaceDashboard>(`/workspaces/${ws}/dashboard`),
};

/** Whole percent, rounded down so 99.6% never shows as 100% before everything is done. */
export function percentDone({ done, total }: Progress): number {
  return total === 0 ? 0 : Math.floor((done / total) * 100);
}

/** "7 of 12 done (58%)", or "No tasks yet". */
export function progressLabel(progress: Progress): string {
  if (progress.total === 0) return "No tasks yet";
  return `${progress.done} of ${progress.total} done (${percentDone(progress)}%)`;
}
