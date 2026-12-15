"use client";

// The workspace Dashboard (sidebar): your own open tasks that end first, then one card per active
// project you can see, with its progress, overdue count and whether it ends on time. Display only:
// the server leaves out projects you can't see and decides what's overdue.

import { CircleDot, Clock } from "lucide-react";
import Link from "next/link";
import { useEffect, useState } from "react";

import { EmptyState } from "@/components/empty-state";
import { LoadError } from "@/components/load-error";
import { StatCard } from "@/components/stat-card";
import { OverdueLabel, ScheduleDay } from "@/components/task-schedule";
import { StatusBadge } from "@/components/ui/badge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { errorMessage } from "@/lib/api";
import { useWorkspace } from "@/lib/auth";
import {
  dashboardApi,
  percentDone,
  progressLabel,
  type ProjectSummary,
  type WorkspaceDashboard as Data,
} from "@/lib/dashboard";
import { lateLabel } from "@/lib/scheduling";
import { taskLink } from "@/lib/tasks";
import { cn } from "@/lib/utils";
import { formatShortDay } from "@/lib/workspace";

/** Loads again whenever the page is shown; ignores answers for another workspace. */
function useDashboard() {
  const ws = useWorkspace();
  const [data, setData] = useState<{ wsId: string; body: Data } | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let current = true;
    dashboardApi.workspace(ws.id).then(
      (body) => {
        if (!current) return;
        setData({ wsId: ws.id, body });
        setFailure(null);
      },
      (err) => {
        if (current) setFailure(errorMessage(err));
      },
    );
    return () => {
      current = false;
    };
  }, [ws.id, attempt]);

  return { data: data?.wsId === ws.id ? data.body : null, failure, retry: () => setAttempt((n) => n + 1) };
}

export function WorkspaceDashboard() {
  const { data, failure, retry } = useDashboard();
  if (!data) {
    return failure ? (
      <LoadError title="Couldn't load the dashboard" body={failure} onRetry={retry} />
    ) : (
      <p role="status" className="text-muted-foreground">
        Loading dashboard…
      </p>
    );
  }
  return (
    <div className="flex max-w-5xl flex-col gap-6">
      {failure && <LoadError title="Couldn't refresh the dashboard" body={failure} onRetry={retry} />}

      <section aria-labelledby="my-tasks" className="flex flex-col gap-4">
        <h2 id="my-tasks" className="text-base font-semibold">
          Your tasks
        </h2>
        <div className="grid grid-cols-2 gap-4 sm:max-w-md">
          <StatCard icon={CircleDot} label="Open" value={data.my_open_count} />
          <StatCard
            icon={Clock}
            label="Overdue"
            value={data.my_overdue_count}
            glow={data.my_overdue_count ? "peach" : "none"}
          />
        </div>
        {data.my_tasks.length === 0 ? (
          <p className="text-muted-foreground">You have no open tasks in active projects.</p>
        ) : (
          <Card>
            <CardContent>
              <ul className="flex flex-col divide-y divide-border">
                {data.my_tasks.map((t) => (
                  <li key={t.id} className="flex flex-wrap items-center gap-x-3 gap-y-1 py-2">
                    <span className="font-mono text-xs text-muted-foreground">{t.key}</span>
                    <Link
                      href={taskLink(t.project_id, t.id)}
                      className="font-medium wrap-anywhere text-link hover:text-link-hover hover:underline"
                    >
                      {t.title}
                    </Link>
                    <StatusBadge status={t.status} />
                    <span className="ml-auto flex items-center gap-2 text-sm">
                      {t.overdue && <OverdueLabel />}
                      <span className="sr-only">Ends </span>
                      <ScheduleDay iso={t.scheduled_end} />
                    </span>
                  </li>
                ))}
              </ul>
              {data.my_open_count > data.my_tasks.length && (
                <p className="pt-2 text-xs text-muted-foreground">
                  Showing the {data.my_tasks.length} that end first, of {data.my_open_count}.
                </p>
              )}
            </CardContent>
          </Card>
        )}
      </section>

      <section aria-labelledby="active-projects" className="flex flex-col gap-4">
        <h2 id="active-projects" className="text-base font-semibold">
          Active projects
        </h2>
        {data.projects.length === 0 ? (
          <EmptyState text="No active projects you can see." />
        ) : (
          <ul className="grid gap-4 md:grid-cols-2">
            {data.projects.map((p) => (
              <li key={p.id}>
                <ProjectCard project={p} />
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}

function ProjectCard({ project: p }: { project: ProjectSummary }) {
  const end = p.projected_end_date;
  const allDone = p.progress.total > 0 && p.progress.done === p.progress.total;
  // A finished project's plan can still end after its target; then that's still worth saying.
  const lateText = end && p.late_by_days !== null ? lateLabel(end, p.late_by_days, p.target_end_date) : null;
  return (
    <Card className="relative h-full">
      <CardHeader>
        <CardTitle>
          <h3 className="flex items-baseline gap-2">
            <Link
              href={`/projects/${encodeURIComponent(p.id)}`}
              className="wrap-anywhere outline-none after:absolute after:inset-0 after:rounded-2xl hover:underline focus-visible:underline"
            >
              {p.name}
            </Link>
            <span className="font-mono text-xs font-normal text-muted-foreground">{p.key}</span>
          </h3>
        </CardTitle>
      </CardHeader>
      <CardContent className="flex flex-col gap-3 text-sm">
        <p>{progressLabel(p.progress)}</p>
        {p.progress.total > 0 && (
          <div aria-hidden="true" className="h-2 overflow-hidden rounded-full bg-subtle">
            <div className="h-full rounded-full bg-success" style={{ width: `${percentDone(p.progress)}%` }} />
          </div>
        )}
        <p className={cn(p.overdue_count > 0 ? "font-medium text-warning" : "text-muted-foreground")}>
          {p.overdue_count === 0 ? "Nothing overdue" : `${p.overdue_count} overdue`}
        </p>
        <p className={cn(lateText ? "font-medium text-critical" : "text-muted-foreground")}>
          {lateText && <span className="sr-only">Late: </span>}
          {lateText ??
            (allDone ? "All tasks are done." : end ? `On track: ends ${formatShortDay(end)}.` : "No dates yet.")}
        </p>
      </CardContent>
    </Card>
  );
}
