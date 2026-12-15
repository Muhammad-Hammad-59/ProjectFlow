"use client";

// One clicked Workload cell: whose day it is, its total against the limit, and the tasks behind it
// with their hours that day. Shown inline under the grid, never as a second dialog. A task in this
// project opens the task panel at its owner (to reassign) or its start date (to move it, with the
// usual preview); one in another project links to that project's Workload for the same week.

import { X } from "lucide-react";
import Link from "next/link";
import { useEffect, useRef } from "react";

import type { PanelFocus } from "@/components/task-panel";
import { Button, buttonVariants } from "@/components/ui/button";
import { cellTasks, formatHours, mondayOf, type Workload } from "@/lib/workload";
import { formatDay } from "@/lib/workspace";
import { cn } from "@/lib/utils";

export interface DayCell {
  userId: string | null; // null for Unassigned
  day: string;
}

export function WorkloadDay({
  cell,
  name,
  data,
  editable,
  onOpen,
  onClose,
}: {
  cell: DayCell;
  name: string;
  data: Workload;
  editable: boolean;
  onOpen: (taskId: string, focus: PanelFocus | null) => void;
  onClose: () => void;
}) {
  const heading = useRef<HTMLHeadingElement>(null);
  // Keyboard and screen-reader users land on the list they asked for.
  useEffect(() => {
    heading.current?.focus();
  }, [cell.userId, cell.day]);

  const items = cellTasks(data, cell.userId, cell.day);
  const total = items.reduce((sum, i) => sum + i.hours, 0);
  const row = cell.userId === null ? data.unassigned : data.people.find((r) => r.user_id === cell.userId);
  const over = row?.cells.find((c) => c.day === cell.day)?.over ?? false;

  return (
    <section
      id="workload-day"
      aria-labelledby="workload-day-title"
      className={cn("flex flex-col gap-3 rounded-2xl border bg-card p-4 shadow-card", over ? "border-critical" : "border-border")}
    >
      <div className="flex items-start justify-between gap-3">
        <div className="flex flex-col gap-0.5">
          <h2 id="workload-day-title" ref={heading} tabIndex={-1} className="font-medium outline-none">
            {name}, {formatDay(cell.day)}
          </h2>
          {items.length > 0 && (
            <p className={cn("text-sm", over ? "font-medium text-critical" : "text-muted-foreground")}>
              {cell.userId === null
                ? `${formatHours(total)} hours with no owner`
                : `${formatHours(total)} of ${formatHours(data.limit)} hours${over ? `: ${formatHours(total - data.limit)} over` : ""}`}
            </p>
          )}
        </div>
        <Button variant="ghost" size="icon" aria-label="Close the day" onClick={onClose}>
          <X />
        </Button>
      </div>

      {items.length === 0 ? (
        <p className="text-sm text-muted-foreground">No work left on this day.</p>
      ) : (
        <ul className="flex flex-col divide-y divide-border">
          {items.map(({ task, hours }) => (
            <li key={task.id} className="flex flex-wrap items-center gap-x-3 gap-y-2 py-2">
              <span className="shrink-0 font-mono text-xs text-muted-foreground">{task.key}</span>
              <span className="min-w-0 flex-1 truncate text-sm">{task.title}</span>
              <span className="shrink-0 text-sm tabular-nums">
                {formatHours(hours)} h
                {task.estimate === 0 && <span className="text-muted-foreground"> (no estimate)</span>}
              </span>
              <span className="flex shrink-0 gap-2">
                {!task.this_project ? (
                  <Link
                    href={`/projects/${task.project_id}/workload?week=${mondayOf(cell.day)}`}
                    className={buttonVariants({ variant: "outline", size: "sm" })}
                  >
                    Open its project<span className="sr-only"> for {task.key}</span>
                  </Link>
                ) : editable ? (
                  <>
                    <Button variant="outline" size="sm" onClick={() => onOpen(task.id, "owner")}>
                      Reassign<span className="sr-only"> {task.key}</span>
                    </Button>
                    <Button variant="outline" size="sm" onClick={() => onOpen(task.id, "start")}>
                      Move<span className="sr-only"> {task.key}</span>
                    </Button>
                  </>
                ) : (
                  <Button variant="outline" size="sm" onClick={() => onOpen(task.id, null)}>
                    Open<span className="sr-only"> {task.key}</span>
                  </Button>
                )}
              </span>
            </li>
          ))}
        </ul>
      )}

      {editable && items.some((i) => i.task.this_project) && (
        <p className="text-xs text-muted-foreground">
          Reassign changes the owner. Move sets &ldquo;Don&apos;t start before&rdquo;, and shows what else moves before saving.
        </p>
      )}
    </section>
  );
}
