"use client";

// Task panel: view, edit and delete one task, manage its subtasks and links, read and add comments,
// and see its history. It slides in from the right, and fills the screen on phones. Viewers, and
// everyone on archived projects, see plain text.

import { CornerUpLeft, Trash2 } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import type { ConfirmRequest } from "@/components/confirm-dialog";
import { InlineConfirm } from "@/components/inline-confirm";
import { SchedulePreview } from "@/components/schedule-preview";
import { TaskComments } from "@/components/task-comments";
import { TaskHistory } from "@/components/task-history";
import { TaskLinks } from "@/components/task-links";
import { MilestoneIcon, ScheduleSummary } from "@/components/task-schedule";
import {
  changedTaskFields,
  parseEstimate,
  taskValues,
  TaskFields,
  type TaskValues,
} from "@/components/task-fields";
import { PriorityBadge, StatusBadge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import { FormAlert } from "@/components/ui/form";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { ApiError, errorMessage } from "@/lib/api";
import { useWorkspace } from "@/lib/auth";
import { useProject } from "@/lib/project-context";
import { needsPreview, planChangedMessage, previewApi, scheduleChanges, type Preview } from "@/lib/scheduling";
import {
  STATUSES,
  STATUS_LABEL,
  canEditTasks,
  estimateLabel,
  heldByStartDate,
  openSubtasks,
  tasksApi,
  type Task,
  type TaskStatus,
  type TaskUpdate,
} from "@/lib/tasks";
import { cn } from "@/lib/utils";
import { formatDay } from "@/lib/workspace";

const SAVE_FIRST = "Save or discard your changes first.";

export interface TaskPanelProps {
  /** The open task, as loaded now. Null when the panel is closed. */
  task: Task | null;
  /** Every task in the project, for its subtasks and parent. */
  tasks: Task[];
  onClose: () => void;
  /** Open another task in the panel: a subtask or the parent. */
  onOpen: (id: string) => void;
  /** Something changed. Show `task` if there is one, then reload, and announce `message`. */
  onSaved: (task: Task | null, message: string) => void;
  /** A change was refused. Reload whatever may be out of date. */
  onRefused: (err: unknown) => void;
  /** The open task was deleted. Close the panel, then reload. */
  onDeleted: (message: string) => void;
  /** The field to start in, such as the owner when reassigning from the Workload, or the
   * comments when opened from a mention. Ignored if the task doesn't show it (a viewer, or a
   * parent's start date). */
  focus?: PanelFocus | null;
}

export type PanelFocus = "owner" | "start" | "comments";

export function TaskPanel({ task, focus, ...props }: TaskPanelProps) {
  // The open form says whether it can close: it may have unsaved changes or a save running.
  const canCloseRef = useRef<() => boolean>(() => true);
  return (
    <Dialog
      open={task !== null}
      onOpenChange={(open) => {
        if (!open && canCloseRef.current()) props.onClose();
      }}
    >
      <DialogContent
        // The ids come from TaskFields' "tp" prefix. A field that isn't there or isn't ready yet
        // (the owner waits for the people) leaves the usual focus; TaskFields moves it when ready.
        initialFocus={() => {
          const field = focus ? (document.getElementById(`tp-${focus}`) as HTMLInputElement | null) : null;
          return field && !field.disabled ? field : true;
        }}
        className="top-0 right-0 left-auto flex h-dvh max-h-dvh w-full max-w-full translate-x-0 translate-y-0 flex-col gap-0 overflow-y-auto rounded-none p-0 sm:max-w-xl sm:rounded-l-2xl data-closed:slide-out-to-right data-closed:zoom-out-100 data-open:slide-in-from-right data-open:zoom-in-100"
      >
        {/* A new key for each task, so one task's form never shows another's values. */}
        {task && <PanelBody key={task.id} task={task} focus={focus} canCloseRef={canCloseRef} {...props} />}
      </DialogContent>
    </Dialog>
  );
}

// ---- the open task ----

function PanelBody({
  task: live,
  tasks,
  canCloseRef,
  onClose,
  onOpen,
  onSaved,
  onRefused,
  onDeleted,
  focus,
}: Omit<TaskPanelProps, "task"> & { task: Task; canCloseRef: React.RefObject<() => boolean> }) {
  const ws = useWorkspace();
  const { project, reload: reloadProject } = useProject();
  const editable = canEditTasks(project);

  // The version being edited. It follows newer versions only while nothing is unsaved: sending a
  // newer version with these older values would overwrite someone else's changes.
  const [base, setBase] = useState(live);
  const [values, setValues] = useState<TaskValues>(() => taskValues(live));
  const [error, setError] = useState<{ title: string; body: string } | null>(null);
  const [conflict, setConflict] = useState(false); // the task changed, so offer the latest version
  const [notice, setNotice] = useState<string | null>(null);
  const [pending, setPending] = useState<string | null>(null); // what is saving
  const [ask, setAsk] = useState<ConfirmRequest | null>(null);
  // What the change would do, shown before saving an estimate or kind change.
  const [preview, setPreview] = useState<{ result: Preview; changes: Omit<TaskUpdate, "version"> } | null>(null);
  const [newSubtask, setNewSubtask] = useState("");
  const [commentDraft, setCommentDraft] = useState(false); // unsent comment text

  const subtasks = tasks
    .filter((t) => t.parent_id === live.id)
    .sort((a, b) => a.number - b.number);
  const parent = live.parent_id ? tasks.find((t) => t.id === live.parent_id) : undefined;
  const changes = changedTaskFields(base, values, subtasks.length > 0);
  // A milestone's estimate field is hidden and never sent, so its text doesn't matter.
  const badEstimate = values.kind === "task" && parseEstimate(values.estimate) === null;
  const dirty = Object.keys(changes).length > 0 || badEstimate;

  // With nothing unsaved, take the newer values and their version together. Adding or reopening a
  // subtask changes the parent too, and keeping the old version would cause a false conflict.
  if (!dirty && !conflict && live.version > base.version) {
    setBase(live);
    setValues(taskValues(live));
  }

  useEffect(() => {
    canCloseRef.current = () => {
      if (pending) return false;
      if (!dirty && !commentDraft) return true;
      setAsk({
        title: "Discard your changes?",
        body: dirty
          ? `Your changes to ${live.key} haven't been saved.`
          : `Your comment on ${live.key} hasn't been sent.`,
        confirmLabel: "Discard",
        destructive: true,
        run: async () => onClose(),
      });
      return false;
    };
  });

  // On a small screen the panel scrolls, and a new message can be out of view.
  const messages = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (error || ask) messages.current?.scrollIntoView({ block: "nearest" });
  }, [error, ask]);

  // ---- saving ----

  /** Shows the error, reloads what may be out of date, and works out whether it was an edit conflict. */
  async function failed(err: unknown, title: string, checkConflict = false) {
    setError({ title, body: errorMessage(err) });
    onRefused(err);
    if (!checkConflict || !(err instanceof ApiError && err.status === 409)) return;
    // Other rules also return 409. Only offer the latest version if the task really changed.
    try {
      const latest = await tasksApi.get(ws.id, project.id, base.id);
      setConflict(latest.version !== base.version);
    } catch {
      // Deleted or no access: the reload closes the panel or the project.
    }
  }

  /** `agreed` is the preview the user said yes to, to say if the plan changed meanwhile. */
  async function save(update: Omit<TaskUpdate, "version">, closeSubtasks: boolean, agreed?: Preview) {
    setPending("saving");
    setError(null);
    setNotice(null);
    setConflict(false);
    try {
      const saved = await tasksApi.update(ws.id, project.id, base.id, {
        version: base.version,
        ...update,
        ...(closeSubtasks && { close_subtasks: true }),
      });
      setBase(saved);
      setValues(taskValues(saved));
      onSaved(saved, `${saved.key} was saved.`);
      // Not awaited: the panel stays closable while this loads.
      if (agreed) {
        reloadProject().then((latest) => latest && setNotice(planChangedMessage(agreed, latest.projected_end_date)));
      }
    } catch (err) {
      await failed(err, `Couldn't save ${base.key}`, true);
    } finally {
      setPending(null);
    }
  }

  function handleSubmit(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (pending || !dirty) return;
    setNotice(null);
    // The browser's own check accepts a title made only of spaces.
    if (!values.title.trim()) {
      setError({ title: "Enter a title.", body: "" });
      return;
    }
    if (badEstimate) {
      setError({ title: "Enter an estimate from 0 to 9999, with up to 2 decimal places.", body: "" });
      return;
    }
    const schedule = scheduleChanges(changes);
    if (schedule) checkPlan(changes, schedule);
    else proceed(changes);
  }

  /** Asks the server what the change would do, then asks the user only if it matters. */
  async function checkPlan(update: Omit<TaskUpdate, "version">, schedule: Parameters<typeof previewApi.task>[3]) {
    setPending("previewing");
    setError(null);
    setConflict(false);
    let result: Preview;
    try {
      result = await previewApi.task(ws.id, project.id, base.id, schedule);
    } catch (err) {
      await failed(err, `Couldn't save ${base.key}`, true);
      return;
    } finally {
      setPending(null);
    }
    if (needsPreview(result, base.id)) setPreview({ result, changes: update });
    else proceed(update);
  }

  /** The Done question if needed, then the save. */
  function proceed(changes: Omit<TaskUpdate, "version">, agreed?: Preview) {
    const open = changes.status === "done" ? openSubtasks(live, tasks) : [];
    if (open.length > 0) {
      setError(null);
      const count = open.length === 1 ? "1 open subtask" : `${open.length} open subtasks`;
      setAsk({
        title: `Close ${count} too?`,
        body: `${base.key} can only be Done when all its subtasks are. This saves your changes and marks its open subtasks as Done.`,
        confirmLabel: "Close all and finish",
        run: () => save(changes, true, agreed),
      });
      return;
    }
    save(changes, false, agreed);
  }

  async function loadLatest() {
    setPending("loading");
    try {
      const latest = await tasksApi.get(ws.id, project.id, base.id);
      setBase(latest);
      setValues(taskValues(latest));
      setError(null);
      setConflict(false);
      setNotice("This is the latest version. Make your changes again, then save.");
    } catch (err) {
      setError({ title: "Couldn't load the latest version", body: errorMessage(err) });
      onRefused(err);
    } finally {
      setPending(null);
    }
  }

  function discard() {
    setBase(live);
    setValues(taskValues(live));
    setError(null);
    setConflict(false);
    setNotice(null);
  }

  function askDelete() {
    setError(null);
    const others = subtasks.length === 1 ? "Its 1 subtask" : `Its ${subtasks.length} subtasks`;
    setAsk({
      title: `Delete ${base.key}?`,
      body: subtasks.length > 0 ? `${others} will also be deleted.` : `“${base.title}” will be deleted.`,
      confirmLabel: "Delete",
      destructive: true,
      run: async () => {
        setPending("deleting");
        try {
          await tasksApi.remove(ws.id, project.id, base.id);
          onDeleted(`${base.key} was deleted.`);
        } catch (err) {
          await failed(err, `Couldn't delete ${base.key}`);
        } finally {
          setPending(null);
        }
      },
    });
  }

  // ---- subtasks ----

  async function subtaskChange(id: string, run: () => Promise<Task | null>, done: string, title: string) {
    setPending(id);
    setError(null);
    setNotice(null);
    try {
      onSaved(await run(), done);
    } catch (err) {
      await failed(err, title);
    } finally {
      setPending(null);
    }
  }

  async function addSubtask(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const title = newSubtask.trim();
    if (!title || pending || dirty) return;
    await subtaskChange(
      "new",
      async () => {
        const created = await tasksApi.create(ws.id, project.id, { title, parent_id: base.id });
        setNewSubtask("");
        return created;
      },
      `Subtask “${title}” was added.`,
      "Couldn't add the subtask",
    );
  }

  function subtaskStatus(sub: Task, status: TaskStatus) {
    subtaskChange(
      sub.id,
      () => tasksApi.update(ws.id, project.id, sub.id, { version: sub.version, status }),
      `${sub.key} is now ${STATUS_LABEL[status]}.`,
      `Couldn't change the status of ${sub.key}`,
    );
  }

  function askDeleteSubtask(sub: Task) {
    setError(null);
    setAsk({
      title: `Delete ${sub.key}?`,
      body: `The subtask “${sub.title}” will be deleted.`,
      confirmLabel: "Delete",
      destructive: true,
      run: () =>
        subtaskChange(
          sub.id,
          async () => {
            await tasksApi.remove(ws.id, project.id, sub.id);
            return null;
          },
          `${sub.key} was deleted.`,
          `Couldn't delete ${sub.key}`,
        ),
    });
  }

  // ---- layout ----

  const busy = pending !== null || ask !== null || preview !== null;
  const subtasksLocked = !editable || dirty || busy;
  // The server refuses subtasks under a linked task: only tasks without subtasks can be linked.
  const linked = live.waits_for.length > 0 || tasks.some((t) => t.waits_for.includes(live.id));
  // So is a task with a "don't start before" date.
  const held = live.start_no_earlier_than !== null;
  const startNote = !held || !live.scheduled_start
    ? undefined
    : heldByStartDate(live, tasks, project.start_date)
      ? `Starts ${formatDay(live.scheduled_start)} because of this date.`
      : live.start_no_earlier_than! <= project.start_date
        ? "The project doesn't start before this date anyway."
        : "The tasks it waits for already start it after this date.";
  const noSubtasks = linked || held;

  return (
    <div className="flex min-h-full flex-col gap-6 p-6">
      <div className="flex flex-col gap-2 pr-8">
        {parent && (
          <button
            type="button"
            disabled={dirty || busy}
            onClick={() => onOpen(parent.id)}
            title={dirty ? SAVE_FIRST : undefined}
            className="inline-flex items-center gap-1.5 self-start text-xs text-link hover:underline disabled:text-muted-foreground disabled:no-underline"
          >
            <CornerUpLeft aria-hidden="true" className="size-3.5" />
            Part of {parent.key} · {parent.title}
          </button>
        )}
        <span className={cn("font-mono text-xs text-muted-foreground", live.is_critical && "text-critical")}>
          {live.key}
        </span>
        <DialogTitle className="flex items-center gap-2 wrap-anywhere">
          {live.kind === "milestone" && <MilestoneIcon className="text-muted-foreground" />}
          {base.title}
        </DialogTitle>
        <DialogDescription className={editable ? "sr-only" : undefined}>
          {editable
            ? "Edit the task, then save."
            : project.archived_at
              ? "This project is archived, so its tasks can't be changed."
              : "You can view this task, but not change it."}
        </DialogDescription>
        <ScheduleSummary task={live} isParent={subtasks.length > 0} />
      </div>

      {editable ? (
        <form onSubmit={handleSubmit} className="grid min-w-0 gap-5">
          <TaskFields
            idPrefix="tp"
            values={values}
            onChange={(next) => {
              setValues(next);
              setNotice(null);
            }}
            disabled={busy}
            current={base.owner}
            subtaskEstimate={subtasks.length > 0 ? estimateLabel(live, tasks) : undefined}
            milestoneAllowed={!live.parent_id && subtasks.length === 0}
            startAllowed={subtasks.length === 0}
            startNote={startNote}
            focusField={focus === "comments" ? null : focus}
          />
          <div className="flex flex-wrap gap-2">
            <Button type="submit" disabled={!dirty || busy}>
              {pending === "saving" ? "Saving…" : pending === "previewing" ? "Checking the plan…" : "Save changes"}
            </Button>
            {dirty && (
              <Button type="button" variant="outline" disabled={busy} onClick={discard}>
                Discard changes
              </Button>
            )}
          </div>
        </form>
      ) : (
        <ReadOnlyTask task={live} tasks={tasks} />
      )}

      <div ref={messages} className="grid scroll-my-4 gap-3 empty:hidden">
        {error && <FormAlert title={error.title} body={error.body || undefined} />}
        {conflict && (
          <div className="grid gap-2">
            <p className="text-muted-foreground">Loading the latest version will replace your unsaved changes.</p>
            <Button type="button" variant="outline" disabled={busy} onClick={loadLatest} className="justify-self-start">
              {pending === "loading" ? "Loading…" : "Load latest version"}
            </Button>
          </div>
        )}
        {notice && (
          <p role="status" className="text-muted-foreground">
            {notice}
          </p>
        )}
        {ask && <InlineConfirm request={ask} onClose={() => setAsk(null)} />}
        {preview && (
          <SchedulePreview
            preview={preview.result}
            onSave={() => {
              setPreview(null);
              proceed(preview.changes, preview.result);
            }}
            onDiscard={() => {
              // The values stay, so they can be changed and checked again.
              setPreview(null);
              setNotice("Nothing was saved.");
            }}
          />
        )}
      </div>

      {/* Milestones can't have subtasks; a saved one shows none. */}
      {!live.parent_id && live.kind === "task" && (
        <section aria-labelledby="tp-subtasks" className="flex flex-col gap-3 border-t border-border pt-5">
          <h3 id="tp-subtasks" className="flex items-baseline justify-between gap-3 text-[13px] font-medium">
            Subtasks
            {subtasks.length > 0 && (
              <span className="text-xs font-normal text-muted-foreground">
                {live.subtasks_done} of {live.subtasks_total} done
              </span>
            )}
          </h3>
          {subtasks.length === 0 && <p className="text-muted-foreground">No subtasks.</p>}
          <ul className="flex flex-col gap-2">
            {subtasks.map((sub) => (
              <li key={sub.id} className="flex min-w-0 flex-wrap items-center gap-2">
                <button
                  type="button"
                  disabled={dirty || busy}
                  onClick={() => onOpen(sub.id)}
                  className="min-w-32 flex-1 text-left wrap-anywhere hover:underline disabled:no-underline"
                >
                  <span className="mr-2 font-mono text-xs text-muted-foreground">{sub.key}</span>
                  {sub.title}
                </button>
                {editable ? (
                  <>
                    <Select
                      aria-label={`Status of ${sub.key}`}
                      value={sub.status}
                      disabled={subtasksLocked}
                      onChange={(e) => subtaskStatus(sub, e.target.value as TaskStatus)}
                      className="w-36"
                    >
                      {STATUSES.map((s) => (
                        <option key={s} value={s}>
                          {STATUS_LABEL[s]}
                        </option>
                      ))}
                    </Select>
                    <Button
                      type="button"
                      variant="ghost"
                      size="icon-sm"
                      aria-label={`Delete ${sub.key}`}
                      title="Delete subtask"
                      disabled={subtasksLocked}
                      onClick={() => askDeleteSubtask(sub)}
                      className="text-muted-foreground hover:text-critical"
                    >
                      <Trash2 />
                    </Button>
                  </>
                ) : (
                  <StatusBadge status={sub.status} />
                )}
              </li>
            ))}
          </ul>
          {editable && (
            <form onSubmit={addSubtask} className="flex gap-2">
              <Input
                aria-label="New subtask title"
                placeholder="Add a subtask"
                maxLength={200}
                autoComplete="off"
                disabled={subtasksLocked || noSubtasks}
                value={newSubtask}
                onChange={(e) => setNewSubtask(e.target.value)}
                className="min-w-0 flex-1"
              />
              <Button type="submit" variant="outline" disabled={subtasksLocked || noSubtasks || !newSubtask.trim()}>
                {pending === "new" ? "Adding…" : "Add"}
              </Button>
            </form>
          )}
          {editable && dirty && <p className="text-xs text-muted-foreground">{SAVE_FIRST}</p>}
          {editable && !dirty && linked && (
            <p className="text-xs text-muted-foreground">Remove this task&apos;s links before adding subtasks.</p>
          )}
          {editable && !dirty && !linked && held && (
            <p className="text-xs text-muted-foreground">Clear this task&apos;s start date before adding subtasks.</p>
          )}
        </section>
      )}

      <TaskLinks
        task={live}
        tasks={tasks}
        editable={editable}
        locked={subtasksLocked}
        note={editable && dirty ? SAVE_FIRST : undefined}
        change={subtaskChange}
      />

      <TaskComments task={live} onRefused={onRefused} onDraftChange={setCommentDraft} />

      <TaskHistory task={live} />

      {editable && (
        <div className="mt-auto border-t border-border pt-5">
          <Button
            type="button"
            variant="outline"
            disabled={busy}
            onClick={askDelete}
            className="text-critical hover:text-critical"
          >
            <Trash2 data-icon="inline-start" />
            Delete task
          </Button>
        </div>
      )}
    </div>
  );
}

// ---- pieces ----

function ReadOnlyTask({ task, tasks }: { task: Task; tasks: Task[] }) {
  return (
    <dl className="grid gap-4 sm:grid-cols-2">
      <Detail label="Status">
        <StatusBadge status={task.status} />
      </Detail>
      <Detail label="Priority">
        <PriorityBadge priority={task.priority} />
      </Detail>
      <Detail label="Owner">{task.owner?.full_name ?? <span className="text-muted-foreground">Unassigned</span>}</Detail>
      <Detail label="Estimate">{estimateLabel(task, tasks)}</Detail>
      {task.start_no_earlier_than && <Detail label="Don't start before">{formatDay(task.start_no_earlier_than)}</Detail>}
      <div className="sm:col-span-2">
        <Detail label="Description">
          {task.description ? (
            <p className="wrap-anywhere whitespace-pre-wrap">{task.description}</p>
          ) : (
            <span className="text-muted-foreground">No description.</span>
          )}
        </Detail>
      </div>
    </dl>
  );
}

function Detail({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex flex-col gap-1">
      <dt className="text-[13px] font-medium text-muted-foreground">{label}</dt>
      <dd>{children}</dd>
    </div>
  );
}
