"use client";

// What the List, Board, Timeline and Workload share: the tasks, the New task form, the task panel, the close-subtasks
// question, messages, and what happens when the page is hidden.

import { useLayoutEffect, useRef, useState } from "react";

import { ConfirmDialog, type ConfirmRequest } from "@/components/confirm-dialog";
import { TaskFormDialog } from "@/components/task-form-dialog";
import { TaskPanel, type PanelFocus } from "@/components/task-panel";
import { Button } from "@/components/ui/button";
import { FormAlert } from "@/components/ui/form";
import { ApiError } from "@/lib/api";
import { useProject } from "@/lib/project-context";
import { canEditTasks, type Task, type TaskStatus } from "@/lib/tasks";
import { useTasks } from "@/lib/use-tasks";

// The server says no with these when something has changed since the tasks loaded.
const OUT_OF_DATE = [403, 404, 409];

/** The question before a parent moves to Done, shared by the List, Board and panel. */
export function closeSubtasksRequest(task: Task, open: number, run: () => Promise<void>): ConfirmRequest {
  const count = open === 1 ? "1 open subtask" : `${open} open subtasks`;
  return {
    title: `Close ${count} too?`,
    body: `${task.key} can only be Done when all its subtasks are. This marks it and its open subtasks as Done.`,
    confirmLabel: "Close all and finish",
    run,
  };
}

export function useTaskView() {
  const { project, reload: reloadProject } = useProject();
  const { tasks, failure, reload, showTask } = useTasks();
  // Never use the workspace role here: a workspace member can be a viewer in this project.
  const editable = canEditTasks(project);

  const [newStatus, setNewStatus] = useState<TaskStatus | null>(null); // the New task form, if open
  const [formKey, setFormKey] = useState(0);
  const [confirm, setConfirm] = useState<ConfirmRequest | null>(null);
  const confirmClosed = useRef<(() => void) | null>(null);
  const [error, setError] = useState<{ title: string; body: string } | null>(null);
  const [done, setDone] = useState(""); // read out by screen readers
  const [notice, setNotice] = useState<string | null>(null);
  const [openId, setOpenId] = useState<string | null>(null); // the task in the panel
  const [focus, setFocus] = useState<PanelFocus | null>(null); // the field the panel starts in
  const [hides, setHides] = useState(0); // how many times this page has been hidden

  // Don't show old messages or open dialogs when the page is shown again. Unsaved changes in
  // the panel are lost, as in other forms.
  useLayoutEffect(
    () => () => {
      setNewStatus(null);
      setOpenId(null);
      setConfirm(null);
      confirmClosed.current?.();
      confirmClosed.current = null;
      setError(null);
      setNotice(null);
      setDone("");
      setHides((n) => n + 1);
    },
    [],
  );

  // The open task is gone after a successful reload: someone else deleted it.
  const openTask = openId && tasks ? (tasks.find((t) => t.id === openId) ?? null) : null;
  if (openId && tasks && !openTask) {
    setOpenId(null);
    setNotice("This task was deleted.");
  }

  /** Clear the last messages before a new change. */
  function startChange() {
    setError(null);
    setNotice(null);
    setDone("");
  }

  function openPanel(id: string, field: PanelFocus | null = null) {
    setNotice(null);
    setFocus(field);
    setOpenId(id);
    reload(); // so the panel starts from the latest version
  }

  function openNew(status: TaskStatus = "todo") {
    startChange();
    setFormKey((n) => n + 1);
    setNewStatus(status);
  }

  /** After a refusal, show what's true now, or trying again would keep failing. */
  function refused(err: unknown) {
    if (err instanceof ApiError && OUT_OF_DATE.includes(err.status)) {
      reload();
      reloadProject();
    }
  }

  /**
   * Show the saved task straight away, then reload: others may have changed too, like a parent,
   * or other tasks' dates and the project's projected end after a recalculation.
   */
  function saved(task: Task | null, message: string) {
    if (task) showTask(task);
    reload();
    setDone(message);
    return reloadProject(); // so a change that moved dates can compare the new projected end
  }

  /** Ask a question. `onClosed` runs however it closes: after the change, or on Cancel. */
  function ask(request: ConfirmRequest, onClosed?: () => void) {
    confirmClosed.current = onClosed ?? null;
    setConfirm(request);
  }

  function closeConfirm() {
    setConfirm(null);
    confirmClosed.current?.();
    confirmClosed.current = null;
  }

  /** Errors and notices, to show above the List or Board. */
  const messages = (
    <>
      {/* A later reload failed: keep showing the tasks that loaded. */}
      {tasks !== null && failure && (
        <div className="flex flex-wrap items-center gap-3">
          <FormAlert title="Couldn't refresh the tasks" body={failure} />
          <Button variant="outline" onClick={reload}>
            Try again
          </Button>
        </div>
      )}
      {error && <FormAlert title={error.title} body={error.body} />}
      {notice && (
        <p role="status" className="rounded-lg bg-subtle px-3.5 py-3">
          {notice}
        </p>
      )}
      <p role="status" className="sr-only">
        {done}
      </p>
    </>
  );

  const dialogs = (
    <>
      <TaskFormDialog
        key={`new-${formKey}-${hides}`}
        open={newStatus !== null}
        status={newStatus ?? undefined}
        onOpenChange={(open) => {
          if (!open) setNewStatus(null);
        }}
        onCreated={(task) => {
          setNewStatus(null);
          saved(task, `${task.key} was created.`);
        }}
        onError={refused}
      />
      <TaskPanel
        task={openTask}
        tasks={tasks ?? []}
        focus={focus}
        onClose={() => setOpenId(null)}
        onOpen={(id) => openPanel(id)}
        onSaved={saved}
        onRefused={refused}
        onDeleted={(message) => {
          setOpenId(null);
          saved(null, message);
        }}
      />
      <ConfirmDialog key={`confirm-${hides}`} request={confirm} onClose={closeConfirm} />
    </>
  );

  return {
    tasks,
    failure,
    reload,
    editable,
    setError,
    setNotice,
    startChange,
    openPanel,
    openNew,
    refused,
    saved,
    ask,
    messages,
    dialogs,
  };
}
