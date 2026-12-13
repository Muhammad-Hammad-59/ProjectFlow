"use client";

// Moving Timeline bars. A drag (mouse, finger or pen), or Left and Right on a focused bar, picks a
// new "don't start before" day; dropping asks the server what that would do (the same preview as an
// estimate change), shows it when something else moves, and saves with the task's version from
// when the move started. The bar can't go before its predecessors end or the project starts: that
// limit is only a guide, and the server decides. While a move is open, the tasks on screen don't
// change, so a reload can't move bars under the pointer.

import { useLayoutEffect, useRef, useState } from "react";

import { SchedulePreview } from "@/components/schedule-preview";
import type { useTaskView } from "@/components/task-view";
import { errorMessage } from "@/lib/api";
import { useWorkspace } from "@/lib/auth";
import { useProject } from "@/lib/project-context";
import { needsPreview, planChangedMessage, previewApi, type Preview } from "@/lib/scheduling";
import { tasksApi, type Task } from "@/lib/tasks";
import { dayNumber, isWorkingDay, isoDay, type TimelineCalendar } from "@/lib/timeline";
import { formatDay } from "@/lib/workspace";

type TaskView = ReturnType<typeof useTaskView>;

/** A move in progress: the task as it was when it started, and its days. A milestone's day is its date. */
export interface BarMove {
  task: Task;
  origin: number; // the day it starts on now
  day: number; // the day it would start on
  min: number; // the earliest day it can go to, as far as this page knows
  via: "pointer" | "keys";
}

type Phase = "idle" | "moving" | "checking" | "asking" | "saving";

const DRAG_THRESHOLD = 4; // pixels before a press becomes a drag, so a tap still opens the task
const MAX_STEPS = 400; // how far to look for a working day; a calendar always has one each week

/** A task's bar can move if it has dates and no subtasks (a parent follows its subtasks). */
export function canMove(task: Task): boolean {
  return task.subtasks_total === 0 && task.scheduled_start !== null && task.scheduled_end !== null;
}

function originDay(task: Task): number {
  return dayNumber(task.kind === "milestone" ? task.scheduled_end! : task.scheduled_start!);
}

export function useBarMoves({
  view,
  cal,
  w,
  editable,
}: {
  view: TaskView;
  cal: TimelineCalendar;
  w: number;
  editable: boolean;
}) {
  const ws = useWorkspace();
  const { project } = useProject();
  const [frozen, setFrozen] = useState<Task[] | null>(null); // the tasks shown while a move is open
  const [move, setMoveState] = useState<BarMove | null>(null);
  const moveRef = useRef<BarMove | null>(null); // the same, for event handlers that outlive a render
  const [phase, setPhase] = useState<Phase>("idle");
  const [preview, setPreview] = useState<Preview | null>(null);
  const [status, setStatus] = useState(""); // read out by screen readers
  const pointer = useRef<{ id: number; x: number; moved: boolean } | null>(null);

  const shown = frozen ?? view.tasks;

  function setMove(next: BarMove | null) {
    moveRef.current = next;
    setMoveState(next);
  }

  // Leaving the page cancels a move. A save already sent still finishes.
  useLayoutEffect(
    () => () => {
      moveRef.current = null;
      pointer.current = null;
      setMoveState(null);
      setFrozen(null);
      setPreview(null);
      setPhase("idle");
      setStatus("");
    },
    [],
  );

  // ---- days ----

  function nextWorkingDay(day: number, step: 1 | -1): number {
    let d = day;
    for (let i = 0; i < MAX_STEPS && !isWorkingDay(d, cal); i++) d += step;
    return d;
  }

  /** After its latest predecessor ends (a milestone: on that day), else the project's first working day. */
  function minDay(task: Task, tasks: readonly Task[]): number {
    const ends = task.waits_for.flatMap((id) => {
      const end = tasks.find((t) => t.id === id)?.scheduled_end;
      return end ? [dayNumber(end)] : [];
    });
    const day = ends.length > 0 ? Math.max(...ends) + (task.kind === "milestone" ? 0 : 1) : dayNumber(project.start_date);
    return nextWorkingDay(day, 1);
  }

  function snap(day: number, m: BarMove, last: number): number {
    const d = nextWorkingDay(Math.max(day, m.min), 1);
    return Math.min(d, last);
  }

  function describe(m: BarMove): string {
    const what = m.task.kind === "milestone" ? "on" : "starts";
    const limit = m.day === m.min && m.day < m.origin ? " That's as early as it can go." : "";
    return `${m.task.key} ${what} ${formatDay(isoDay(m.day))}.${limit}`;
  }

  // ---- the flow ----

  function begin(task: Task, via: BarMove["via"]) {
    const tasks = view.tasks ?? [];
    view.startChange();
    setFrozen(tasks);
    const origin = originDay(task);
    setMove({ task, origin, day: origin, min: minDay(task, tasks), via });
    setPhase("moving");
  }

  function focusBar(id: string) {
    document.querySelector<HTMLElement>(`[data-bar="${CSS.escape(id)}"]`)?.focus();
  }

  function end(refocus: boolean) {
    const id = moveRef.current?.task.id;
    pointer.current = null;
    setMove(null);
    setFrozen(null);
    setPreview(null);
    setPhase("idle");
    if (refocus && id) requestAnimationFrame(() => focusBar(id));
  }

  function cancel() {
    const m = moveRef.current;
    if (m?.via === "keys") setStatus(`Move cancelled. ${m.task.key} stays where it was.`);
    end(m?.via === "keys");
  }

  function failed(err: unknown, task: Task) {
    view.setError({ title: `Couldn't move ${task.key}`, body: errorMessage(err) });
    view.refused(err);
    end(true);
  }

  async function drop() {
    const m = moveRef.current;
    if (!m || m.day === m.origin) {
      cancel();
      return;
    }
    setPhase("checking");
    let result: Preview;
    try {
      result = await previewApi.task(ws.id, project.id, m.task.id, { start_no_earlier_than: isoDay(m.day) });
    } catch (err) {
      failed(err, m.task);
      return;
    }
    if (moveRef.current !== m) return; // the page was left meanwhile
    if (needsPreview(result, m.task.id)) {
      setPreview(result);
      setPhase("asking");
    } else {
      await save(m);
    }
  }

  /** `agreed` is the preview the user said yes to, to say if the plan changed meanwhile. */
  async function save(m: BarMove, agreed?: Preview) {
    setPhase("saving");
    setPreview(null);
    const iso = isoDay(m.day);
    try {
      const saved = await tasksApi.update(ws.id, project.id, m.task.id, {
        version: m.task.version,
        start_no_earlier_than: iso,
      });
      const latest = view.saved(saved, `${saved.key} doesn't start before ${formatDay(iso)} now.`);
      end(true);
      if (agreed) {
        const message = planChangedMessage(agreed, (await latest)?.projected_end_date ?? null);
        if (message) view.setNotice(message);
      }
    } catch (err) {
      failed(err, m.task);
    }
  }

  // ---- what a bar needs ----

  /** Handlers and attributes for a bar, or null if it can't move (a viewer, a parent, no dates). */
  function barProps(task: Task, last: number) {
    if (!editable || !canMove(task)) return null;
    const busy = phase !== "idle" && moveRef.current?.task.id !== task.id;
    const props: React.HTMLAttributes<HTMLElement> & { "data-bar": string } = {
      "data-bar": task.id,
      role: "button",
      tabIndex: 0,
      "aria-describedby": "timeline-move-help",
      onPointerDown(e) {
        if (busy || phase !== "idle" || e.button !== 0) return;
        e.currentTarget.setPointerCapture(e.pointerId);
        pointer.current = { id: e.pointerId, x: e.clientX, moved: false };
        begin(task, "pointer");
      },
      onPointerMove(e) {
        const p = pointer.current;
        const m = moveRef.current;
        if (!p || p.id !== e.pointerId || !m) return;
        const dx = e.clientX - p.x;
        if (Math.abs(dx) > DRAG_THRESHOLD) p.moved = true;
        if (!p.moved) return;
        const day = snap(m.origin + Math.round(dx / w), m, last);
        if (day !== m.day) setMove({ ...m, day });
      },
      onPointerUp(e) {
        const p = pointer.current;
        if (!p || p.id !== e.pointerId) return;
        pointer.current = null;
        if (!p.moved) {
          end(false);
          view.openPanel(task.id); // a tap or click opens the task, as for viewers
          return;
        }
        drop();
      },
      onPointerCancel() {
        if (pointer.current) cancel();
      },
      onKeyDown(e) {
        const m = moveRef.current;
        if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
          if (busy || (phase !== "idle" && m?.via !== "keys")) return;
          e.preventDefault();
          if (phase === "idle") begin(task, "keys");
          const current = moveRef.current!;
          const step = e.key === "ArrowRight" ? 1 : -1;
          const next = nextWorkingDay(current.day + step, step);
          const day = next < current.min ? current.min : Math.min(next, last);
          const moved = { ...current, day };
          setMove(moved);
          setStatus(describe(moved));
        } else if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          if (phase === "idle") view.openPanel(task.id);
          else if (m?.via === "keys") drop();
        } else if (e.key === "Escape" && m?.via === "keys" && phase === "moving") {
          e.preventDefault();
          cancel();
        }
      },
      onBlur() {
        if (moveRef.current?.via === "keys" && phase === "moving") cancel();
      },
    };
    return props;
  }

  const questionFor = move && preview && (
    <div className="grid gap-2">
      <p className="text-sm">
        <span className="font-mono text-xs text-muted-foreground">{move.task.key}</span> {move.task.title}:{" "}
        don&apos;t start before {formatDay(isoDay(move.day))}.
      </p>
      <SchedulePreview
        preview={preview}
        onSave={() => {
          const m = moveRef.current;
          if (m) save(m, preview);
        }}
        onDiscard={() => {
          end(true);
          view.setNotice("Nothing was saved.");
        }}
      />
    </div>
  );

  return {
    /** The tasks to draw: frozen while a move is open. */
    tasks: shown,
    move,
    phase,
    barProps,
    question: questionFor,
    status,
  };
}
