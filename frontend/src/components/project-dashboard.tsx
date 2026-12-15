"use client";

// The project dashboard, at the top of Overview: whether the plan is on track (or every task is
// done; a late plan is already shown under the header), progress, overdue tasks and tasks per person. Display only: the server decides which
// tasks count and which are overdue, in the workspace's time zone.

import { CircleCheck, CircleDot, Clock, Flag, ListChecks } from "lucide-react";
import Link from "next/link";
import { useEffect, useState } from "react";

import { LoadError } from "@/components/load-error";
import { StatCard } from "@/components/stat-card";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { errorMessage } from "@/lib/api";
import { useWorkspace } from "@/lib/auth";
import { dashboardApi, percentDone, progressLabel, type ProjectDashboard as Data } from "@/lib/dashboard";
import { useProject } from "@/lib/project-context";
import type { Project } from "@/lib/projects";
import { workingDays } from "@/lib/scheduling";
import { STATUSES, STATUS_LABEL, taskLink } from "@/lib/tasks";
import { cn } from "@/lib/utils";
import { formatShortDay } from "@/lib/workspace";

// ---- loading ----

/** Loads again whenever the page is shown, and when the project's plan changes. */
function useDashboard() {
  const ws = useWorkspace();
  const { project } = useProject();
  const [data, setData] = useState<{ projectId: string; body: Data } | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let current = true;
    dashboardApi.project(ws.id, project.id).then(
      (body) => {
        if (!current) return;
        setData({ projectId: project.id, body });
        setFailure(null);
      },
      (err) => {
        if (current) setFailure(errorMessage(err));
      },
    );
    return () => {
      current = false;
    };
  }, [ws.id, project.id, project.version, project.projected_end_date, attempt]);

  // Another project's numbers are never shown as this one's.
  const shown = data?.projectId === project.id ? data.body : null;
  return { data: shown, failure, retry: () => setAttempt((n) => n + 1) };
}

// ---- the dashboard ----

export function ProjectDashboard() {
  const { project } = useProject();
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

  const open = data.progress.total - data.progress.done;
  return (
    <section aria-labelledby="dashboard-heading" className="flex flex-col gap-4">
      <h2 id="dashboard-heading" className="sr-only">
        Dashboard
      </h2>
      {failure && <LoadError title="Couldn't refresh the dashboard" body={failure} onRetry={retry} />}
      <PlanStatus project={project} data={data} />

      <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
        <StatCard
          icon={ListChecks}
          label="Done"
          value={data.progress.total ? `${percentDone(data.progress)}%` : "—"}
          glow="green"
        />
        <StatCard icon={CircleDot} label="Open tasks" value={open} />
        <StatCard icon={Clock} label="Overdue" value={data.overdue_count} glow={data.overdue_count ? "peach" : "none"} />
        <StatCard
          icon={Flag}
          label="Projected end"
          value={project.projected_end_date ? formatShortDay(project.projected_end_date) : "—"}
        />
      </div>

      <div className="grid items-start gap-6 lg:grid-cols-[1.2fr_1fr]">
        <DashboardCard title="Progress">
          <Progress data={data} />
        </DashboardCard>
        <DashboardCard title="Tasks per person">
          <People data={data} />
        </DashboardCard>
      </div>

      <DashboardCard title={`Overdue tasks (${data.overdue_count})`}>
        <Overdue project={project} data={data} />
      </DashboardCard>
    </section>
  );
}

// ---- pieces ----

/**
 * On track, all done, or no dates yet. Words and an icon, never colour alone. Nothing while the
 * project is late: `LateWarning` already says so under the project header, on every tab.
 */
function PlanStatus({ project, data }: { project: Project; data: Data }) {
  const end = project.projected_end_date;
  let tone: "good" | "plain";
  let text: string;
  if (data.all_done) {
    tone = "good";
    text =
      project.can_manage && !project.archived_at
        ? "All tasks are done. You can archive this project."
        : "All tasks are done.";
  } else if (end && project.late_by_days !== null) {
    return null;
  } else if (end) {
    tone = "good";
    text = `On track: ends ${formatShortDay(end)}, the target is ${formatShortDay(project.target_end_date)}.`;
  } else {
    tone = "plain";
    text = "No dates yet. Add tasks to see when the project ends.";
  }
  return (
    <p
      className={cn(
        "flex items-center gap-2.5 rounded-lg px-3.5 py-3 font-medium",
        tone === "good" ? "bg-success-soft text-success" : "bg-subtle text-muted-foreground",
      )}
    >
      {tone === "good" && <CircleCheck aria-hidden="true" className="size-4 shrink-0" />}
      <span>{text}</span>
    </p>
  );
}

function Progress({ data }: { data: Data }) {
  const { total } = data.progress;
  return (
    <div className="flex flex-col gap-3">
      <p className="font-medium">{progressLabel(data.progress)}</p>
      {total > 0 && (
        <div aria-hidden="true" className="h-2 overflow-hidden rounded-full bg-subtle">
          <div className="h-full rounded-full bg-success" style={{ width: `${percentDone(data.progress)}%` }} />
        </div>
      )}
      <dl className="grid grid-cols-2 gap-x-6 gap-y-1 text-sm sm:grid-cols-4">
        {STATUSES.map((s) => (
          <div key={s} className="flex flex-col">
            <dt className="text-muted-foreground">{STATUS_LABEL[s]}</dt>
            <dd className="font-medium tabular-nums">{data.by_status[s]}</dd>
          </div>
        ))}
      </dl>
      <p className="text-xs text-muted-foreground">Counts tasks without subtasks, milestones included.</p>
    </div>
  );
}

function People({ data }: { data: Data }) {
  if (data.people.length === 0) return <p className="text-muted-foreground">Nobody can own tasks here yet.</p>;
  return (
    <Table>
      <TableHeader>
        <TableRow className="hover:bg-transparent">
          <TableHead>Person</TableHead>
          <TableHead className="text-right">Open</TableHead>
          <TableHead className="text-right">Overdue</TableHead>
          <TableHead className="text-right">Done</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {data.people.map((p) => (
          <TableRow key={p.user_id ?? "unassigned"}>
            <TableCell className={cn("whitespace-normal", !p.user_id && "text-muted-foreground")}>
              {p.full_name ?? "Unassigned"}
            </TableCell>
            <TableCell className="text-right tabular-nums">{p.open}</TableCell>
            <TableCell className={cn("text-right tabular-nums", p.overdue > 0 && "font-semibold text-warning")}>
              {p.overdue}
            </TableCell>
            <TableCell className="text-right tabular-nums">{p.done}</TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  );
}

function Overdue({ project, data }: { project: Project; data: Data }) {
  if (data.overdue_count === 0) return <p className="text-muted-foreground">Nothing is overdue.</p>;
  return (
    <div className="flex flex-col gap-2">
      <ul className="flex flex-col divide-y divide-border">
        {data.overdue.map((t) => (
          <li key={t.id} className="flex flex-wrap items-baseline gap-x-3 gap-y-0.5 py-2">
            <span className="font-mono text-xs text-muted-foreground">
              {project.key}-{t.number}
            </span>
            <Link
              href={taskLink(project.id, t.id)}
              className="font-medium wrap-anywhere text-link hover:text-link-hover hover:underline"
            >
              {t.title}
            </Link>
            <span className="text-sm text-muted-foreground">{t.owner_name ?? "Unassigned"}</span>
            <span className="ml-auto text-sm whitespace-nowrap text-warning">
              Due {formatShortDay(t.scheduled_end)}
              {t.days_late > 0 && `, ${workingDays(t.days_late)} late`}
            </span>
          </li>
        ))}
      </ul>
      {data.overdue_count > data.overdue.length && (
        <p className="text-xs text-muted-foreground">
          Showing the {data.overdue.length} that ended first. Filter the List by Overdue to see them all.
        </p>
      )}
    </div>
  );
}

function DashboardCard({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <Card>
      <CardHeader>
        <CardTitle>
          <h3>{title}</h3>
        </CardTitle>
      </CardHeader>
      <CardContent>{children}</CardContent>
    </Card>
  );
}
