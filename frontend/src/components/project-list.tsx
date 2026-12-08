"use client";

// Loads a workspace's active or archived projects and shows them as cards that open the project.

import Link from "next/link";
import { useEffect, useState } from "react";

import { LoadError } from "@/components/load-error";
import { ProjectDates } from "@/components/project-dates";
import { AvatarStack } from "@/components/ui/avatar-stack";
import { Badge } from "@/components/ui/badge";
import { errorMessage } from "@/lib/api";
import { projectsApi, type Project } from "@/lib/projects";
import { ROLE_LABEL } from "@/lib/team";

/**
 * Give it a `key` with the workspace and tab, so one list never shows under
 * another's heading.
 */
export function ProjectList({
  workspaceId,
  archived,
  empty,
}: {
  workspaceId: string;
  archived: boolean;
  /** Shown when there are no projects. */
  empty: React.ReactNode;
}) {
  const [projects, setProjects] = useState<Project[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);

  // Next.js hides recent pages instead of removing them, so this also runs
  // when the page is shown again.
  useEffect(() => {
    let outdated = false;
    projectsApi.list(workspaceId, archived).then(
      (list) => {
        if (outdated) return;
        setProjects(list);
        setError(null);
      },
      (err) => {
        if (!outdated) setError(errorMessage(err));
      },
    );
    return () => {
      outdated = true;
    };
  }, [workspaceId, archived, attempt]);

  function retry() {
    setError(null);
    setAttempt((n) => n + 1);
  }

  return (
    <div className="flex flex-col gap-4">
      {error && <LoadError title="Couldn't load projects" body={error} onRetry={retry} />}
      {/* If a reload fails, keep showing the projects from the last one. */}
      {projects === null ? (
        !error && (
          <p role="status" className="text-muted-foreground">
            Loading projects…
          </p>
        )
      ) : projects.length === 0 ? (
        !error && empty
      ) : (
        // Columns depend on the panel's width, not the screen's, because the sidebar takes up space.
        <ul className="grid grid-cols-[repeat(auto-fill,minmax(min(100%,18rem),1fr))] gap-4">
          {projects.map((p) => (
            <li key={p.id} className="min-w-0">
              <ProjectCard project={p} />
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

// ---- card ----

function ProjectCard({ project }: { project: Project }) {
  const managers = project.people.filter((p) => p.role === "manager");
  return (
    <article className="card-glow glow-peach relative flex h-full flex-col gap-4 rounded-2xl bg-card p-5 shadow-card transition-shadow hover:shadow-pop has-focus-visible:outline-2 has-focus-visible:outline-offset-2 has-focus-visible:outline-brand">
      <div className="flex min-h-8 items-center justify-between gap-3">
        <Badge variant="outline" className="font-mono">
          {project.key}
        </Badge>
        {managers.length > 0 ? (
          <span className="flex items-center gap-2">
            <span className="sr-only">Managers:</span>
            <AvatarStack names={managers.map((m) => m.full_name)} max={3} size="md" />
          </span>
        ) : (
          <span className="text-xs text-muted-foreground">No managers</span>
        )}
      </div>

      <div className="flex grow flex-col gap-1">
        <h2 className="line-clamp-2 text-base leading-snug font-semibold tracking-[-0.01em] wrap-anywhere">
          {/* after:inset-0 makes the whole card clickable, but screen readers only read the name. */}
          <Link href={`/projects/${project.id}`} className="outline-none after:absolute after:inset-0 after:rounded-2xl">
            {project.name}
          </Link>
        </h2>
        {project.description && (
          <p className="line-clamp-2 text-muted-foreground wrap-anywhere">{project.description}</p>
        )}
      </div>

      {project.my_role !== "admin" && (
        <p className="text-xs text-muted-foreground">Your role: {ROLE_LABEL[project.my_role]}</p>
      )}
      <ProjectDates project={project} className="border-t border-border pt-4 text-xs" />
    </article>
  );
}
