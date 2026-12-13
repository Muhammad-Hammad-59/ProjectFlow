// How one task is drawn on the Timeline (a bar, a parent's summary bar or a milestone's
// diamond, plus its slack, and the date it's being moved to), and the key under the chart.

import { Pin } from "lucide-react";

import type { BarBox } from "@/components/timeline-arrows";
import type { Task } from "@/lib/tasks";
import { ROW_HEIGHT } from "@/lib/timeline";
import { cn } from "@/lib/utils";

export const MILESTONE = 14; // the diamond's width

/** Red bars also get stripes, so the critical path never depends on colour alone. */
export const STRIPES = "repeating-linear-gradient(135deg, transparent 0 5px, color-mix(in oklch, var(--card) 35%, transparent) 5px 8px)";

/** Handlers and attributes that let a bar move (see `useBarMoves()`), or null if it can't. */
export type MoveProps = React.HTMLAttributes<HTMLElement> & { "data-bar": string };

export function Bar({
  task,
  box,
  isParent,
  slackRight,
  title,
  onOpen,
  move,
  moving,
}: {
  task: Task;
  box: BarBox;
  isParent: boolean;
  slackRight: number | null;
  title: string;
  onOpen: () => void;
  move: MoveProps | null;
  /** The date it's being moved to, shown above it, or null when it isn't moving. */
  moving: string | null;
}) {
  // For viewers the row's button is the way in for the keyboard; the bar is a larger target for
  // the mouse. Editors can also focus a bar that moves, and move it with the arrow keys.
  const common = cn(
    "absolute",
    task.status === "done" && !moving && "opacity-50",
    move
      ? cn(
          "touch-none focus-visible:ring-[3px] focus-visible:ring-ring/60 focus-visible:outline-none",
          moving ? "z-10 cursor-grabbing shadow-pop ring-2 ring-brand" : "cursor-grab",
        )
      : "cursor-pointer",
  );
  // A move opens the task itself on a tap, so the bar only needs onClick when it can't move.
  const handlers = move ? { ...move, "aria-label": title } : { onClick: onOpen };
  const tag = moving && (
    <span
      aria-hidden="true"
      className="pointer-events-none absolute z-20 -translate-x-1/2 rounded-md bg-popover px-1.5 py-0.5 text-xs font-medium whitespace-nowrap text-popover-foreground shadow-pop"
      style={{ left: (box.left + box.right) / 2, top: -6 }}
    >
      {moving}
    </span>
  );
  if (task.kind === "milestone") {
    return (
      <>
        {tag}
        <div
          title={title}
          {...handlers}
          className={cn(common, "rotate-45 rounded-[2px]", task.is_critical ? "bg-critical" : "bg-foreground")}
          style={{ left: box.left + 2, top: ROW_HEIGHT / 2 - 5, width: MILESTONE - 4, height: MILESTONE - 4 }}
        />
      </>
    );
  }
  if (isParent) {
    return (
      <div
        title={title}
        onClick={onOpen}
        className={cn(common, "rounded-sm", task.is_critical ? "bg-critical" : "bg-foreground/55")}
        style={{ left: box.left, width: box.right - box.left, top: ROW_HEIGHT / 2 - 3, height: 6 }}
      />
    );
  }
  return (
    <>
      {slackRight !== null && !moving && (
        <div
          title={title}
          className={cn("absolute rounded-r-sm border border-l-0 border-dashed border-slack-border bg-slack", task.status === "done" && "opacity-50")}
          style={{ left: box.right, width: slackRight - box.right, top: ROW_HEIGHT / 2 - 4, height: 8 }}
        />
      )}
      {tag}
      <div
        title={title}
        {...handlers}
        className={cn(common, "rounded-md", task.is_critical ? "bg-critical" : "bg-slack-border")}
        style={{
          left: box.left + 1,
          width: Math.max(box.right - box.left - 2, 4),
          top: ROW_HEIGHT / 2 - 10,
          height: 20,
          backgroundImage: task.is_critical ? STRIPES : undefined,
        }}
      />
    </>
  );
}

export function Legend({ late }: { late: boolean }) {
  const item = "flex items-center gap-1.5";
  return (
    <ul aria-label="Key" className="flex flex-wrap gap-x-5 gap-y-2 text-xs text-muted-foreground">
      <li className={item}>
        <span aria-hidden="true" className="h-3 w-6 rounded-sm bg-slack-border" />
        Task
      </li>
      <li className={item}>
        <span aria-hidden="true" className="h-3 w-6 rounded-sm bg-critical" style={{ backgroundImage: STRIPES }} />
        Critical path (red, striped)
      </li>
      <li className={item}>
        <span aria-hidden="true" className="h-2 w-6 rounded-sm border border-dashed border-slack-border bg-slack" />
        Slack
      </li>
      <li className={item}>
        <span aria-hidden="true" className="h-1.5 w-6 rounded-sm bg-foreground/55" />
        Task with subtasks
      </li>
      <li className={item}>
        <span aria-hidden="true" className="size-2.5 rotate-45 rounded-[2px] bg-foreground" />
        Milestone
      </li>
      <li className={item}>
        <Pin aria-hidden="true" className="size-3" />
        Has a &ldquo;don&apos;t start before&rdquo; date
      </li>
      <li className={item}>
        <span aria-hidden="true" className="h-3 w-0.5 bg-brand" />
        Today
      </li>
      <li className={item}>
        <span aria-hidden="true" className="h-3 border-l-2 border-dashed border-foreground/60" />
        Target
      </li>
      <li className={item}>
        <span aria-hidden="true" className={cn("h-3 border-l-2", late ? "border-critical" : "border-success")} />
        Projected end{late ? " (late)" : ""}
      </li>
      <li className={item}>
        <span aria-hidden="true" className="h-3 w-3 rounded-sm bg-foreground/5 ring-1 ring-border" />
        Weekend or holiday
      </li>
    </ul>
  );
}
