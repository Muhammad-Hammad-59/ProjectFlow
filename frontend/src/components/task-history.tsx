"use client";

// The task panel's History section: this task's changes, including links where others wait for
// it. Closed at first, and loaded only when opened, so opening a task stays quick.

import { ChevronDown, ChevronRight } from "lucide-react";
import { useState } from "react";

import { ActivityFeed } from "@/components/activity-feed";
import { activityApi } from "@/lib/activity";
import { useWorkspace } from "@/lib/auth";
import { useProject } from "@/lib/project-context";
import type { Task } from "@/lib/tasks";

export function TaskHistory({ task }: { task: Task }) {
  const ws = useWorkspace();
  const { project } = useProject();
  const [open, setOpen] = useState(false);
  const Icon = open ? ChevronDown : ChevronRight;
  return (
    <section aria-labelledby="tp-history" className="flex flex-col gap-3 border-t border-border pt-5">
      <h3 id="tp-history" className="text-[13px] font-medium">
        <button
          type="button"
          aria-expanded={open}
          aria-controls="tp-history-feed"
          onClick={() => setOpen((o) => !o)}
          className="-mx-1 inline-flex items-center gap-1 rounded-md px-1 py-0.5 hover:bg-muted focus-visible:ring-[3px] focus-visible:ring-ring/50 focus-visible:outline-none"
        >
          <Icon aria-hidden="true" className="size-4" />
          History
        </button>
      </h3>
      {open && (
        <div id="tp-history-feed">
          <ActivityFeed
            load={(before) => activityApi.task(ws.id, project.id, task.id, before)}
            // A saved change to this task gives it a new version, so its history loads again.
            reloadKey={`${ws.id}:${project.id}:${task.id}:${task.version}`}
            projectKey={project.key}
          />
        </div>
      )}
    </section>
  );
}
