// Scheduling API client: previews of what a change would do to the plan, before saving it, and
// the words for the late warning.

import { api } from "@/lib/api";
import type { EstimateUnit, TaskKind } from "@/lib/tasks";
import { formatShortDay } from "@/lib/workspace";

export interface MovedTask {
  id: string;
  key: string;
  title: string;
  old_start: string;
  old_end: string;
  new_start: string;
  new_end: string;
  was_critical: boolean;
  is_critical: boolean;
}

/** Before and after. Ends are null while nothing takes time; late gaps are null unless late. */
export interface Preview {
  project_end: string | null;
  new_project_end: string | null;
  target_end_date: string;
  new_target_end_date: string;
  late_by_days: number | null; // working days after the target
  new_late_by_days: number | null;
  moved: MovedTask[]; // tasks whose start or end would change, by new start
  critical_changed: boolean;
}

/** Only the fields that move dates. Leave a field out for no change; a null start date clears it. */
export interface TaskPreviewBody {
  estimate?: number;
  estimate_unit?: EstimateUnit;
  kind?: TaskKind;
  start_no_earlier_than?: string | null;
}

function projectPath(ws: string, projectId: string): string {
  return `/workspaces/${ws}/projects/${encodeURIComponent(projectId)}`;
}

/** Nothing is saved or locked. They check the same rules as the save, so a refusal comes early. */
export const previewApi = {
  task: (ws: string, projectId: string, taskId: string, body: TaskPreviewBody) =>
    api.post<Preview>(`${projectPath(ws, projectId)}/tasks/${encodeURIComponent(taskId)}/preview`, body),
  /** A new start date. The target is sent too, because the late warning depends on it. */
  project: (ws: string, projectId: string, body: { start_date: string; target_end_date: string }) =>
    api.post<Preview>(`${projectPath(ws, projectId)}/preview`, body),
};

/** The estimate, unit, kind and start date among `changes`, or null if none of them changes. */
export function scheduleChanges(changes: TaskPreviewBody): TaskPreviewBody | null {
  const body: TaskPreviewBody = {};
  if (changes.estimate !== undefined) body.estimate = changes.estimate;
  if (changes.estimate_unit !== undefined) body.estimate_unit = changes.estimate_unit;
  if (changes.kind !== undefined) body.kind = changes.kind;
  if (changes.start_no_earlier_than !== undefined) body.start_no_earlier_than = changes.start_no_earlier_than;
  return Object.keys(body).length > 0 ? body : null;
}

/**
 * Whether to ask before saving. Not when only the edited task itself moves and the project's
 * end, late gap and critical path stay the same: then there's nothing to warn about.
 */
export function needsPreview(preview: Preview, editedTaskId?: string): boolean {
  return (
    preview.new_project_end !== preview.project_end ||
    preview.new_late_by_days !== preview.late_by_days ||
    preview.critical_changed ||
    preview.moved.some((m) => m.id !== editedTaskId)
  );
}

/** "1 working day", "3 working days". */
export function workingDays(n: number): string {
  return `${n} working ${n === 1 ? "day" : "days"}`;
}

/** "Ends Fri 18 Dec, 4 working days after the target (Mon 14 Dec)." */
export function lateLabel(end: string, lateBy: number, target: string): string {
  return `Ends ${formatShortDay(end)}, ${workingDays(lateBy)} after the target (${formatShortDay(target)}).`;
}

/**
 * Null if the saved plan ends where the preview said. Someone may have changed the project
 * while the preview was open; the save always uses the plan as it is then.
 */
export function planChangedMessage(preview: Preview, projectedEnd: string | null): string | null {
  if (projectedEnd === preview.new_project_end) return null;
  return projectedEnd
    ? `The plan changed while you were deciding. The project now ends ${formatShortDay(projectedEnd)}.`
    : "The plan changed while you were deciding.";
}
