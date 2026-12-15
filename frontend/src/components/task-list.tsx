"use client";

// The project's List view: a sortable, filterable table of tasks and subtasks, with their
// calculated dates and slack. Editors can create tasks and change their status in each row.

import { ArrowDown, ArrowUp, ArrowUpDown, CornerDownRight, Plus } from "lucide-react";
import { useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";

import { EmptyState } from "@/components/empty-state";
import { LoadError } from "@/components/load-error";
import { CriticalLabel, MilestoneIcon, OverdueLabel, ScheduleDay, slackLabel } from "@/components/task-schedule";
import { closeSubtasksRequest, useTaskView } from "@/components/task-view";
import { Avatar } from "@/components/ui/avatar-stack";
import { PriorityBadge, StatusBadge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { errorMessage } from "@/lib/api";
import { useWorkspace } from "@/lib/auth";
import { useProject } from "@/lib/project-context";
import {
  NO_FILTERS,
  PRIORITIES,
  PRIORITY_LABEL,
  STATUSES,
  STATUS_LABEL,
  buildRows,
  estimateLabel,
  hasFilters,
  isOverdue,
  openSubtasks,
  tasksApi,
  type Priority,
  type SortKey,
  type Task,
  type TaskFilters,
  type TaskSort,
  type TaskStatus,
} from "@/lib/tasks";
import { cn } from "@/lib/utils";

const COLUMNS: { key: SortKey; label: string }[] = [
  { key: "key", label: "ID" },
  { key: "title", label: "Title" },
  { key: "status", label: "Status" },
  { key: "owner", label: "Owner" },
  { key: "priority", label: "Priority" },
  { key: "estimate", label: "Estimate" },
  { key: "start", label: "Start" },
  { key: "end", label: "End" },
  { key: "slack", label: "Slack" },
];

/** A task to open from a link, such as a notification. */
export interface TaskLink {
  task: string;
  comments: boolean; // start at the comments (a mention)
}

export function TaskList({ link = null }: { link?: TaskLink | null }) {
  const ws = useWorkspace();
  const { project } = useProject();
  const router = useRouter();
  const view = useTaskView();
  const { tasks, failure, reload, editable, openPanel, openNew, refused, saved, setNotice } = view;

  // ---- a linked task ----

  // Opens once the tasks have loaded. Then the address drops `?task=`, so opening the same
  // link again (the panel closed meanwhile) changes the address and opens it again.
  const handled = useRef<string | null>(null);
  const linkKey = link ? `${link.task}:${link.comments}` : null;
  const loaded = tasks !== null;
  useEffect(() => {
    if (!link) {
      handled.current = null;
      return;
    }
    if (!loaded || handled.current === linkKey) return;
    handled.current = linkKey;
    if (tasks?.some((t) => t.id === link.task)) openPanel(link.task, link.comments ? "comments" : null);
    else setNotice("That task was deleted, or you can no longer see it.");
    router.replace(`/projects/${encodeURIComponent(project.id)}/list`, { scroll: false });
  }, [link, linkKey, loaded, tasks, openPanel, setNotice, router, project.id]);

  // Sorting and filters are kept while the page is hidden.
  const [sort, setSort] = useState<TaskSort>({ key: "key", descending: false });
  const [filters, setFilters] = useState<TaskFilters>(NO_FILTERS);
  const [pending, setPending] = useState<string | null>(null); // the task being saved

  // ---- changes ----

  async function saveStatus(task: Task, status: TaskStatus, closeSubtasks: boolean) {
    setPending(task.id);
    try {
      const result = await tasksApi.update(ws.id, project.id, task.id, {
        version: task.version,
        status,
        ...(closeSubtasks && { close_subtasks: true }),
      });
      saved(result, `${task.key} is now ${STATUS_LABEL[status]}.`);
    } catch (err) {
      refused(err);
      throw err;
    } finally {
      setPending(null);
    }
  }

  function changeStatus(task: Task, status: TaskStatus) {
    if (!tasks || pending) return;
    view.startChange();
    const open = status === "done" ? openSubtasks(task, tasks) : [];
    if (open.length > 0) {
      view.ask(closeSubtasksRequest(task, open.length, () => saveStatus(task, status, true)));
      return;
    }
    saveStatus(task, status, false).catch((err) =>
      view.setError({ title: `Couldn't change the status of ${task.key}`, body: errorMessage(err) }),
    );
  }

  // ---- what to show ----

  const rows = tasks ? buildRows(tasks, sort, filters, ws.hours_per_day, project.today) : [];
  const filtered = hasFilters(filters);
  const owners = [...new Map((tasks ?? []).flatMap((t) => (t.owner ? [[t.owner.user_id, t.owner]] : []))).values()]
    .sort((a, b) => a.full_name.localeCompare(b.full_name));

  function toggleSort(key: SortKey) {
    setSort((current) => ({ key, descending: current.key === key && !current.descending }));
  }

  const newButton = editable && (
    <Button onClick={() => openNew()}>
      <Plus data-icon="inline-start" />
      New task
    </Button>
  );

  let content: React.ReactNode;
  if (tasks === null) {
    content = failure ? (
      <LoadError title="Couldn't load tasks" body={failure} onRetry={reload} />
    ) : (
      <p role="status" className="text-muted-foreground">
        Loading tasks…
      </p>
    );
  } else if (tasks.length === 0) {
    content = <EmptyState text="No tasks yet.">{newButton}</EmptyState>;
  } else if (rows.length === 0) {
    content = (
      <EmptyState text="No tasks match these filters.">
        <Button variant="outline" onClick={() => setFilters(NO_FILTERS)}>
          Clear filters
        </Button>
      </EmptyState>
    );
  } else {
    content = (
      <div className="rounded-2xl bg-card px-2 shadow-card">
        <Table>
          <TableHeader>
            <TableRow className="hover:bg-transparent">
              {COLUMNS.map((c) => (
                <SortHeader key={c.key} column={c} sort={sort} onSort={toggleSort} />
              ))}
            </TableRow>
          </TableHeader>
          <TableBody>
            {rows.map(({ task, isSubtask, dimmed }) => (
              <TableRow key={task.id} className={cn(dimmed && "text-muted-foreground")}>
                <TableCell className={cn("font-mono text-xs text-muted-foreground", task.is_critical && "text-critical")}>
                  {task.key}
                </TableCell>
                <TableCell className="max-w-[28rem] min-w-56 whitespace-normal">
                  <span className={cn("flex items-start gap-2", isSubtask && "pl-6")}>
                    {isSubtask && (
                      <CornerDownRight aria-hidden="true" className="mt-0.5 size-4 shrink-0 text-muted-foreground" />
                    )}
                    {task.kind === "milestone" && <MilestoneIcon className="mt-1 text-muted-foreground" />}
                    <button
                      type="button"
                      onClick={() => openPanel(task.id)}
                      className={cn(
                        "rounded-sm text-left wrap-anywhere hover:underline focus-visible:ring-[3px] focus-visible:ring-ring/50 focus-visible:outline-none",
                        !isSubtask && "font-medium",
                        dimmed && "opacity-70",
                      )}
                    >
                      {task.title}
                      {isSubtask && <span className="sr-only"> (subtask)</span>}
                      {dimmed && <span className="sr-only"> (doesn&apos;t match the filters)</span>}
                    </button>
                    {task.subtasks_total > 0 && (
                      <span
                        className="ml-auto shrink-0 rounded-full bg-subtle px-2 text-xs text-muted-foreground tabular-nums"
                        title="Subtasks done"
                      >
                        {task.subtasks_done}/{task.subtasks_total}
                        <span className="sr-only"> subtasks done</span>
                      </span>
                    )}
                  </span>
                </TableCell>
                <TableCell>
                  {editable ? (
                    <Select
                      aria-label={`Status of ${task.key}`}
                      value={task.status}
                      disabled={pending !== null}
                      onChange={(e) => changeStatus(task, e.target.value as TaskStatus)}
                      className="w-36"
                    >
                      {STATUSES.map((s) => (
                        <option key={s} value={s}>
                          {STATUS_LABEL[s]}
                        </option>
                      ))}
                    </Select>
                  ) : (
                    <StatusBadge status={task.status} />
                  )}
                </TableCell>
                <TableCell>
                  {task.owner ? (
                    <span className="flex items-center gap-2">
                      <span aria-hidden="true">
                        <Avatar name={task.owner.full_name} size="sm" className="ring-0" />
                      </span>
                      {task.owner.full_name}
                    </span>
                  ) : (
                    <span className="text-muted-foreground">Unassigned</span>
                  )}
                </TableCell>
                <TableCell>
                  <PriorityBadge priority={task.priority} />
                </TableCell>
                <TableCell className="tabular-nums">{estimateLabel(task, tasks)}</TableCell>
                <TableCell>
                  <ScheduleDay iso={task.scheduled_start} />
                </TableCell>
                <TableCell>
                  <span className="flex items-center gap-2">
                    <ScheduleDay iso={task.scheduled_end} />
                    {isOverdue(task, project.today) && <OverdueLabel />}
                  </span>
                </TableCell>
                <TableCell className="whitespace-nowrap tabular-nums">
                  {task.is_critical ? <CriticalLabel /> : slackLabel(task)}
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </div>
    );
  }

  return (
    <div className="flex flex-col gap-4">
      {tasks !== null && tasks.length > 0 && (
        <div className="flex flex-wrap items-center gap-2">
          <Input
            type="search"
            aria-label="Search by title or ID"
            placeholder="Search by title or ID"
            value={filters.text}
            onChange={(e) => setFilters({ ...filters, text: e.target.value })}
            className="w-full sm:w-64"
          />
          <Select
            aria-label="Filter by status"
            value={filters.status}
            onChange={(e) => setFilters({ ...filters, status: e.target.value as TaskFilters["status"] })}
          >
            <option value="">Any status</option>
            {STATUSES.map((s) => (
              <option key={s} value={s}>
                {STATUS_LABEL[s]}
              </option>
            ))}
            <option value="overdue">Overdue</option>
          </Select>
          <Select
            aria-label="Filter by owner"
            value={filters.owner}
            onChange={(e) => setFilters({ ...filters, owner: e.target.value })}
            className="max-w-56"
          >
            <option value="">Any owner</option>
            <option value="none">Unassigned</option>
            {/* A chosen owner stays listed even if their last task changes. */}
            {filters.owner && filters.owner !== "none" && !owners.some((o) => o.user_id === filters.owner) && (
              <option value={filters.owner}>Someone else</option>
            )}
            {owners.map((o) => (
              <option key={o.user_id} value={o.user_id}>
                {o.full_name}
              </option>
            ))}
          </Select>
          <Select
            aria-label="Filter by priority"
            value={filters.priority}
            onChange={(e) => setFilters({ ...filters, priority: e.target.value as Priority | "" })}
          >
            <option value="">Any priority</option>
            {PRIORITIES.map((p) => (
              <option key={p} value={p}>
                {PRIORITY_LABEL[p]}
              </option>
            ))}
          </Select>
          {filtered && (
            <Button variant="ghost" onClick={() => setFilters(NO_FILTERS)}>
              Clear filters
            </Button>
          )}
          <span className="ml-auto">{newButton}</span>
        </div>
      )}

      {view.messages}

      {content}

      {view.dialogs}
    </div>
  );
}

// ---- pieces ----

function SortHeader({
  column,
  sort,
  onSort,
}: {
  column: { key: SortKey; label: string };
  sort: TaskSort;
  onSort: (key: SortKey) => void;
}) {
  const active = sort.key === column.key;
  const Icon = !active ? ArrowUpDown : sort.descending ? ArrowDown : ArrowUp;
  return (
    <TableHead aria-sort={active ? (sort.descending ? "descending" : "ascending") : undefined}>
      <button
        type="button"
        onClick={() => onSort(column.key)}
        className="-mx-1.5 inline-flex items-center gap-1 rounded-md px-1.5 py-1 hover:bg-muted focus-visible:ring-[3px] focus-visible:ring-ring/50 focus-visible:outline-none"
      >
        {column.label}
        <Icon aria-hidden="true" className={cn("size-3.5", !active && "text-muted-foreground")} />
      </button>
    </TableHead>
  );
}
