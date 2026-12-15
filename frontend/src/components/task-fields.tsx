"use client";

// Task form fields shared by the New task form and the task panel, including the owner picker.

import { useEffect, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { Field } from "@/components/ui/form";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import { errorMessage } from "@/lib/api";
import { useWorkspace } from "@/lib/auth";
import { useProject } from "@/lib/project-context";
import {
  PRIORITIES,
  PRIORITY_LABEL,
  STATUSES,
  STATUS_LABEL,
  type EstimateUnit,
  type Priority,
  type Task,
  type TaskCreate,
  type TaskKind,
  type TaskStatus,
  type TaskUpdate,
} from "@/lib/tasks";
import { personDetail, teamApi, type Member } from "@/lib/team";

// ---- values ----

/** What the form holds. Text fields stay text until saving. "" means no owner. */
export interface TaskValues {
  title: string;
  description: string;
  owner_id: string;
  status: TaskStatus;
  priority: Priority;
  estimate: string;
  estimate_unit: EstimateUnit;
  kind: TaskKind;
  /** "Don't start before" (YYYY-MM-DD), or "" for none. */
  start_no_earlier_than: string;
}

export function emptyTaskValues(status: TaskStatus = "todo"): TaskValues {
  return {
    title: "",
    description: "",
    owner_id: "",
    status,
    priority: "medium",
    estimate: "",
    estimate_unit: "days",
    kind: "task",
    start_no_earlier_than: "",
  };
}

/** Null if the estimate isn't a number the server accepts. */
export function parseEstimate(text: string): number | null {
  if (text.trim() === "") return 0;
  const n = Number(text);
  return Number.isFinite(n) && n >= 0 && n <= 9999 && Math.round(n * 100) === n * 100 ? n : null;
}

/** The form's values for a saved task. */
export function taskValues(task: Task): TaskValues {
  return {
    title: task.title,
    description: task.description ?? "",
    owner_id: task.owner?.user_id ?? "",
    status: task.status,
    priority: task.priority,
    estimate: task.estimate === 0 ? "" : String(task.estimate),
    estimate_unit: task.estimate_unit,
    kind: task.kind,
    start_no_earlier_than: task.start_no_earlier_than ?? "",
  };
}

/**
 * Only the fields that differ from `base`. Empty if nothing changed. A parent's estimate and
 * start date can't change while it has subtasks, so leave them out with `hasSubtasks`. Check
 * `parseEstimate()` first.
 */
export function changedTaskFields(base: Task, values: TaskValues, hasSubtasks: boolean): Omit<TaskUpdate, "version"> {
  const changes: Omit<TaskUpdate, "version"> = {};
  // The server trims text, so extra spaces at either end aren't a change.
  if (values.title.trim() !== base.title) changes.title = values.title;
  if (values.description.trim() !== (base.description ?? "")) changes.description = values.description;
  if (values.owner_id !== (base.owner?.user_id ?? "")) changes.owner_id = values.owner_id || null;
  if (values.status !== base.status) changes.status = values.status;
  if (values.priority !== base.priority) changes.priority = values.priority;
  if (values.kind !== base.kind) changes.kind = values.kind;
  // A milestone takes no time: the server sets its estimate to 0 whatever is sent.
  if (!hasSubtasks && values.kind === "task") {
    const estimate = parseEstimate(values.estimate);
    if (estimate !== null && estimate !== base.estimate) changes.estimate = estimate;
    if (values.estimate_unit !== base.estimate_unit) changes.estimate_unit = values.estimate_unit;
  }
  if (!hasSubtasks && values.start_no_earlier_than !== (base.start_no_earlier_than ?? "")) {
    changes.start_no_earlier_than = values.start_no_earlier_than || null; // "" clears it
  }
  return changes;
}

/** The body for a new task. Check the title and `parseEstimate()` first. */
export function toTaskCreate(values: TaskValues): TaskCreate {
  return {
    title: values.title,
    description: values.description || undefined,
    owner_id: values.owner_id || undefined,
    status: values.status,
    priority: values.priority,
    estimate: values.kind === "milestone" ? 0 : (parseEstimate(values.estimate) ?? 0),
    estimate_unit: values.estimate_unit,
    kind: values.kind,
  };
}

// ---- owner choices ----

export interface OwnerChoice {
  user_id: string;
  label: string;
}

interface OwnerChoices {
  choices: OwnerChoice[] | null;
  error: string | null;
  retry: () => void;
}

/**
 * People who can own tasks here: admins, and the project's managers and members. The member
 * list is only needed for admins and to tell apart people with the same name.
 */
function useOwnerChoices(): OwnerChoices {
  const ws = useWorkspace();
  const { project } = useProject();
  const [members, setMembers] = useState<Member[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let outdated = false;
    teamApi.members(ws.id).then(
      (list) => {
        if (outdated) return;
        setMembers(list);
        setError(null);
      },
      (err) => {
        if (!outdated) setError(errorMessage(err));
      },
    );
    return () => {
      outdated = true;
    };
  }, [ws.id, attempt]);

  if (!members) return { choices: null, error, retry: () => setAttempt((n) => n + 1) };
  const byId = new Map(members.map((m) => [m.user_id, m]));
  const isAdmin = project.my_role === "admin";
  const people = [
    ...members.filter((m) => m.role === "admin"),
    ...project.people.filter((p) => p.role !== "viewer" && byId.get(p.user_id)?.role !== "viewer"),
  ];
  const choices = people
    .map((p) => {
      const extra = personDetail(byId, p.user_id, isAdmin);
      return { user_id: p.user_id, label: extra ? `${p.full_name} (${extra})` : p.full_name };
    })
    .sort((a, b) => a.label.localeCompare(b.label));
  return { choices, error: null, retry: () => setAttempt((n) => n + 1) };
}

// ---- fields ----

/**
 * Every field of a task. `idPrefix` keeps the ids unique if two forms are on the page.
 * `current` is the owner saved now: shown even if they can't be chosen any more.
 * `subtaskEstimate` replaces the estimate fields for a parent, whose estimate is its subtasks' total.
 * `milestoneAllowed` is false for subtasks and parents, which the server never lets be milestones.
 * `startAllowed` shows "Don't start before", for a saved task without subtasks; `startNote` adds
 * what the saved date is doing now.
 * `focusField` is the field to start in (the Workload's Reassign and Move). The owner can only
 * take focus once the people have loaded, so this waits until the field is enabled.
 */
export function TaskFields({
  idPrefix,
  values,
  onChange,
  disabled,
  current,
  subtaskEstimate,
  milestoneAllowed = true,
  startAllowed = false,
  startNote,
  focusField,
}: {
  idPrefix: string;
  values: TaskValues;
  onChange: (values: TaskValues) => void;
  disabled: boolean;
  current?: { user_id: string; full_name: string } | null;
  subtaskEstimate?: string;
  milestoneAllowed?: boolean;
  startAllowed?: boolean;
  startNote?: string;
  focusField?: "owner" | "start" | null;
}) {
  const { choices, error, retry } = useOwnerChoices();
  const focused = useRef(false); // only once, so it never pulls focus back later
  useEffect(() => {
    if (!focusField || focused.current) return;
    const field = document.getElementById(`${idPrefix}-${focusField}`) as HTMLInputElement | HTMLSelectElement | null;
    if (field && !field.disabled) {
      field.focus();
      focused.current = true;
    }
  }, [focusField, idPrefix, choices, disabled]);
  const set = <K extends keyof TaskValues>(key: K, value: TaskValues[K]) => onChange({ ...values, [key]: value });
  const id = (name: string) => `${idPrefix}-${name}`;
  const listed = choices?.some((c) => c.user_id === current?.user_id);

  return (
    <>
      {/* No autoFocus: dialogs already focus the first field, and autoFocus stops focus returning. */}
      <Field id={id("title")} label="Title">
        <Input
          id={id("title")}
          required
          maxLength={200}
          autoComplete="off"
          disabled={disabled}
          value={values.title}
          onChange={(e) => set("title", e.target.value)}
        />
      </Field>

      <Field id={id("description")} label="Description (optional)">
        <Textarea
          id={id("description")}
          rows={3}
          maxLength={5000}
          disabled={disabled}
          value={values.description}
          onChange={(e) => set("description", e.target.value)}
        />
      </Field>

      <div className="grid gap-5 sm:grid-cols-2">
        <Field id={id("status")} label="Status">
          <Select
            id={id("status")}
            className="w-full min-w-0"
            disabled={disabled}
            value={values.status}
            onChange={(e) => set("status", e.target.value as TaskStatus)}
          >
            {STATUSES.map((s) => (
              <option key={s} value={s}>
                {STATUS_LABEL[s]}
              </option>
            ))}
          </Select>
        </Field>
        <Field id={id("priority")} label="Priority">
          <Select
            id={id("priority")}
            className="w-full min-w-0"
            disabled={disabled}
            value={values.priority}
            onChange={(e) => set("priority", e.target.value as Priority)}
          >
            {PRIORITIES.map((p) => (
              <option key={p} value={p}>
                {PRIORITY_LABEL[p]}
              </option>
            ))}
          </Select>
        </Field>
      </div>

      <Field
        id={id("owner")}
        label="Owner"
        hint={choices === null && !error ? "Loading people…" : "Admins, and this project's managers and members."}
      >
        <Select
          id={id("owner")}
          // Long names and emails mustn't widen the dialog on a phone.
          className="w-full min-w-0"
          aria-describedby={`${id("owner")}-hint`}
          // Until the people load, the only choice is the owner saved now.
          disabled={disabled || choices === null}
          value={values.owner_id}
          onChange={(e) => set("owner_id", e.target.value)}
        >
          <option value="">Unassigned</option>
          {current && !listed && <option value={current.user_id}>{current.full_name}</option>}
          {choices?.map((c) => (
            <option key={c.user_id} value={c.user_id}>
              {c.label}
            </option>
          ))}
        </Select>
        {error && (
          <span className="flex flex-wrap items-center gap-2 text-xs text-critical">
            Couldn&apos;t load people. {error}
            <Button type="button" variant="outline" size="sm" onClick={retry}>
              Try again
            </Button>
          </span>
        )}
      </Field>

      {/* A saved milestone keeps the choice, so it can be turned back into a task. */}
      {(milestoneAllowed || values.kind === "milestone") && (
        <Field id={id("kind")} label="Type">
          <Select
            id={id("kind")}
            className="w-full min-w-0"
            disabled={disabled}
            value={values.kind}
            onChange={(e) => set("kind", e.target.value as TaskKind)}
          >
            <option value="task">Task</option>
            <option value="milestone">Milestone (a point in time, such as Launch)</option>
          </Select>
        </Field>
      )}

      {values.kind === "milestone" ? (
        <div className="flex flex-col gap-1.5">
          <span className="text-[13px] font-medium">Estimate</span>
          <span className="text-xs text-muted-foreground">
            None. A milestone takes no time: it lands when the tasks it waits for are done.
          </span>
        </div>
      ) : subtaskEstimate !== undefined ? (
        <div className="flex flex-col gap-1.5">
          <span className="text-[13px] font-medium">Estimate</span>
          <span>{subtaskEstimate}</span>
          <span className="text-xs text-muted-foreground">The total of its subtasks. Set estimates on the subtasks.</span>
        </div>
      ) : (
      <Field id={id("estimate")} label="Estimate (optional)" hint="Up to 2 decimal places.">
        <div className="flex gap-2">
          <Input
            id={id("estimate")}
            type="number"
            inputMode="decimal"
            min={0}
            max={9999}
            step={0.01}
            aria-describedby={`${id("estimate")}-hint`}
            disabled={disabled}
            value={values.estimate}
            onChange={(e) => set("estimate", e.target.value)}
            className="min-w-0 flex-1"
          />
          <Select
            aria-label="Estimate unit"
            disabled={disabled}
            value={values.estimate_unit}
            onChange={(e) => set("estimate_unit", e.target.value as EstimateUnit)}
            className="w-28"
          >
            <option value="days">Days</option>
            <option value="hours">Hours</option>
          </Select>
        </div>
      </Field>
      )}

      {startAllowed && (
        <Field
          id={id("start")}
          label="Don't start before (optional)"
          hint={`It starts on this day or later, never before the tasks it waits for. Dragging its timeline bar sets it too.${startNote ? ` ${startNote}` : ""}`}
        >
          <div className="flex gap-2">
            <Input
              id={id("start")}
              type="date"
              min="2000-01-01"
              max="2100-12-31"
              aria-describedby={`${id("start")}-hint`}
              disabled={disabled}
              value={values.start_no_earlier_than}
              onChange={(e) => set("start_no_earlier_than", e.target.value)}
              className="min-w-0 flex-1"
            />
            {values.start_no_earlier_than && (
              <Button type="button" variant="outline" disabled={disabled} onClick={() => set("start_no_earlier_than", "")}>
                Clear
              </Button>
            )}
          </div>
        </Field>
      )}
    </>
  );
}
