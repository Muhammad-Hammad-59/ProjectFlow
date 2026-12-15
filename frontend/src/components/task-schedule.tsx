// Small pieces that show a task's calculated schedule: dates, slack, the critical mark and the
// milestone diamond. The List, the task panel and the Board cards share them.

import { Clock, Diamond } from "lucide-react";

import type { Task } from "@/lib/tasks";
import { cn } from "@/lib/utils";
import { formatDay, formatShortDay } from "@/lib/workspace";

/** A short date with the full one in a tooltip, or "—" before the project is scheduled. */
export function ScheduleDay({ iso, className }: { iso: string | null; className?: string }) {
  if (!iso) return <span className={cn("text-muted-foreground", className)}>—</span>;
  return (
    <time dateTime={iso} title={formatDay(iso)} className={cn("whitespace-nowrap tabular-nums", className)}>
      {formatShortDay(iso)}
    </time>
  );
}

/** "3 days", "1 day" or "—". */
export function slackLabel(task: Task): string {
  if (task.slack_days === null) return "—";
  return `${task.slack_days} ${task.slack_days === 1 ? "day" : "days"}`;
}

/** Red text, never colour alone: any delay to this task moves the project's end. */
export function CriticalLabel({ className }: { className?: string }) {
  return (
    <span
      title="On the critical path: any delay moves the project's end"
      className={cn(
        "inline-flex items-center rounded-full bg-critical-soft px-2 text-xs font-medium whitespace-nowrap text-critical",
        className,
      )}
    >
      Critical
    </span>
  );
}

/** Past its end and not Done (`isOverdue()`). A word and an icon, never colour alone. */
export function OverdueLabel({ className }: { className?: string }) {
  return (
    <span
      title="Not done, and its end date has passed"
      className={cn(
        "inline-flex items-center gap-1 rounded-full bg-warning-soft px-2 text-xs font-medium whitespace-nowrap text-warning",
        className,
      )}
    >
      <Clock aria-hidden="true" className="size-3" />
      Overdue
    </span>
  );
}

/** The milestone diamond, with its name for screen readers. */
export function MilestoneIcon({ className }: { className?: string }) {
  return (
    <>
      <Diamond aria-hidden="true" className={cn("size-3.5 shrink-0 fill-current", className)} />
      <span className="sr-only">Milestone: </span>
    </>
  );
}

/**
 * A task's dates, slack and critical mark, under its title in the task panel. A parent's dates
 * run from its first subtask's start to its last one's end.
 */
export function ScheduleSummary({ task, isParent }: { task: Task; isParent: boolean }) {
  if (!task.scheduled_start || !task.scheduled_end) {
    return <p className="text-xs text-muted-foreground">Not scheduled yet.</p>;
  }
  const item = "flex flex-col gap-0.5";
  const label = "text-xs text-muted-foreground";
  return (
    <dl className="flex flex-wrap items-end gap-x-6 gap-y-2 text-sm">
      {task.kind === "milestone" ? (
        <div className={item}>
          <dt className={label}>Date</dt>
          <dd>
            <ScheduleDay iso={task.scheduled_end} />
          </dd>
        </div>
      ) : (
        <>
          <div className={item}>
            <dt className={label}>{isParent ? "Starts (first subtask)" : "Starts"}</dt>
            <dd>
              <ScheduleDay iso={task.scheduled_start} />
            </dd>
          </div>
          <div className={item}>
            <dt className={label}>{isParent ? "Ends (last subtask)" : "Ends"}</dt>
            <dd>
              <ScheduleDay iso={task.scheduled_end} />
            </dd>
          </div>
        </>
      )}
      <div className={item}>
        <dt className={label}>Slack</dt>
        <dd className="flex items-center gap-2 tabular-nums">
          {slackLabel(task)}
          {task.is_critical && <CriticalLabel />}
        </dd>
      </div>
    </dl>
  );
}
