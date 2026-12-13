"use client";

// The task panel's links section: the tasks this one waits for (with add and remove for editors)
// and, read-only, the tasks that wait for it. Each change saves straight away and the server
// recalculates the dates.

import { X } from "lucide-react";
import { useState } from "react";

import { ScheduleDay } from "@/components/task-schedule";
import { Button } from "@/components/ui/button";
import { Select } from "@/components/ui/select";
import { useWorkspace } from "@/lib/auth";
import { useProject } from "@/lib/project-context";
import { linksApi, type Task } from "@/lib/tasks";

/**
 * `locked` while the panel has unsaved changes or another save is running; `note` says why.
 * `change` runs a save the panel's way (busy state, messages, reload).
 */
export function TaskLinks({
  task,
  tasks,
  editable,
  locked,
  note,
  change,
}: {
  task: Task;
  tasks: readonly Task[];
  editable: boolean;
  locked: boolean;
  note?: string;
  change: (pendingId: string, run: () => Promise<Task | null>, done: string, failTitle: string) => Promise<void>;
}) {
  const ws = useWorkspace();
  const { project } = useProject();
  const [choice, setChoice] = useState("");

  const byNumber = (a: Task, b: Task) => a.number - b.number;
  const byId = new Map(tasks.map((t) => [t.id, t]));
  const parents = new Set(tasks.flatMap((t) => (t.parent_id ? [t.parent_id] : [])));
  // A predecessor missing from the list was deleted meanwhile; the reload drops it.
  const waitsFor = task.waits_for.flatMap((id) => byId.get(id) ?? []);
  const blocks = tasks.filter((t) => t.waits_for.includes(task.id)).sort(byNumber);
  // Only tasks without subtasks can be linked. A task that would close a loop is still offered,
  // so the server's message can name the loop.
  const options = tasks
    .filter((t) => t.id !== task.id && !parents.has(t.id) && !task.waits_for.includes(t.id))
    .sort(byNumber);
  // The choice is dropped if that task can't be picked any more (linked, deleted, now a parent).
  const picked = options.some((t) => t.id === choice) ? choice : "";

  async function add(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const before = byId.get(picked);
    if (!before || locked) return;
    await change(
      "link",
      async () => {
        const saved = await linksApi.add(ws.id, project.id, task.id, before.id);
        setChoice("");
        return saved;
      },
      `${task.key} now waits for ${before.key}.`,
      "Couldn't link the tasks",
    );
  }

  function remove(before: Task) {
    change(
      `link-${before.id}`,
      async () => {
        await linksApi.remove(ws.id, project.id, task.id, before.id);
        return null;
      },
      `${task.key} no longer waits for ${before.key}.`,
      "Couldn't remove the link",
    );
  }

  if (parents.has(task.id)) {
    return (
      <LinksSection>
        <p className="text-muted-foreground">Tasks with subtasks can&apos;t be linked. Link its subtasks instead.</p>
      </LinksSection>
    );
  }

  return (
    <LinksSection>
      <div className="flex flex-col gap-2">
        <h4 className="text-xs font-medium text-muted-foreground">
          Waits for <span className="font-normal">(it can&apos;t start until these are done)</span>
        </h4>
        {waitsFor.length === 0 ? (
          <p className="text-muted-foreground">Nothing. It can start on the project&apos;s start date.</p>
        ) : (
          <ul className="flex flex-col gap-1.5">
            {waitsFor.map((t) => (
              <li key={t.id} className="flex min-w-0 items-center gap-2">
                <LinkedTask task={t} />
                {editable && (
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon-sm"
                    aria-label={`Stop waiting for ${t.key}`}
                    title="Remove link"
                    disabled={locked}
                    onClick={() => remove(t)}
                    className="text-muted-foreground hover:text-critical"
                  >
                    <X />
                  </Button>
                )}
              </li>
            ))}
          </ul>
        )}
        {editable && (
          <form onSubmit={add} className="flex gap-2">
            <Select
              aria-label="Task to wait for"
              disabled={locked || options.length === 0}
              value={picked}
              onChange={(e) => setChoice(e.target.value)}
              className="w-full min-w-0 flex-1"
            >
              <option value="">{options.length === 0 ? "No tasks to choose" : "Choose a task to wait for"}</option>
              {options.map((t) => (
                <option key={t.id} value={t.id}>
                  {t.key} {t.title}
                </option>
              ))}
            </Select>
            <Button type="submit" variant="outline" disabled={locked || !picked}>
              Add
            </Button>
          </form>
        )}
        {note && <p className="text-xs text-muted-foreground">{note}</p>}
      </div>

      <div className="flex flex-col gap-2">
        <h4 className="text-xs font-medium text-muted-foreground">
          Blocks <span className="font-normal">(these wait for it)</span>
        </h4>
        {blocks.length === 0 ? (
          <p className="text-muted-foreground">Nothing waits for it.</p>
        ) : (
          <ul className="flex flex-col gap-1.5">
            {blocks.map((t) => (
              <li key={t.id} className="flex min-w-0 items-center gap-2">
                <LinkedTask task={t} />
              </li>
            ))}
          </ul>
        )}
      </div>
    </LinksSection>
  );
}

function LinksSection({ children }: { children: React.ReactNode }) {
  return (
    <section aria-labelledby="tp-links" className="flex flex-col gap-4 border-t border-border pt-5">
      <h3 id="tp-links" className="text-[13px] font-medium">
        Links
      </h3>
      {children}
    </section>
  );
}

/** Key, title and end date: enough to see why this task starts when it does. */
function LinkedTask({ task }: { task: Task }) {
  return (
    <span className="flex min-w-0 flex-1 items-baseline gap-2">
      <span className="shrink-0 font-mono text-xs text-muted-foreground">{task.key}</span>
      <span className="min-w-0 flex-1 wrap-anywhere">{task.title}</span>
      {task.scheduled_end && (
        <span className="shrink-0 text-xs text-muted-foreground">
          <span className="sr-only">ends </span>
          <ScheduleDay iso={task.scheduled_end} />
        </span>
      )}
    </span>
  );
}
