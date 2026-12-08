"use client";

// useTasks(): loads the open project's tasks for the List and Board, and keeps them up to date.

import { useCallback, useEffect, useRef, useState } from "react";

import { ApiError, errorMessage } from "@/lib/api";
import { useWorkspace } from "@/lib/auth";
import { useProject } from "@/lib/project-context";
import { tasksApi, type Task } from "@/lib/tasks";

export interface TasksState {
  /** Null until the first load succeeds. */
  tasks: Task[] | null;
  /** Set when the last load failed. `tasks` then keeps the last version that loaded. */
  failure: string | null;
  /** Load again, keeping the current tasks visible. Resolves false if it failed or is outdated. */
  reload: () => Promise<boolean>;
  /** Show a task the server just returned, straight away. Ignores any load still in progress. */
  showTask: (task: Task) => void;
}

/** Only on pages under /projects/[id]. */
export function useTasks(): TasksState {
  const ws = useWorkspace();
  const { project, reload: reloadProject } = useProject();
  const projectId = project.id;
  const [tasks, setTasks] = useState<Task[] | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  // Changes whenever older responses become outdated, so they can be ignored.
  const latest = useRef(0);

  const load = useCallback(() => {
    const request = ++latest.current;
    return tasksApi.list(ws.id, projectId).then(
      (loaded) => {
        if (request !== latest.current) return false;
        setTasks(loaded);
        setFailure(null);
        return true;
      },
      (err) => {
        if (request !== latest.current) return false;
        setFailure(errorMessage(err));
        // They may have lost access. Reloading the project shows "Project not found" if so.
        if (err instanceof ApiError && err.status === 404) reloadProject();
        return false;
      },
    );
  }, [ws.id, projectId, reloadProject]);

  // Next.js hides recent pages instead of removing them, so this also runs when the page is shown again.
  useEffect(() => {
    load();
    return () => {
      latest.current += 1;
    };
  }, [load]);

  const reload = useCallback(() => {
    setFailure(null);
    return load();
  }, [load]);

  const showTask = useCallback((task: Task) => {
    latest.current += 1;
    setTasks((current) => {
      if (!current) return [task];
      return current.some((t) => t.id === task.id)
        ? current.map((t) => (t.id === task.id ? task : t))
        : [...current, task];
    });
  }, []);

  return { tasks, failure, reload, showTask };
}
