"use client";

// Dialog to create a task in the open project. It can start with a status, for a Board column.

import { useEffect, useRef, useState } from "react";

import { emptyTaskValues, parseEstimate, TaskFields, toTaskCreate } from "@/components/task-fields";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { FormAlert } from "@/components/ui/form";
import { errorMessage } from "@/lib/api";
import { useWorkspace } from "@/lib/auth";
import { useProject } from "@/lib/project-context";
import { tasksApi, type Task, type TaskStatus } from "@/lib/tasks";

/**
 * The parent closes it in `onCreated`, which isn't called if the page was hidden while it
 * saved. `onError` gets every refused save, so the parent can reload what's out of date.
 * Remount with a new `key` each time it opens, so it starts empty.
 */
export function TaskFormDialog({
  open,
  onOpenChange,
  status,
  onCreated,
  onError,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  status?: TaskStatus;
  onCreated: (task: Task) => void;
  onError: (err: unknown) => void;
}) {
  const ws = useWorkspace();
  const { project } = useProject();
  const [values, setValues] = useState(() => emptyTaskValues(status));
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState(false);

  // False once the dialog is removed or its page is hidden, so a slow save can't reopen anything.
  const shown = useRef(false);
  useEffect(() => {
    shown.current = true;
    return () => {
      shown.current = false;
    };
  }, []);

  // On a small screen the form scrolls, and a new error can push its button out of view.
  const errorBox = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (error) errorBox.current?.scrollIntoView({ block: "nearest" });
  }, [error]);

  /** Stay open while saving, so an error can't go unnoticed. */
  function changeOpen(next: boolean) {
    if (!pending) onOpenChange(next);
  }

  async function handleSubmit(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (pending) return;
    // The browser's own check accepts a title made only of spaces.
    if (!values.title.trim()) {
      setError("Enter a title.");
      return;
    }
    if (values.kind === "task" && parseEstimate(values.estimate) === null) {
      setError("Enter an estimate from 0 to 9999, with up to 2 decimal places.");
      return;
    }
    setError(null);
    setPending(true);
    try {
      const created = await tasksApi.create(ws.id, project.id, toTaskCreate(values));
      if (shown.current) onCreated(created);
    } catch (err) {
      setError(errorMessage(err));
      setPending(false);
      onError(err);
    }
  }

  return (
    <Dialog open={open} onOpenChange={changeOpen}>
      <DialogContent className="max-h-[calc(100dvh-2rem)] overflow-y-auto sm:max-w-lg">
        <form onSubmit={handleSubmit} className="grid min-w-0 gap-5">
          <DialogHeader>
            <DialogTitle>New task</DialogTitle>
            <DialogDescription>It goes at the end of its status column.</DialogDescription>
          </DialogHeader>

          <TaskFields idPrefix="nt" values={values} onChange={setValues} disabled={pending} />

          {error && (
            <div ref={errorBox} className="scroll-my-4">
              <FormAlert title={error} />
            </div>
          )}

          <DialogFooter>
            <Button type="button" variant="outline" disabled={pending} onClick={() => changeOpen(false)}>
              Cancel
            </Button>
            <Button type="submit" disabled={pending}>
              {pending ? "Creating task…" : "Create task"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
