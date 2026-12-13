"use client";

// The project's Timeline (Gantt) view: one row per task, with bars on a calendar of days,
// weekends and holidays shaded, today, the target and the projected end marked, arrows between
// linked tasks and the critical path in red. Clicking a task opens the task panel. All dates
// come from the server; lib/timeline.ts only turns them into positions.

import { CornerDownRight, Pin, Plus } from "lucide-react";
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";

import { EmptyState } from "@/components/empty-state";
import { LoadError } from "@/components/load-error";
import { Bar, Legend, MILESTONE } from "@/components/timeline-bars";
import { useBarMoves } from "@/components/timeline-drag";
import { TimelineArrows, type BarBox } from "@/components/timeline-arrows";
import { MilestoneIcon } from "@/components/task-schedule";
import { useTaskView } from "@/components/task-view";
import { Button } from "@/components/ui/button";
import { FormAlert } from "@/components/ui/form";
import { errorMessage } from "@/lib/api";
import { useWorkspace } from "@/lib/auth";
import { useProject } from "@/lib/project-context";
import { NO_FILTERS, buildRows, type Task, type TaskRow } from "@/lib/tasks";
import {
  DAY_WIDTH,
  ROW_HEIGHT,
  afterWorkingDays,
  dayNumber,
  isWorkingDay,
  isoDay,
  monthSpans,
  timelineCalendar,
  timelineRange,
  todayIso,
  type TimelineScale,
} from "@/lib/timeline";
import { cn } from "@/lib/utils";
import { formatDay, formatShortDay, workspacesApi, type Holiday } from "@/lib/workspace";

const HEADER_HEIGHT = 48;
const BY_KEY = { key: "key", descending: false } as const; // the List's default order

/** What a screen reader hears after the task's name: its dates, slack and links. */
function describe(task: Task, keys: ReadonlyMap<string, string>): string {
  const parts: string[] = [];
  if (!task.scheduled_start || !task.scheduled_end) parts.push("not scheduled yet");
  else if (task.kind === "milestone") parts.push(`on ${formatDay(task.scheduled_end)}`);
  else parts.push(`${formatDay(task.scheduled_start)} to ${formatDay(task.scheduled_end)}`);
  if (task.is_critical) parts.push("critical");
  else if (task.slack_days !== null) parts.push(`${task.slack_days} ${task.slack_days === 1 ? "day" : "days"} of slack`);
  const waits = task.waits_for.flatMap((id) => keys.get(id) ?? []);
  if (waits.length > 0) parts.push(`waits for ${waits.join(", ")}`);
  if (task.start_no_earlier_than) parts.push(`doesn't start before ${formatDay(task.start_no_earlier_than)}`);
  if (task.status === "done") parts.push("done");
  return parts.join(", ");
}

export function Timeline() {
  const ws = useWorkspace();
  const { project } = useProject();
  const view = useTaskView();
  const { failure, reload, editable, openPanel, openNew } = view;

  // The zoom is kept while the page is hidden.
  const [scale, setScale] = useState<TimelineScale>("days");
  const w = DAY_WIDTH[scale];

  // ---- holidays, for shading; loaded again whenever the page is shown ----

  const [holidays, setHolidays] = useState<Holiday[] | null>(null);
  const [holidayError, setHolidayError] = useState<string | null>(null);
  const [holidayTries, setHolidayTries] = useState(0);
  useEffect(() => {
    let current = true;
    workspacesApi
      .holidays(ws.id)
      .then((list) => {
        if (!current) return;
        setHolidays(list);
        setHolidayError(null);
      })
      .catch((err) => {
        if (current) setHolidayError(errorMessage(err));
      });
    return () => {
      current = false;
    };
  }, [ws.id, holidayTries]);

  // ---- layout ----

  const cal = useMemo(() => timelineCalendar(ws.working_days, holidays ?? []), [ws.working_days, holidays]);
  const moves = useBarMoves({ view, cal, w, editable });
  const tasks = moves.tasks; // frozen while a bar is moving
  const layout = useMemo(() => {
    if (!tasks) return null;
    const rows: TaskRow[] = buildRows(tasks, BY_KEY, NO_FILTERS, ws.hours_per_day);
    // Where each task's slack ends, drawn after its bar. The server gives the slack in working days.
    const slackEnds = new Map<string, number>();
    for (const t of tasks) {
      if (t.scheduled_end && t.slack_days && t.subtasks_total === 0 && t.kind !== "milestone") {
        slackEnds.set(t.id, afterWorkingDays(dayNumber(t.scheduled_end), t.slack_days, cal));
      }
    }
    const range = timelineRange(project, tasks, [...slackEnds.values()]);
    return { rows, slackEnds, range, days: range.last - range.first + 1 };
  }, [tasks, project, cal, ws.hours_per_day]);

  const boxes = useMemo(() => {
    const out = new Map<string, BarBox>();
    if (!layout) return out;
    layout.rows.forEach(({ task }, row) => {
      if (!task.scheduled_start || !task.scheduled_end) return;
      const start = dayNumber(task.scheduled_start) - layout.range.first;
      const end = dayNumber(task.scheduled_end) - layout.range.first;
      if (task.kind === "milestone") {
        const centre = (end + 0.5) * w;
        out.set(task.id, { left: centre - MILESTONE / 2, right: centre + MILESTONE / 2, row, critical: task.is_critical });
      } else {
        out.set(task.id, { left: start * w, right: (end + 1) * w, row, critical: task.is_critical });
      }
    });
    // A bar being moved is drawn on its new day, and its arrows follow it.
    const m = moves.move;
    const box = m && out.get(m.task.id);
    if (m && box) {
      const shift = (m.day - m.origin) * w;
      out.set(m.task.id, { ...box, left: box.left + shift, right: box.right + shift });
    }
    return out;
  }, [layout, w, moves.move]);

  // ---- scrolling ----

  const scroller = useRef<HTMLDivElement>(null);
  const scrolled = useRef(false);
  const keepDay = useRef<number | null>(null); // the day at the left edge, kept when zooming
  const today = dayNumber(todayIso());
  const todayShown = layout !== null && today >= layout.range.first && today <= layout.range.last;

  function scrollToDay(day: number) {
    if (!scroller.current || !layout) return;
    scroller.current.scrollLeft = Math.max(0, (day - layout.range.first) * w - 3 * w);
  }

  // The first time the tasks show, start at today if it's in the plan, else at the project start.
  useEffect(() => {
    // Wait for the chart itself: an empty or loading project has none yet.
    if (!layout || !scroller.current || scrolled.current) return;
    scrolled.current = true;
    scrollToDay(todayShown ? today : dayNumber(project.start_date));
  });

  // After zooming, the same day stays at the left edge.
  useLayoutEffect(() => {
    if (keepDay.current === null || !scroller.current || !layout) return;
    scroller.current.scrollLeft = (keepDay.current - layout.range.first) * w;
    keepDay.current = null;
  }, [w, layout]);

  function zoom(next: TimelineScale) {
    if (next === scale) return;
    if (scroller.current && layout) keepDay.current = layout.range.first + Math.round(scroller.current.scrollLeft / w);
    setScale(next);
  }

  // ---- parts that only change with the plan, not while a bar moves ----

  // With 500 tasks the range can pass 1,000 days, so the header, the shaded days and each task's
  // description are made once per plan, not again on every step of a move.
  const chart = useMemo(() => {
    if (!layout || !tasks) return null;
    const { range, days } = layout;
    const keys = new Map(tasks.map((t) => [t.id, t.key]));
    const details = new Map(tasks.map((t) => [t.id, describe(t, keys)]));
    const links = tasks.flatMap((t) => t.waits_for.map((before) => [before, t.id] as const));
    const offDays = Array.from({ length: days }, (_, i) => range.first + i).filter((d) => !isWorkingDay(d, cal));
    const header = (
      <>
        {monthSpans(range).map((m) => (
          <div
            key={m.start}
            className="absolute top-0 h-6 truncate border-l border-grid px-1.5 pt-1 text-xs font-medium"
            style={{ left: m.start * w, width: m.days * w }}
          >
            {m.label}
          </div>
        ))}
        {Array.from({ length: days }, (_, i) => range.first + i).map((day) => {
          const iso = isoDay(day);
          const holiday = cal.holidays.get(iso);
          const monday = (day - range.first) % 7 === 0;
          if (scale === "weeks" && !monday) return null;
          return (
            <div
              key={day}
              title={holiday ? `${formatDay(iso)}: ${holiday}` : formatDay(iso)}
              className={cn(
                "absolute top-6 flex h-6 items-center justify-center text-[11px] tabular-nums",
                scale === "weeks" ? "justify-start border-l border-grid pl-1.5" : "",
                isWorkingDay(day, cal) ? "text-foreground" : "text-muted-foreground",
                day === today && "font-semibold text-link",
              )}
              style={{ left: (day - range.first) * w, width: scale === "weeks" ? 7 * w : w }}
            >
              {scale === "weeks"
                ? new Date(day * 86_400_000).toLocaleDateString("en-GB", { day: "numeric", month: "short", timeZone: "UTC" })
                : new Date(day * 86_400_000).getUTCDate()}
            </div>
          );
        })}
      </>
    );
    return { details, links, offDays, header };
  }, [layout, tasks, cal, w, scale, today]);

  // ---- what to show ----

  const newButton = editable && (
    <Button onClick={() => openNew()}>
      <Plus data-icon="inline-start" />
      New task
    </Button>
  );

  let content: React.ReactNode;
  if (tasks === null || layout === null || chart === null) {
    content = failure ? (
      <LoadError title="Couldn't load tasks" body={failure} onRetry={reload} />
    ) : (
      <p role="status" className="text-muted-foreground">
        Loading tasks…
      </p>
    );
  } else if (tasks.length === 0) {
    content = <EmptyState text="No tasks yet.">{newButton}</EmptyState>;
  } else {
    const { rows, slackEnds, range, days } = layout;
    const width = days * w;
    const { details, links, offDays } = chart;
    const x = (iso: string, edge: "start" | "middle" | "end") =>
      (dayNumber(iso) - range.first + (edge === "start" ? 0 : edge === "middle" ? 0.5 : 1)) * w;
    const late = project.late_by_days !== null;

    content = (
      <div
        ref={scroller}
        // The label column's width, shared by the header, the rows and the layers behind them.
        className="relative max-h-[calc(100dvh-15rem)] min-h-64 overflow-auto overscroll-x-contain rounded-2xl bg-card shadow-card [--label:9.5rem] sm:[--label:16rem]"
      >
        <div className="relative" style={{ width: `calc(var(--label) + ${width}px)` }}>
          {/* Header: months, then days (Days) or Mondays (Weeks). */}
          <div className="sticky top-0 z-20 flex border-b border-border bg-card">
            <div className="sticky left-0 z-30 flex w-(--label) shrink-0 items-end border-r border-border bg-card px-3 pb-1.5 text-xs font-medium text-muted-foreground">
              Task
            </div>
            <div aria-hidden="true" className="relative shrink-0" style={{ width, height: HEADER_HEIGHT }}>
              {chart.header}
            </div>
          </div>

          {/* Body */}
          <div className="relative">
            {/* Behind the rows: grid, weekends and holidays, the three lines, and the arrows. */}
            <div
              aria-hidden="true"
              className="absolute inset-y-0 left-(--label)"
              style={{
                width,
                backgroundImage: "linear-gradient(to right, var(--grid) 1px, transparent 1px)",
                backgroundSize: `${scale === "weeks" ? 7 * w : w}px 100%`,
              }}
            >
              {offDays.map((day) => (
                <div key={day} className="absolute inset-y-0 bg-foreground/5" style={{ left: (day - range.first) * w, width: w }} />
              ))}
              <div className="absolute inset-y-0 border-l-2 border-dashed border-foreground/60" style={{ left: x(project.target_end_date, "end") - 1 }} />
              {project.projected_end_date && (
                <div
                  className={cn("absolute inset-y-0 border-l-2", late ? "border-critical" : "border-success")}
                  style={{ left: x(project.projected_end_date, "end") - 1 }}
                />
              )}
              {todayShown && <div className="absolute inset-y-0 w-0.5 bg-brand" style={{ left: x(isoDay(today), "middle") - 1 }} />}
              <TimelineArrows boxes={boxes} links={links} width={width} height={rows.length * ROW_HEIGHT} />
            </div>

            <ul aria-label={`Timeline of ${project.key}`} className="relative">
              {rows.map(({ task, isSubtask }) => {
                const box = boxes.get(task.id);
                const slackEnd = slackEnds.get(task.id);
                const isParent = task.subtasks_total > 0;
                const done = task.status === "done";
                const detail = details.get(task.id) ?? "";
                return (
                  <li key={task.id} className="flex" style={{ height: ROW_HEIGHT }}>
                    <div className="sticky left-0 z-10 flex w-(--label) shrink-0 items-center border-r border-border bg-card px-3">
                      <button
                        type="button"
                        onClick={() => openPanel(task.id)}
                        className={cn(
                          "flex min-w-0 items-center gap-1.5 rounded-sm text-left text-sm hover:underline focus-visible:ring-[3px] focus-visible:ring-ring/50 focus-visible:outline-none",
                          isSubtask && "pl-4",
                          done && "text-muted-foreground",
                        )}
                      >
                        {isSubtask && <CornerDownRight aria-hidden="true" className="size-3.5 shrink-0 text-muted-foreground" />}
                        {task.kind === "milestone" && <MilestoneIcon className="text-muted-foreground" />}
                        <span className={cn("shrink-0 font-mono text-xs text-muted-foreground", task.is_critical && "text-critical")}>
                          {task.key}
                        </span>
                        <span className={cn("truncate", !isSubtask && "font-medium")}>{task.title}</span>
                        <span className="sr-only">: {detail}</span>
                        {task.start_no_earlier_than && (
                          <Pin aria-hidden="true" className="size-3 shrink-0 text-muted-foreground" />
                        )}
                      </button>
                    </div>
                    <div className="relative shrink-0" style={{ width }}>
                      {box && (
                        <Bar
                          task={task}
                          box={box}
                          isParent={isParent}
                          slackRight={slackEnd !== undefined ? (slackEnd - range.first + 1) * w : null}
                          title={`${task.key} ${task.title}: ${detail}`}
                          onOpen={() => openPanel(task.id)}
                          move={moves.barProps(task, range.last)}
                          moving={moves.move?.task.id === task.id ? formatShortDay(isoDay(moves.move.day)) : null}
                        />
                      )}
                    </div>
                  </li>
                );
              })}
            </ul>
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className="flex flex-col gap-4">
      {tasks !== null && tasks.length > 0 && (
        <div className="flex flex-wrap items-center gap-2">
          <div role="group" aria-label="Zoom" className="inline-flex rounded-lg border border-input p-0.5">
            {(["days", "weeks"] as const).map((s) => (
              <button
                key={s}
                type="button"
                aria-pressed={scale === s}
                onClick={() => zoom(s)}
                className={cn(
                  "h-8 rounded-md px-3 text-sm font-medium focus-visible:ring-[3px] focus-visible:ring-ring/50 focus-visible:outline-none",
                  scale === s ? "bg-brand-soft text-link" : "text-muted-foreground hover:text-foreground",
                )}
              >
                {s === "days" ? "Days" : "Weeks"}
              </button>
            ))}
          </div>
          <Button variant="outline" disabled={!todayShown} onClick={() => scrollToDay(today)}>
            Today
          </Button>
          <span className="ml-auto">{newButton}</span>
        </div>
      )}

      {holidayError && (
        <div className="flex flex-wrap items-center gap-3">
          <FormAlert title="Couldn't load holidays" body={`Only weekends are shaded. ${holidayError}`} />
          <Button variant="outline" onClick={() => setHolidayTries((n) => n + 1)}>
            Try again
          </Button>
        </div>
      )}

      {view.messages}
      {moves.phase === "checking" && <p role="status" className="text-muted-foreground">Checking the plan…</p>}
      {moves.phase === "saving" && <p role="status" className="text-muted-foreground">Saving…</p>}
      {moves.question}
      {editable && (
        <p id="timeline-move-help" className="sr-only">
          Drag it sideways, or use Left and Right, to pick the day it starts. Then Enter checks the plan; Escape
          cancels. Enter alone opens the task.
        </p>
      )}
      <p role="status" className="sr-only">
        {moves.status}
      </p>

      {content}

      {tasks !== null && tasks.length > 0 && <Legend late={project.late_by_days !== null} />}

      {view.dialogs}
    </div>
  );
}
