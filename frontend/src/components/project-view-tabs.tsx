"use client";

// Tabs that switch between a project's Overview, its views and its Activity.

import { CalendarRange, History, Info, List, SquareKanban, Users } from "lucide-react";

import { NavTabs } from "@/components/nav-tabs";

/**
 * `urlId` is the id exactly as it is in the address. The server also accepts capital
 * letters, and links to its lowercase id wouldn't match, so no tab would look active.
 */
export function ProjectViewTabs({ urlId }: { urlId: string }) {
  const base = `/projects/${urlId}`;
  return (
    <NavTabs
      label="Project views"
      tabs={[
        { href: base, label: "Overview", icon: Info, exact: true },
        { href: `${base}/board`, label: "Board", icon: SquareKanban },
        { href: `${base}/list`, label: "List", icon: List },
        { href: `${base}/timeline`, label: "Timeline", icon: CalendarRange },
        { href: `${base}/workload`, label: "Workload", icon: Users },
        { href: `${base}/activity`, label: "Activity", icon: History },
      ]}
    />
  );
}
