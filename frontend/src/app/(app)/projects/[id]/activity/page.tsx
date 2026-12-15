"use client";

// A project's Activity tab: who changed what, and when, newest first. Anyone who can see the
// project can read it, viewers included.

import { ActivityFeed } from "@/components/activity-feed";
import { activityApi } from "@/lib/activity";
import { useWorkspace } from "@/lib/auth";
import { useProject } from "@/lib/project-context";

export default function ActivityPage() {
  const ws = useWorkspace();
  const { project } = useProject();
  return (
    <div className="max-w-3xl rounded-2xl bg-card px-6 py-3 shadow-card">
      <h2 className="sr-only">Activity</h2>
      <ActivityFeed
        load={(before) => activityApi.project(ws.id, project.id, before)}
        reloadKey={`${ws.id}:${project.id}`}
        projectKey={project.key}
        emptyText="Nothing has changed in this project yet."
      />
    </div>
  );
}
