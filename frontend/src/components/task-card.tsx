// Task card for the Board, and the coloured glow variants other cards share.

import { CornerDownRight } from "lucide-react";

import { Avatar } from "@/components/ui/avatar-stack";
import { CriticalLabel, MilestoneIcon, OverdueLabel, ScheduleDay } from "@/components/task-schedule";
import { PriorityBadge } from "@/components/ui/badge";
import type { Task } from "@/lib/tasks";
import { cn } from "@/lib/utils";

export type CardGlow = "violet" | "blue" | "peach" | "pink" | "green" | "none";

export const GLOW_CLASS: Record<CardGlow, string> = {
  violet: "card-glow glow-violet",
  blue: "card-glow glow-blue",
  peach: "card-glow glow-peach",
  pink: "card-glow glow-pink",
  green: "card-glow glow-green",
  none: "",
};

/**
 * One task: key, priority, title, its parent if it's a subtask, owner, progress, estimate, end
 * date, and the critical and overdue marks. `overdue` comes from `isOverdue()` with the project's today.
 * Selecting the title calls `onOpen`. `handle` is the drag handle, for people who can move it.
 */
export function TaskCard({
  task,
  parentTitle,
  estimate,
  overdue = false,
  handle,
  onOpen,
  className,
}: {
  task: Task;
  parentTitle?: string;
  /** Already formatted, such as "3 days"; left out when there isn't one. */
  estimate?: string;
  overdue?: boolean;
  handle?: React.ReactNode;
  onOpen?: () => void;
  className?: string;
}) {
  return (
    <article className={cn("flex flex-col gap-2.5 rounded-2xl bg-card p-3.5 shadow-card", className)}>
      <div className="flex items-center gap-2">
        {handle}
        <span className={cn("font-mono text-xs text-muted-foreground", task.is_critical && "text-critical")}>
          {task.key}
        </span>
        {task.is_critical && <CriticalLabel />}
        {overdue && <OverdueLabel />}
        <PriorityBadge priority={task.priority} className="ml-auto" />
      </div>
      <h3 className="flex items-start gap-1.5 text-sm leading-snug font-semibold">
        {task.kind === "milestone" && <MilestoneIcon className="mt-0.5 text-muted-foreground" />}
        {onOpen ? (
          <button
            type="button"
            onClick={onOpen}
            className="rounded-sm text-left wrap-anywhere hover:underline focus-visible:ring-[3px] focus-visible:ring-ring/50 focus-visible:outline-none"
          >
            {task.title}
          </button>
        ) : (
          <span className="wrap-anywhere">{task.title}</span>
        )}
      </h3>
      {parentTitle && (
        <p className="flex items-start gap-1 text-xs text-muted-foreground">
          <CornerDownRight aria-hidden="true" className="mt-px size-3.5 shrink-0" />
          <span className="wrap-anywhere">
            <span className="sr-only">Subtask of </span>
            {parentTitle}
          </span>
        </p>
      )}
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5 text-xs text-muted-foreground">
        {task.owner ? (
          <span className="flex min-w-0 items-center gap-1.5 text-foreground">
            <span aria-hidden="true">
              <Avatar name={task.owner.full_name} size="sm" className="ring-0" />
            </span>
            <span className="truncate">{task.owner.full_name}</span>
          </span>
        ) : (
          <span>Unassigned</span>
        )}
        {task.subtasks_total > 0 && (
          <span className="rounded-full bg-subtle px-2 tabular-nums">
            {task.subtasks_done}/{task.subtasks_total}
            <span className="sr-only"> subtasks done</span>
          </span>
        )}
        {(estimate || task.scheduled_end) && (
          <span className="ml-auto flex items-center gap-2 tabular-nums">
            {estimate && <span>{estimate}</span>}
            {task.scheduled_end && (
              <span>
                <span className="sr-only">{task.kind === "milestone" ? "On " : "Ends "}</span>
                <ScheduleDay iso={task.scheduled_end} />
              </span>
            )}
          </span>
        )}
      </div>
    </article>
  );
}
