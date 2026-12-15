"use client";

// List view: the project's tasks in a sortable, filterable table. A link can open a task's
// panel with `?task=<id>`, and `&at=comments` starts it at the comments (the bell uses both).

import { Suspense, use } from "react";

import { TaskList, type TaskLink } from "@/components/task-list";

type SearchParams = Promise<Record<string, string | string[] | undefined>>;

function linkFrom(params: Record<string, string | string[] | undefined>): TaskLink | null {
  const task = params.task;
  if (typeof task !== "string" || !task) return null;
  return { task, comments: params.at === "comments" };
}

/** Reads the promise inside Suspense, as the address isn't known when Next.js prerenders. */
function ListWithLink({ searchParams }: { searchParams: SearchParams }) {
  return <TaskList link={linkFrom(use(searchParams))} />;
}

export default function ListPage({ searchParams }: { searchParams: SearchParams }) {
  return (
    <Suspense fallback={<p role="status" className="text-muted-foreground">Loading tasks…</p>}>
      <ListWithLink searchParams={searchParams} />
    </Suspense>
  );
}
