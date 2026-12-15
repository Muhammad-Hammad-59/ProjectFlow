"use client";

// The project's Workload view: people × days, with each person's planned hours per day. A day
// over the workspace's hours per day is red, with a "!" and the hours over in words, never colour
// alone. The server spreads the hours and decides what's over; this only draws them. Clicking a
// cell lists its tasks (workload-day.tsx), which open the shared task panel to reassign or move.

import { ChevronLeft, ChevronRight } from "lucide-react";
import { useEffect, useMemo, useState } from "react";

import { EmptyState } from "@/components/empty-state";
import { LoadError } from "@/components/load-error";
import { useTaskView } from "@/components/task-view";
import { Button } from "@/components/ui/button";
import { WorkloadDay, type DayCell } from "@/components/workload-day";
import { Grid, Key } from "@/components/workload-grid";
import { errorMessage } from "@/lib/api";
import { useWorkspace } from "@/lib/auth";
import { useProject } from "@/lib/project-context";
import { teamApi, type Member } from "@/lib/team";
import { todayIso } from "@/lib/timeline";
import { mondayOf, weeksFrom, workloadApi, type Workload as WorkloadData } from "@/lib/workload";
import { formatDay } from "@/lib/workspace";

/** The first week shown: this week, or the project's first week if it starts later. */
function firstMonday(projectStart: string): string {
  const today = todayIso();
  return mondayOf(projectStart > today ? projectStart : today);
}

// ---- loading ----

/** `refresh` changes whenever the project's tasks reload, such as after a save in the task panel. */
function useWorkload(start: string, end: string, refresh: unknown) {
  const ws = useWorkspace();
  const { project } = useProject();
  const [data, setData] = useState<WorkloadData | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);

  // Runs again whenever the page is shown, and ignores answers for weeks no longer shown.
  useEffect(() => {
    let current = true;
    workloadApi.get(ws.id, project.id, start, end).then(
      (body) => {
        if (!current) return;
        setData(body);
        setFailure(null);
      },
      (err) => {
        if (current) setFailure(errorMessage(err));
      },
    );
    return () => {
      current = false;
    };
  }, [ws.id, project.id, start, end, attempt, refresh]);

  // Data for other weeks is never shown as if it were these.
  const shown = data && data.start === start && data.end === end ? data : null;
  return { data: shown, failure, retry: () => setAttempt((n) => n + 1) };
}

/** Members, only to tell apart people with the same name. The view works without them. */
function useMembers(): ReadonlyMap<string, Member> {
  const ws = useWorkspace();
  const [members, setMembers] = useState<Member[]>([]);
  useEffect(() => {
    let current = true;
    teamApi.members(ws.id).then(
      (list) => {
        if (current) setMembers(list);
      },
      () => {},
    );
    return () => {
      current = false;
    };
  }, [ws.id]);
  return useMemo(() => new Map(members.map((m) => [m.user_id, m])), [members]);
}

// ---- the view ----

/** `week` is the Monday from a `?week=` link, if there is a usable one. */
export function Workload({ week }: { week: string | null }) {
  const { project } = useProject();
  const view = useTaskView();
  // The shown weeks are kept while the page is hidden.
  const [monday, setMonday] = useState(() => week ?? firstMonday(project.start_date));
  // A new link to this page (the page may only have been hidden) shows the week it asks for.
  const [linkedWeek, setLinkedWeek] = useState(week);
  if (week !== linkedWeek) {
    setLinkedWeek(week);
    if (week) setMonday(week);
  }
  const { start, end } = weeksFrom(monday);
  const { data, failure, retry } = useWorkload(start, end, view.tasks);
  const members = useMembers();
  const today = todayIso();

  // The clicked cell, kept while its day is shown.
  const [picked, setPicked] = useState<DayCell | null>(null);
  const shownPick = picked && data && picked.day >= data.start && picked.day <= data.end ? picked : null;
  const pickedName =
    shownPick && data
      ? shownPick.userId === null
        ? "Unassigned"
        : (data.people.find((r) => r.user_id === shownPick.userId)?.full_name ?? null)
      : null;

  const nav = (
    <div className="flex flex-wrap items-center gap-2">
      <div role="group" aria-label="Weeks" className="flex items-center gap-1">
        <Button variant="outline" size="icon" aria-label="Previous 4 weeks" onClick={() => setMonday(weeksFrom(monday, -1).start)}>
          <ChevronLeft />
        </Button>
        <Button variant="outline" size="icon" aria-label="Next 4 weeks" onClick={() => setMonday(weeksFrom(monday, 1).start)}>
          <ChevronRight />
        </Button>
        <Button variant="outline" disabled={monday === mondayOf(today)} onClick={() => setMonday(mondayOf(today))}>
          This week
        </Button>
      </div>
      <p aria-live="polite" className="text-sm font-medium">
        {formatDay(start)} to {formatDay(end)}
      </p>
    </div>
  );

  let content: React.ReactNode;
  if (!data) {
    content = failure ? (
      <LoadError title="Couldn't load the workload" body={failure} onRetry={retry} />
    ) : (
      <p role="status" className="text-muted-foreground">
        Loading workload…
      </p>
    );
  } else if (data.people.every((r) => r.cells.length === 0) && data.unassigned.cells.length === 0) {
    content = <EmptyState text="No assigned work in these weeks." />;
  } else {
    content = (
      <Grid
        data={data}
        members={members}
        isAdmin={project.my_role === "admin"}
        today={today}
        picked={shownPick}
        onPick={(cell) => setPicked(cell)}
      />
    );
  }

  return (
    <div className="flex flex-col gap-4">
      {nav}
      {data && failure && <LoadError title="Couldn't refresh the workload" body={failure} onRetry={retry} />}
      {view.messages}
      {content}
      {data && shownPick && pickedName !== null && (
        <WorkloadDay
          cell={shownPick}
          name={pickedName}
          data={data}
          editable={view.editable}
          onOpen={(id, focus) => view.openPanel(id, focus)}
          onClose={() => setPicked(null)}
        />
      )}
      {data && <Key limit={data.limit} />}
      {view.dialogs}
    </div>
  );
}
