"use client";

// Before and after for a change that moves dates (an estimate, a task's kind, the project's start),
// shown inside the task panel or project form instead of a second dialog. Save sends the normal
// edit; Discard keeps the form's values so they can be changed again.

import { useEffect, useId, useRef } from "react";

import { Button } from "@/components/ui/button";
import { lateLabel, type MovedTask, type Preview } from "@/lib/scheduling";
import { formatShortDay } from "@/lib/workspace";

const SHOWN = 8; // moved tasks listed before "and N more"

export function SchedulePreview({
  preview,
  onSave,
  onDiscard,
}: {
  preview: Preview;
  onSave: () => void;
  onDiscard: () => void;
}) {
  const id = useId();
  const saveButton = useRef<HTMLButtonElement>(null);
  // Move focus here, so keyboard and screen reader users know a question was asked.
  useEffect(() => saveButton.current?.focus(), []);

  const { moved } = preview;
  const late = preview.new_late_by_days;
  const end = preview.new_project_end;
  return (
    <div
      role="alertdialog"
      aria-labelledby={`${id}-title`}
      aria-describedby={`${id}-body`}
      className="grid min-w-0 gap-3 rounded-lg bg-subtle p-4"
    >
      <p id={`${id}-title`} className="font-semibold">
        Save this change?
      </p>
      <div id={`${id}-body`} className="grid gap-2">
        <p>
          {moved.length === 1 ? "1 task moves. " : `${moved.length} tasks move. `}
          {endSentence(preview)}
        </p>
        {end && late !== null ? (
          <p className="rounded-md bg-critical-soft px-3 py-2 font-medium text-critical">
            {lateLabel(end, late, preview.new_target_end_date)}
          </p>
        ) : (
          preview.late_by_days !== null && <p className="font-medium">It would no longer end after the target.</p>
        )}
      </div>
      {moved.length > 0 && (
        <ul aria-label="Tasks that move" className="grid gap-1.5 text-sm">
          {moved.slice(0, SHOWN).map((m) => (
            <MovedRow key={m.id} task={m} />
          ))}
          {moved.length > SHOWN && <li className="text-muted-foreground">and {moved.length - SHOWN} more</li>}
        </ul>
      )}
      <div className="flex flex-wrap gap-2">
        <Button ref={saveButton} type="button" onClick={onSave}>
          Save
        </Button>
        <Button type="button" variant="outline" onClick={onDiscard}>
          Discard
        </Button>
      </div>
    </div>
  );
}

function endSentence(p: Preview): string {
  if (!p.new_project_end) return "Nothing would take any time yet.";
  const after = formatShortDay(p.new_project_end);
  if (p.new_project_end === p.project_end) return `The project still ends ${after}.`;
  if (!p.project_end) return `The project would end ${after}.`;
  return `The project would end ${after} instead of ${formatShortDay(p.project_end)}.`;
}

function span(start: string, end: string): string {
  return start === end ? formatShortDay(end) : `${formatShortDay(start)} – ${formatShortDay(end)}`;
}

function MovedRow({ task }: { task: MovedTask }) {
  const change = task.is_critical === task.was_critical ? null : task.is_critical ? "Now critical" : "No longer critical";
  return (
    <li className="grid gap-0.5">
      <span className="flex min-w-0 items-baseline gap-2">
        <span className="shrink-0 font-mono text-xs text-muted-foreground">{task.key}</span>
        <span className="min-w-0 wrap-anywhere">{task.title}</span>
        {change && (
          <span className={task.is_critical ? "shrink-0 text-xs font-medium text-critical" : "shrink-0 text-xs text-muted-foreground"}>
            {change}
          </span>
        )}
      </span>
      <span className="text-xs text-muted-foreground tabular-nums">
        {span(task.old_start, task.old_end)} <span aria-hidden="true">→</span>
        <span className="sr-only">moves to</span> <span className="text-foreground">{span(task.new_start, task.new_end)}</span>
      </span>
    </li>
  );
}
