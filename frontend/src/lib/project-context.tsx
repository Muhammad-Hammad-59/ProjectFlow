"use client";

// Loads one project and shares it with that project's pages, which read it with useProject().

import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";

import { ApiError, errorMessage } from "@/lib/api";
import { projectsApi, type Project } from "@/lib/projects";

export interface ProjectFailure {
  /** The project doesn't exist, is in another workspace, or the id is badly formed. */
  notFound: boolean;
  message: string;
}

interface ProjectContextValue {
  project: Project;
  /** Set when reloading failed. `project` is then the last version that loaded. */
  failure: ProjectFailure | null;
  /**
   * Show this version, for example after a save. Ignores any load still in progress.
   * To change only some fields, pass a function: it gets the project showing now,
   * so it can't bring back old values.
   */
  setProject: (update: Project | ((current: Project) => Project)) => void;
  /**
   * Load it again. Keeps showing the current version while it loads.
   * Returns the new version, or null if that failed (see `failure`) or is outdated.
   */
  reload: () => Promise<Project | null>;
}

const ProjectContext = createContext<ProjectContextValue | null>(null);

export interface ProjectFallbackProps {
  /** Null while the project is loading. */
  failure: ProjectFailure | null;
  onRetry: () => void;
}

/**
 * Shows `Fallback` until the project loads.
 * Give it a `key` with the workspace and project id, so one project's data
 * never shows on another's page.
 */
export function ProjectProvider({
  workspaceId,
  projectId,
  Fallback,
  children,
}: {
  workspaceId: string;
  projectId: string;
  Fallback: React.ComponentType<ProjectFallbackProps>;
  children: React.ReactNode;
}) {
  const [project, setLoaded] = useState<Project | null>(null);
  const [failure, setFailure] = useState<ProjectFailure | null>(null);
  // Changes whenever older responses become outdated, so they can be ignored.
  const latest = useRef(0);

  const load = useCallback(() => {
    const request = ++latest.current;
    return projectsApi.get(workspaceId, projectId).then(
      (loaded) => {
        if (request !== latest.current) return null;
        setLoaded(loaded);
        setFailure(null);
        return loaded;
      },
      (err) => {
        if (request !== latest.current) return null;
        const notFound = err instanceof ApiError && (err.status === 404 || err.status === 422);
        // They may have lost access, so stop showing the project. Other errors keep it.
        if (notFound) setLoaded(null);
        setFailure({ notFound, message: errorMessage(err) });
        return null;
      },
    );
  }, [workspaceId, projectId]);

  // Next.js hides recent pages instead of removing them, so this also runs
  // when the project is shown again.
  useEffect(() => {
    load();
    return () => {
      latest.current += 1;
    };
  }, [load]);

  const setProject = useCallback((update: Project | ((current: Project) => Project)) => {
    latest.current += 1;
    setLoaded((current) => (typeof update === "function" ? current && update(current) : update));
    setFailure(null);
  }, []);

  const reload = useCallback(() => {
    setFailure(null);
    return load();
  }, [load]);

  const value = useMemo<ProjectContextValue | null>(
    () => project && { project, failure, setProject, reload },
    [project, failure, setProject, reload],
  );

  if (!project) return <Fallback failure={failure} onRetry={reload} />;
  return <ProjectContext.Provider value={value}>{children}</ProjectContext.Provider>;
}

/** The open project, for pages under /projects/[id] (always loaded there). */
export function useProject(): ProjectContextValue {
  const ctx = useContext(ProjectContext);
  if (!ctx) throw new Error("useProject must be used inside <ProjectProvider>");
  return ctx;
}
