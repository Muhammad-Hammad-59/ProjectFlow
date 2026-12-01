// A project's start, target end and projected end dates, for its card and Overview.

import type { Project } from "@/lib/projects";
import { cn } from "@/lib/utils";
import { formatDay } from "@/lib/workspace";

export function ProjectDates({ project, className }: { project: Project; className?: string }) {
  const dates = [
    { label: "Start", value: formatDay(project.start_date) },
    { label: "Target end", value: formatDay(project.target_end_date) },
    {
      label: "Projected end",
      value: project.projected_end_date ? formatDay(project.projected_end_date) : "Not scheduled yet",
    },
  ];
  return (
    <dl className={cn("flex flex-col gap-1", className)}>
      {dates.map(({ label, value }) => (
        <div key={label} className="flex justify-between gap-4">
          <dt className="text-muted-foreground">{label}</dt>
          <dd className="text-right font-medium">{value}</dd>
        </div>
      ))}
    </dl>
  );
}
