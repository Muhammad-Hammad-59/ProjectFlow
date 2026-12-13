"use client";

// Dialog to create a project (admins) or edit one (admins and its managers). A new start date
// moves every task, so it shows a before and after first.

import { useEffect, useRef, useState } from "react";

import { SchedulePreview } from "@/components/schedule-preview";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Field, FormAlert } from "@/components/ui/form";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { ApiError, errorMessage } from "@/lib/api";
import {
  PROJECT_KEY_PATTERN,
  changedFields,
  projectsApi,
  suggestKey,
  type Project,
} from "@/lib/projects";
import { needsPreview, planChangedMessage, previewApi, type Preview } from "@/lib/scheduling";

// Without a limit, date inputs accept 6-digit years. Those don't compare correctly as text.
const MAX_DATE = "9999-12-31";

/**
 * Creates a project, or edits one if `edit` is set. A new project's key is suggested
 * from its name until the user edits the key.
 *
 * The parent closes the dialog in `onSaved`, unless `stayOpen` is set: the plan changed while the
 * user looked at the preview, and the dialog says so. If the user leaves the page while it
 * saves, `onSaved` is still called for an edit, but not for a new project.
 * Remount with a new `key` each time it opens, so it starts with the current values.
 */
export function ProjectFormDialog({
  open,
  onOpenChange,
  workspaceId,
  edit,
  onSaved,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  workspaceId: string;
  edit?: {
    project: Project;
    /** Loads the project again. Null if that failed. Close the dialog if it can't be edited any more. */
    loadLatest: () => Promise<Project | null>;
  };
  onSaved: (project: Project, stayOpen?: boolean) => void;
}) {
  // The version being edited. It must not follow edit.project, which can reload while the form
  // is open: sending its new version with these older values would overwrite someone's changes.
  const [base, setBase] = useState<Project | null>(edit?.project ?? null);
  const [name, setName] = useState(base?.name ?? "");
  const [key, setKey] = useState(base?.key ?? "");
  const [keyEdited, setKeyEdited] = useState(false);
  const [description, setDescription] = useState(base?.description ?? "");
  const [start, setStart] = useState(base?.start_date ?? "");
  const [target, setTarget] = useState(base?.target_end_date ?? "");
  const [error, setError] = useState<string | null>(null);
  const [conflict, setConflict] = useState(false); // the project changed, so offer the latest version
  const [notice, setNotice] = useState<string | null>(null);
  const [pending, setPending] = useState<"saving" | "loading" | "checking" | null>(null);
  const [preview, setPreview] = useState<Preview | null>(null); // shown before saving a new start date

  const values = { name, description, start_date: start, target_end_date: target };
  const changes = base && changedFields(base, values);
  const unchanged = changes !== null && Object.keys(changes).length === 0;

  // False once the dialog is removed or its page is hidden, so a slow save can't
  // take the user back to a page they've left.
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
  }, [error, conflict]);

  /** Stay open while saving or loading, so an error can't go unnoticed. */
  function changeOpen(next: boolean) {
    if (!pending) onOpenChange(next);
  }

  async function handleSubmit(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (pending || unchanged) return;
    setNotice(null);
    // The browser's own check accepts a name made only of spaces.
    if (!name.trim()) {
      setError("Enter a project name.");
      return;
    }
    // YYYY-MM-DD dates can be compared as text. The server checks this too.
    if (target < start) {
      setError("The target end date can't be before the start date.");
      return;
    }
    setError(null);
    setConflict(false);
    if (base && changes?.start_date !== undefined) {
      setPending("checking");
      let result: Preview;
      try {
        result = await previewApi.project(workspaceId, base.id, { start_date: start, target_end_date: target });
      } catch (err) {
        setError(errorMessage(err));
        setPending(null);
        return;
      }
      setPending(null);
      if (needsPreview(result)) {
        setPreview(result);
        return;
      }
    }
    await save();
  }

  /** `agreed` is the preview the user said yes to, to say if the plan changed meanwhile. */
  async function save(agreed?: Preview) {
    setPending("saving");
    try {
      if (base) {
        const saved = await projectsApi.update(workspaceId, base.id, { version: base.version, ...changes });
        const changed = agreed && planChangedMessage(agreed, saved.projected_end_date);
        if (changed) {
          setBase(saved);
          setNotice(changed);
          setPending(null);
        }
        onSaved(saved, Boolean(changed));
      } else {
        const created = await projectsApi.create(workspaceId, { key, ...values });
        if (shown.current) onSaved(created);
      }
    } catch (err) {
      setError(errorMessage(err));
      setConflict(base !== null && err instanceof ApiError && err.status === 409);
      setPending(null);
    }
  }

  async function handleLoadLatest() {
    if (!edit || pending) return;
    setPending("loading");
    const latest = await edit.loadLatest();
    setPending(null);
    if (!latest) {
      setError("Couldn't load the latest version. Please try again.");
      return;
    }
    setBase(latest);
    setName(latest.name);
    setDescription(latest.description ?? "");
    setStart(latest.start_date);
    setTarget(latest.target_end_date);
    setError(null);
    setConflict(false);
    setNotice("This is the latest version. Make your changes again, then save.");
  }

  return (
    <Dialog open={open} onOpenChange={changeOpen}>
      <DialogContent className="max-h-[calc(100dvh-2rem)] overflow-y-auto sm:max-w-lg">
        <form onSubmit={handleSubmit} className="grid min-w-0 gap-5">
          <DialogHeader>
            <DialogTitle>{base ? "Edit project" : "New project"}</DialogTitle>
            <DialogDescription>
              {base ? "You can change everything except the key." : "You can change everything except the key later."}
            </DialogDescription>
          </DialogHeader>

          {/* Locked while the preview shows, so it always matches the values being saved. */}
          <fieldset disabled={preview !== null} className="contents">
            {/* No autoFocus: the dialog already focuses this field when it opens. autoFocus would
                do it too early, and closing the dialog couldn't return focus to the button. */}
            <Field id="pr-name" label="Name">
              <Input
                id="pr-name"
                required
                maxLength={120}
                autoComplete="off"
                placeholder="Website Redesign"
                value={name}
                onChange={(e) => {
                  setName(e.target.value);
                  if (!base && !keyEdited) setKey(suggestKey(e.target.value));
                }}
              />
            </Field>

            <Field
              id="pr-key"
              label="Key"
              hint={
                base
                  ? "The key can't be changed."
                  : `2 to 10 letters or numbers, starting with a letter. Task IDs use it, like ${key || "WR"}-1.`
              }
            >
              <Input
                id="pr-key"
                required
                readOnly={base !== null}
                maxLength={10}
                pattern={PROJECT_KEY_PATTERN}
                title={base ? undefined : "2 to 10 letters or numbers, starting with a letter"}
                aria-describedby="pr-key-hint"
                autoComplete="off"
                spellCheck={false}
                placeholder="WR"
                value={key}
                onChange={(e) => {
                  setKeyEdited(true);
                  setKey(e.target.value.toUpperCase().trim());
                }}
                className="font-mono"
              />
            </Field>

            <Field id="pr-description" label="Description (optional)">
              <Textarea
                id="pr-description"
                rows={3}
                maxLength={2000}
                value={description}
                onChange={(e) => setDescription(e.target.value)}
              />
            </Field>

            <div className="grid gap-5 sm:grid-cols-2">
              <Field id="pr-start" label="Start date" hint="The earliest day work can begin.">
                <Input
                  id="pr-start"
                  type="date"
                  required
                  max={MAX_DATE}
                  aria-describedby="pr-start-hint"
                  value={start}
                  onChange={(e) => setStart(e.target.value)}
                />
              </Field>
              <Field id="pr-target" label="Target end date" hint="Your goal. It doesn't limit task dates.">
                <Input
                  id="pr-target"
                  type="date"
                  required
                  max={MAX_DATE}
                  aria-describedby="pr-target-hint"
                  value={target}
                  onChange={(e) => setTarget(e.target.value)}
                />
              </Field>
            </div>
          </fieldset>

          {preview && (
            <SchedulePreview
              preview={preview}
              onSave={() => {
                setPreview(null);
                save(preview);
              }}
              onDiscard={() => {
                // The values stay, so they can be changed and checked again.
                setPreview(null);
                setNotice("Nothing was saved.");
              }}
            />
          )}

          {error && (
            <div ref={errorBox} className="grid scroll-my-4 gap-3">
              <FormAlert
                title={error}
                body={conflict ? "Loading the latest version will replace your unsaved changes." : undefined}
              />
              {conflict && (
                <Button
                  type="button"
                  variant="outline"
                  disabled={pending !== null}
                  onClick={handleLoadLatest}
                  className="justify-self-start"
                >
                  {pending === "loading" ? "Loading…" : "Load latest version"}
                </Button>
              )}
            </div>
          )}
          {notice && (
            <p role="status" className="text-muted-foreground">
              {notice}
            </p>
          )}

          <DialogFooter>
            <Button type="button" variant="outline" disabled={pending !== null} onClick={() => changeOpen(false)}>
              Cancel
            </Button>
            <Button type="submit" disabled={pending !== null || unchanged || preview !== null}>
              {base
                ? pending === "saving" ? "Saving…" : pending === "checking" ? "Checking the plan…" : "Save changes"
                : pending === "saving" ? "Creating project…" : "Create project"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
