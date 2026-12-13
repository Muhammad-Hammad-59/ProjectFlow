// The red "ends late" warning under the project header, shown while the projected end is after
// the target end date.

import { TriangleAlert } from "lucide-react";

import type { Project } from "@/lib/projects";
import { lateLabel } from "@/lib/scheduling";

export function LateWarning({ project }: { project: Project }) {
  if (project.late_by_days === null || !project.projected_end_date) return null;
  return (
    <div role="note" className="flex items-center gap-2.5 rounded-lg bg-critical-soft px-3.5 py-3 font-medium text-critical">
      <TriangleAlert aria-hidden="true" className="size-4 shrink-0" />
      <span>
        <span className="sr-only">Late: </span>
        {lateLabel(project.projected_end_date, project.late_by_days, project.target_end_date)}
      </span>
    </div>
  );
}
