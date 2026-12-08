"use client";

// A project's people, grouped by their role in it. On active projects, admins can manage everyone,
// and project managers can manage only members and viewers.

import { X } from "lucide-react";
import { useEffect, useLayoutEffect, useState } from "react";

import { ConfirmDialog, type ConfirmRequest } from "@/components/confirm-dialog";
import { LoadError } from "@/components/load-error";
import { Avatar } from "@/components/ui/avatar-stack";
import { Button } from "@/components/ui/button";
import { Field, FormAlert } from "@/components/ui/form";
import { Select } from "@/components/ui/select";
import { ApiError, errorMessage } from "@/lib/api";
import { useWorkspace } from "@/lib/auth";
import { useProject } from "@/lib/project-context";
import { PROJECT_ROLES, projectsApi, type ProjectPerson, type ProjectRole } from "@/lib/projects";
import { ROLE_LABEL, personDetail, roleWithArticle, teamApi, type Member } from "@/lib/team";

// The server says no with these when something has changed since this page loaded.
const OUT_OF_DATE = [403, 404, 409];

const TASKS_WARNING = "Their tasks in this project will become unassigned.";

export function ProjectPeople() {
  const ws = useWorkspace();
  const { project, setProject, reload } = useProject();
  // Never use ws.role here: a workspace member can manage this project, and a workspace
  // manager might only be able to view it.
  const canManage = project.can_manage && project.archived_at === null;
  const isAdmin = project.my_role === "admin";

  const [members, setMembers] = useState<Member[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [selected, setSelected] = useState("");
  const [newRole, setNewRole] = useState<ProjectRole>("member");
  const [error, setError] = useState<{ title: string; body: string } | null>(null);
  const [done, setDone] = useState(""); // read out by screen readers
  const [pending, setPending] = useState<string | null>(null); // the user id being changed
  const [confirm, setConfirm] = useState<ConfirmRequest | null>(null);
  const [hides, setHides] = useState(0); // how many times this page has been hidden

  // Only people who can make changes need the member list.
  // This runs again when the page is shown again.
  useEffect(() => {
    if (!canManage) return;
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
  }, [ws.id, canManage, attempt]);

  // Don't show old messages or an open dialog when the page is shown again.
  useLayoutEffect(
    () => () => {
      setError(null);
      setDone("");
      setConfirm(null);
      setHides((n) => n + 1);
    },
    [],
  );

  // ---- who can be chosen ----

  const roles = isAdmin ? PROJECT_ROLES : PROJECT_ROLES.filter((r) => r !== "manager");
  const byId = new Map(canManage ? members?.map((m) => [m.user_id, m]) : []);

  /** Workspace viewers can only be viewers in projects. */
  function rolesFor(userId: string): readonly ProjectRole[] {
    return byId.get(userId)?.role === "viewer" ? ["viewer"] : roles;
  }

  function detail(userId: string): string | null {
    return personDetail(byId, userId, isAdmin);
  }

  /** Their name, plus the detail if there is one. */
  function fullLabel(person: { user_id: string; full_name: string }): string {
    const extra = detail(person.user_id);
    return extra ? `${person.full_name} (${extra})` : person.full_name;
  }

  const inProject = new Set(project.people.map((p) => p.user_id));
  const available = [...byId.values()]
    .filter((m) => m.role !== "admin" && !inProject.has(m.user_id))
    .sort((a, b) => a.full_name.localeCompare(b.full_name) || a.joined_at.localeCompare(b.joined_at));
  // The selected person may have been added, or their workspace role changed, since they were chosen.
  const choice = available.find((m) => m.user_id === selected);
  const choiceRoles = choice ? rolesFor(choice.user_id) : roles;
  const choiceRole = choiceRoles.includes(newRole) ? newRole : choiceRoles[0];

  // ---- changes ----

  /** Runs one change. If it's refused, shows what's true now, or trying again would keep failing. */
  async function save(userId: string, run: () => Promise<void>, doneText: string) {
    setError(null);
    setDone("");
    setPending(userId);
    try {
      await run();
      setDone(doneText);
    } catch (err) {
      if (err instanceof ApiError && OUT_OF_DATE.includes(err.status)) {
        reload();
        setAttempt((n) => n + 1);
      }
      throw err;
    } finally {
      setPending(null);
    }
  }

  async function setRole(person: { user_id: string; full_name: string }, role: ProjectRole) {
    await save(
      person.user_id,
      async () => setProject(await projectsApi.setPerson(ws.id, project.id, person.user_id, role)),
      `${person.full_name} is now ${roleWithArticle(role)} in this project.`,
    );
  }

  async function handleAdd(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!choice || pending) return;
    try {
      await setRole(choice, choiceRole);
      setSelected("");
      setNewRole("member");
    } catch (err) {
      setError({ title: `Couldn't add ${choice.full_name}`, body: errorMessage(err) });
    }
  }

  async function handleRoleChange(person: ProjectPerson, role: ProjectRole) {
    if (pending || role === person.role) return;
    if (role === "viewer") {
      setError(null);
      setConfirm({
        title: `Make ${person.full_name} a viewer?`,
        body: `${fullLabel(person)} will only be able to view this project. ${TASKS_WARNING}`,
        confirmLabel: "Make viewer",
        run: () => setRole(person, role),
      });
      return;
    }
    try {
      await setRole(person, role);
    } catch (err) {
      setError({ title: `Couldn't change ${person.full_name}'s role`, body: errorMessage(err) });
    }
  }

  function askRemove(person: ProjectPerson) {
    setError(null);
    setConfirm({
      title: `Remove ${person.full_name} from this project?`,
      body: `${fullLabel(person)} will no longer see this project. ${TASKS_WARNING}`,
      confirmLabel: "Remove",
      destructive: true,
      run: () =>
        save(
          person.user_id,
          async () => {
            await projectsApi.removePerson(ws.id, project.id, person.user_id);
            // The response is empty. Change only the people of the project showing now, because
            // it may have been refreshed since the click.
            setProject((current) => ({
              ...current,
              people: current.people.filter((p) => p.user_id !== person.user_id),
            }));
          },
          `${person.full_name} was removed from this project.`,
        ),
    });
  }

  function retryMembers() {
    setLoadError(null);
    setAttempt((n) => n + 1);
  }

  return (
    <div className="flex flex-col gap-5">
      {project.people.length === 0 && <p className="text-muted-foreground">No people assigned.</p>}
      {PROJECT_ROLES.map((group) => {
        const people = project.people.filter((p) => p.role === group);
        if (people.length === 0) return null;
        return (
          <section key={group} aria-labelledby={`people-${group}`} className="flex flex-col gap-3">
            <h3 id={`people-${group}`} className="text-[13px] font-medium text-muted-foreground">
              {ROLE_LABEL[group]}s
            </h3>
            <ul className="flex flex-col gap-3">
              {people.map((p) => (
                <PersonRow
                  key={p.user_id}
                  person={p}
                  detail={detail(p.user_id)}
                  label={fullLabel(p)}
                  // Only admins can change or remove managers.
                  editable={canManage && (isAdmin || p.role !== "manager")}
                  roles={rolesFor(p.user_id)}
                  disabled={pending !== null}
                  onRole={(role) => handleRoleChange(p, role)}
                  onRemove={() => askRemove(p)}
                />
              ))}
            </ul>
          </section>
        );
      })}

      {/* Outside the controls, because a refresh after the error can remove them. */}
      {error && <FormAlert title={error.title} body={error.body} />}
      <p role="status" className="sr-only">
        {done}
      </p>

      {canManage && (
        <div className="border-t border-border pt-5">
          {loadError && <LoadError title="Couldn't load people" body={loadError} onRetry={retryMembers} />}
          {!loadError && members === null && <p className="text-muted-foreground">Loading people…</p>}
          {!loadError && members !== null && available.length === 0 && (
            <p className="text-muted-foreground">No one else to add.</p>
          )}
          {!loadError && available.length > 0 && (
            <form onSubmit={handleAdd} className="flex flex-col gap-3">
              <Field id="pp-person" label="Add a person">
                <Select
                  id="pp-person"
                  value={choice?.user_id ?? ""}
                  disabled={pending !== null}
                  onChange={(e) => setSelected(e.target.value)}
                  className="w-full min-w-0"
                >
                  <option value="">Choose a person</option>
                  {available.map((m) => (
                    <option key={m.user_id} value={m.user_id}>
                      {fullLabel(m)}
                    </option>
                  ))}
                </Select>
              </Field>
              <Field
                id="pp-role"
                label="Role in this project"
                hint={choice?.role === "viewer" ? "Workspace viewers can only be viewers in projects." : undefined}
              >
                <div className="flex gap-2">
                  <Select
                    id="pp-role"
                    aria-describedby={choice?.role === "viewer" ? "pp-role-hint" : undefined}
                    value={choiceRole}
                    disabled={pending !== null}
                    onChange={(e) => setNewRole(e.target.value as ProjectRole)}
                    className="w-full min-w-0"
                  >
                    <RoleOptions roles={choiceRoles} />
                  </Select>
                  <Button type="submit" disabled={!choice || pending !== null}>
                    {choice && pending === choice.user_id ? "Adding…" : "Add"}
                  </Button>
                </div>
              </Field>
            </form>
          )}
        </div>
      )}

      {/* Always here, so an error stays visible even if a refresh removes the controls. */}
      <ConfirmDialog key={hides} request={confirm} onClose={() => setConfirm(null)} />
    </div>
  );
}

// ---- pieces ----

function RoleOptions({ roles }: { roles: readonly ProjectRole[] }) {
  return roles.map((r) => (
    <option key={r} value={r}>
      {ROLE_LABEL[r]}
    </option>
  ));
}

function PersonRow({
  person,
  detail,
  label,
  editable,
  roles,
  disabled,
  onRole,
  onRemove,
}: {
  person: ProjectPerson;
  detail: string | null;
  /** Name and detail, so screen readers can tell apart people with the same name. */
  label: string;
  editable: boolean;
  roles: readonly ProjectRole[];
  disabled: boolean;
  onRole: (role: ProjectRole) => void;
  onRemove: () => void;
}) {
  return (
    <li className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-2">
      {/* The name is right next to it, so screen readers don't need it twice. */}
      <span aria-hidden="true">
        <Avatar name={person.full_name} className="ring-0" />
      </span>
      <span className="min-w-24 flex-1 wrap-anywhere">
        <span className="block">{person.full_name}</span>
        {detail && <span className="block text-xs text-muted-foreground">{detail}</span>}
      </span>
      {editable && (
        <span className="ml-auto flex items-center gap-1">
          <Select
            aria-label={`Project role for ${label}`}
            value={person.role}
            disabled={disabled}
            onChange={(e) => onRole(e.target.value as ProjectRole)}
            // The same width for every row, whatever its options.
            className="w-28"
          >
            <RoleOptions roles={roles} />
          </Select>
          <Button
            variant="ghost"
            size="icon-sm"
            title="Remove from project"
            aria-label={`Remove ${label} from this project`}
            disabled={disabled}
            onClick={onRemove}
            className="text-muted-foreground hover:text-critical"
          >
            <X />
          </Button>
        </span>
      )}
    </li>
  );
}
