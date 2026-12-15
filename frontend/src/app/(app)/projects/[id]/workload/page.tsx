"use client";

// Workload view: each person's planned hours per day, red over the workspace's hours per day.
// A link can ask for a week with `?week=YYYY-MM-DD`.

import { Suspense, use } from "react";

import { Workload } from "@/components/workload";
import { weekFromParam } from "@/lib/workload";

type SearchParams = Promise<Record<string, string | string[] | undefined>>;

/** Reads the promise inside Suspense, as the address isn't known when Next.js prerenders. */
function WorkloadAtWeek({ searchParams }: { searchParams: SearchParams }) {
  return <Workload week={weekFromParam(use(searchParams).week)} />;
}

export default function WorkloadPage({ searchParams }: { searchParams: SearchParams }) {
  return (
    <Suspense fallback={<p role="status" className="text-muted-foreground">Loading workload…</p>}>
      <WorkloadAtWeek searchParams={searchParams} />
    </Suspense>
  );
}
