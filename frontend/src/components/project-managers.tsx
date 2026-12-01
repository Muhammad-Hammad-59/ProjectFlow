"use client";

// A project's managers. Admins can also assign and unassign them, unless the project is archived.

import { X } from "lucide-react";
import { useEffect, useLayoutEffect, useState } from "react";

import { LoadError } from "@/components/load-error";
import { Avatar } from "@/components/ui/avatar-stack";
import { Button } from "@/components/ui/button";
import { Field, FormAlert } from "@/components/ui/form";
import { Select } from "@/components/ui/select";
import { ApiError, errorMessage } from "@/lib/api";
import { useWorkspace } from "@/lib/auth";
import { useProject } from "@/lib/project-context";
import { projectsApi, type ProjectManager } from "@/lib/projects";
import { teamApi, type Member } from "@/lib/team";

// The server says no with these when something has changed since this page loaded.
const OUT_OF_DATE = [403, 404, 409];

export function ProjectManagers() {
  const ws = useWorkspace();
  const { project, setProject, reload } = useProject();
  // ws.role can be out of date, so also check can_manage, which comes from the server.
  const canAssign = ws.role === "admin" && project.can_manage && project.archived_at === null;

  const [members, setMembers] = useState<Member[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [selected, setSelected] = useState("");
  const [error, setError] = useState<{ title: string; body: string } | null>(null);
  const [done, setDone] = useState(""); // read out by screen readers
  const [pending, setPending] = useState<string | null>(null); // the user id being changed

  // Only admins need the member list, to choose people and show their emails.
  // This runs again when the page is shown again.
  useEffect(() => {
    if (!canAssign) return;
    let outdated = false;
    teamApi.members(ws.id).then(
      (list) => {
        if (outdated) return;
        setMembers(list);
        setLoadError(null);
      },
      (err) => {
        if (!outdated) setLoadError(errorMessage(err));
      },
    );
    return () => {
      outdated = true;
    };
  }, [ws.id, canAssign, attempt]);

  // Don't show old messages when the page is shown again.
  useLayoutEffect(
    () => () => {
      setError(null);
      setDone("");
    },
    [],
  );

  // Two people can have the same name, so admins also see emails.
  const emails = new Map(canAssign ? members?.map((m) => [m.user_id, m.email]) : []);
  const assigned = new Set(project.managers.map((m) => m.user_id));
  const available = (members ?? [])
    .filter((m) => m.role === "manager" && !assigned.has(m.user_id))
    .sort((a, b) => a.full_name.localeCompare(b.full_name) || a.email.localeCompare(b.email));
  // The selected person may have been assigned or lost the role since they were chosen.
  const choice = available.find((m) => m.user_id === selected);

  function retryMembers() {
    setLoadError(null);
    setAttempt((n) => n + 1);
  }

  /** Runs one change at a time, and shows its error without changing the list. */
  async function change(userId: string, run: () => Promise<void>, text: { done: string; failed: string }) {
    if (pending) return;
    setError(null);
    setDone("");
    setPending(userId);
    try {
      await run();
      setDone(text.done);
    } catch (err) {
      setError({ title: text.failed, body: errorMessage(err) });
      // Show what's true now. Otherwise, trying again would keep failing.
      if (err instanceof ApiError && OUT_OF_DATE.includes(err.status)) {
        reload();
        setAttempt((n) => n + 1);
      }
    } finally {
      setPending(null);
    }
  }

  function handleAssign(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!choice) return;
    change(
      choice.user_id,
      async () => {
        setProject(await projectsApi.assignManager(ws.id, project.id, choice.user_id));
        setSelected("");
      },
      { done: `${choice.full_name} is now assigned.`, failed: `Couldn't assign ${choice.full_name}` },
    );
  }

  function unassign(manager: ProjectManager) {
    change(
      manager.user_id,
      async () => {
        await projectsApi.removeManager(ws.id, project.id, manager.user_id);
        // The response is empty. Change only the managers of the project showing now, because
        // it may have been refreshed since the click.
        setProject((current) => ({
          ...current,
          managers: current.managers.filter((m) => m.user_id !== manager.user_id),
        }));
      },
      { done: `${manager.full_name} is no longer assigned.`, failed: `Couldn't unassign ${manager.full_name}` },
    );
  }

  return (
    <div className="flex flex-col gap-5">
      {project.managers.length > 0 ? (
        <ul className="flex flex-col gap-3">
          {project.managers.map((m) => {
            const email = emails.get(m.user_id);
            return (
              <li key={m.user_id} className="flex min-w-0 items-center gap-3">
                {/* The name is right next to it, so screen readers don't need it twice. */}
                <span aria-hidden="true">
                  <Avatar name={m.full_name} className="ring-0" />
                </span>
                <span className="min-w-0 grow wrap-anywhere">
                  <span className="block">{m.full_name}</span>
                  {email && <span className="block text-xs text-muted-foreground">{email}</span>}
                </span>
                {canAssign && (
                  <Button
                    variant="ghost"
                    size="icon-sm"
                    title="Unassign"
                    aria-label={`Unassign ${m.full_name}${email ? ` (${email})` : ""}`}
                    disabled={pending !== null}
                    onClick={() => unassign(m)}
                    className="text-muted-foreground hover:text-critical"
                  >
                    <X />
                  </Button>
                )}
              </li>
            );
          })}
        </ul>
      ) : (
        <p className="text-muted-foreground">No managers assigned.</p>
      )}

      {/* Outside the controls, because a refresh after the error can remove them. */}
      {error && <FormAlert title={error.title} body={error.body} />}
      <p role="status" className="sr-only">
        {done}
      </p>

      {canAssign && (
        <div className="border-t border-border pt-5">
          {loadError && <LoadError title="Couldn't load people" body={loadError} onRetry={retryMembers} />}
          {!loadError && members === null && <p className="text-muted-foreground">Loading people…</p>}
          {!loadError && members !== null && available.length === 0 && (
            <div className="flex flex-col gap-0.5">
              <p className="text-muted-foreground">No one available to assign.</p>
              <p className="text-xs text-muted-foreground">Only people with the manager role can be assigned.</p>
            </div>
          )}
          {!loadError && available.length > 0 && (
            <form onSubmit={handleAssign}>
              <Field id="pm-person" label="Assign a manager">
                <div className="flex gap-2">
                  <Select
                    id="pm-person"
                    value={choice?.user_id ?? ""}
                    disabled={pending !== null}
                    onChange={(e) => setSelected(e.target.value)}
                    className="w-full min-w-0"
                  >
                    <option value="">Choose a person</option>
                    {available.map((m) => (
                      <option key={m.user_id} value={m.user_id}>
                        {m.full_name} ({m.email})
                      </option>
                    ))}
                  </Select>
                  <Button type="submit" disabled={!choice || pending !== null}>
                    {choice && pending === choice.user_id ? "Assigning…" : "Assign"}
                  </Button>
                </div>
              </Field>
            </form>
          )}
        </div>
      )}
    </div>
  );
}
