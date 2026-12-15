"""Who can see and change each project, and every change to people's project roles.

Reads use `visible_projects` or `get_project`. Every write to an existing project, or to
anything in it, starts with `lock_project`. A workspace role alone never gives access to a
project, except for admins.

Only `set_project_role`, `limit_to_viewer` and `remove_access` change project roles. Anyone
who uses them must already hold the person's membership lock, and the project's lock too when
changing one project. Lock order: project, memberships in one call, project roles, tasks.
Tasks and the team service use this file, so never import app/tasks or app/team here.
"""
import uuid
from collections.abc import Iterable
from dataclasses import dataclass

from fastapi import HTTPException, status
from sqlalchemy import Select, exists, select
from sqlalchemy.orm import Session

from app.db.activity import apply_changes, log_activity
from app.db.errors import flush_or_conflict
from app.db.models import Membership, Project, ProjectMember, Task, User
from app.notifications.send import notify
from app.workspaces.deps import require_editor, require_member
from app.workspaces.service import lock_memberships

# The service checks these first, so they are only a safety net.
ROLE_CONFLICTS = {
    "project_members_role": "This person's workspace role doesn't allow that project role.",
    "project_members_member_fkey": "This person is no longer in the workspace.",
}


# ---------- roles ----------

def effective_role(workspace_role: str, project_role: str | None) -> str | None:
    """Someone's role in a project: admin, manager, member, viewer, or None for no access.

    The only rule for this. A saved project role can be out of date, so a workspace viewer
    is always just a viewer.
    """
    if workspace_role == "admin":
        return "admin"
    if project_role is None:
        return None
    return "viewer" if workspace_role == "viewer" else project_role


@dataclass(frozen=True)
class Allowed:
    """The project roles that may make a change, and the 403 message for everyone else."""

    roles: frozenset[str]
    refusal: str


MANAGE_PROJECT = Allowed(frozenset({"admin", "manager"}), "Only admins and this project's managers can do this")
EDIT_TASKS = Allowed(frozenset({"admin", "manager", "member"}), "Viewers can't make changes")


def saved_role(db: Session, project_id: uuid.UUID, user_id: uuid.UUID) -> str | None:
    """Their saved project role, always read from the database. Use `effective_role` to check access."""
    return db.scalar(select(ProjectMember.role).where(
        ProjectMember.project_id == project_id, ProjectMember.user_id == user_id))


# ---------- reading ----------

def not_found() -> HTTPException:
    """The same error whether the project doesn't exist or the caller can't see it."""
    return HTTPException(status.HTTP_404_NOT_FOUND, "Project not found")


def visible_projects(caller: Membership) -> Select[tuple[Project]]:
    """The projects the caller can see, active and archived. Every project read starts here."""
    query = select(Project).where(Project.workspace_id == caller.workspace_id, Project.is_template.is_(False))
    if caller.role != "admin":
        query = query.where(exists().where(
            ProjectMember.project_id == Project.id, ProjectMember.user_id == caller.user_id))
    return query


def get_project(db: Session, caller: Membership, project_id: uuid.UUID) -> Project:
    """One project, for reading only. Use `lock_project` before any change."""
    project = db.scalar(visible_projects(caller).where(Project.id == project_id))
    if project is None:
        raise not_found()
    return project


def task_owners(db: Session, project: Project) -> dict[uuid.UUID, str]:
    """{user id: name} of the people whose role in the project lets them own its tasks: its
    managers and members. Admins have no project roles, so they aren't here; Workload and the
    dashboard add anyone who owns a task in it."""
    return {user_id: name for user_id, name, ws_role, role in db.execute(
        select(User.id, User.full_name, Membership.role, ProjectMember.role)
        .join(Membership, (Membership.user_id == User.id) & (Membership.workspace_id == project.workspace_id))
        .join(ProjectMember, (ProjectMember.user_id == User.id) & (ProjectMember.project_id == project.id))
    ) if effective_role(ws_role, role) in EDIT_TASKS.roles}


def check_role(db: Session, caller: Membership, project: Project, allowed: Allowed) -> str:
    """For reads only some roles may make, such as previews: the same check as the matching
    write, without its locks. Load the project with `get_project()` first. 403 if not allowed."""
    role = effective_role(caller.role, saved_role(db, project.id, caller.user_id))
    if role is None:
        raise not_found()
    if role not in allowed.roles:
        raise HTTPException(status.HTTP_403_FORBIDDEN, allowed.refusal)
    return role


# ---------- locking ----------

@dataclass(frozen=True)
class LockedProject:
    project: Project
    role: str  # the caller's role in this project
    members: dict[uuid.UUID, Membership]  # the caller and everyone in `also`; people who left are missing


def lock_project(
    db: Session, caller: Membership, project_id: uuid.UUID, *, allowed: Allowed,
    also: Iterable[uuid.UUID] = (),
) -> LockedProject:
    """Lock the project, the caller's membership and those of the people in `also` until the
    request ends. Then check what the caller can do now, not what they could do before waiting.

    404 if they can't see the project, and 403 if their workspace or project role doesn't
    allow the change.
    """
    # Copy these first. If the caller leaves while we wait, their membership can't be loaded again.
    ws_id, caller_id = caller.workspace_id, caller.user_id
    # People who can't see the project must not wait for its lock, or hold up other changes.
    get_project(db, caller, project_id)
    project = db.scalar(
        select(Project)
        .where(Project.id == project_id, Project.workspace_id == ws_id, Project.is_template.is_(False))
        # key_share makes this FOR NO KEY UPDATE. FOR UPDATE would also block new rows that
        # point at the project, such as log rows, and could deadlock with a role change.
        .with_for_update(key_share=True)
        # Without this, a project this session already loaded keeps its old values.
        .execution_options(populate_existing=True)
    )
    if project is None:
        raise not_found()
    members = lock_memberships(db, ws_id, [caller_id, *also])
    current = require_editor(require_member(members.get(caller_id)))
    # Read this after both locks. Changing one project's people locks the project, but workspace
    # role changes and leaving only lock the membership.
    role = effective_role(current.role, saved_role(db, project_id, caller_id))
    if role is None:
        raise not_found()
    if role not in allowed.roles:
        raise HTTPException(status.HTTP_403_FORBIDDEN, allowed.refusal)
    return LockedProject(project, role, members)


# ---------- changing project roles ----------

def _lock_roles(
    db: Session, ws_id: uuid.UUID, user_id: uuid.UUID, project_id: uuid.UUID | None = None,
) -> list[ProjectMember]:
    """Their saved project roles, in all projects or just one, always locked in the same order."""
    query = select(ProjectMember).where(ProjectMember.workspace_id == ws_id, ProjectMember.user_id == user_id)
    if project_id is not None:
        query = query.where(ProjectMember.project_id == project_id)
    return list(db.scalars(query.order_by(ProjectMember.project_id).with_for_update()
                           .execution_options(populate_existing=True)))


def _log_role(
    db: Session, actor: User, ws_id: uuid.UUID, project_id: uuid.UUID, user_id: uuid.UUID,
    old: str | None, new: str | None, request_id: uuid.UUID,
) -> None:
    """One row per person and project. None means they have no role in the project."""
    person = str(user_id)
    log_activity(db, ws_id, actor, "project", project_id, "updated", {
        "person": {"old": person if old else None, "new": person if new else None},
        "role": {"old": old, "new": new},
    }, project_id=project_id, request_id=request_id)


def _unassign_tasks(
    db: Session, actor: User, ws_id: uuid.UUID, user_id: uuid.UUID, request_id: uuid.UUID,
    project_id: uuid.UUID | None = None,
) -> None:
    """Clear them as owner, in all projects or just one. Includes archived projects and deleted
    tasks, but deleted tasks aren't logged."""
    query = select(Task).where(Task.workspace_id == ws_id, Task.owner_id == user_id)
    if project_id is not None:
        query = query.where(Task.project_id == project_id)
    # This doesn't lock the projects, so task changes may be running. Every change that locks
    # several tasks must do it in id order, or two of them could deadlock.
    tasks = db.scalars(query.order_by(Task.id).with_for_update(key_share=True)
                       .execution_options(populate_existing=True)).all()
    for task in tasks:
        changes = apply_changes(task, {"owner_id": None})  # through the ORM, so `version` increases
        if task.deleted_at is None:
            log_activity(db, ws_id, actor, "task", task.id, "updated", changes,
                         project_id=task.project_id, task_id=task.id, request_id=request_id)
    db.flush()


def set_project_role(db: Session, actor: User, project: Project, user_id: uuid.UUID, role: str) -> None:
    """Add someone to a project or change their role. Does nothing if they already have it.
    Viewers can't own tasks, so becoming one unassigns theirs in this project."""
    ws_id, request_id = project.workspace_id, uuid.uuid4()
    rows = _lock_roles(db, ws_id, user_id, project.id)
    old = rows[0].role if rows else None
    if old == role:
        return
    if rows:
        rows[0].role = role
    else:
        db.add(ProjectMember(workspace_id=ws_id, project_id=project.id, user_id=user_id, role=role))
    flush_or_conflict(db, ROLE_CONFLICTS)
    _log_role(db, actor, ws_id, project.id, user_id, old, role, request_id)
    if role == "viewer":
        _unassign_tasks(db, actor, ws_id, user_id, request_id, project.id)
    # Only this function tells people about a project role. limit_to_viewer() and
    # remove_access() run because of a workspace change, which sends its own notification.
    notify(db, workspace_id=ws_id, recipients=[user_id], type="role_changed", actor=actor,
           project_id=project.id, data={"old": old, "new": role})
    db.flush()


def limit_to_viewer(
    db: Session, actor: User, ws_id: uuid.UUID, user_id: uuid.UUID, *, request_id: uuid.UUID,
) -> None:
    """Make them a viewer in all their projects, and unassign all their tasks.

    Used when someone becomes a workspace viewer. It's also used when they stop being one, so
    an old saved role can't start giving them more access.
    """
    for row in _lock_roles(db, ws_id, user_id):
        if row.role != "viewer":
            _log_role(db, actor, ws_id, row.project_id, user_id, row.role, "viewer", request_id)
            row.role = "viewer"
    db.flush()
    _unassign_tasks(db, actor, ws_id, user_id, request_id)


def remove_access(
    db: Session, actor: User, ws_id: uuid.UUID, user_id: uuid.UUID, *, request_id: uuid.UUID,
    project_id: uuid.UUID | None = None, keep_tasks: bool = False,
) -> bool:
    """Remove their project roles, in all projects or just one. Returns whether they had any.

    Their tasks there become unassigned unless `keep_tasks` is true, even if they had no
    project role: someone who was an admin can own tasks in any project.
    """
    rows = _lock_roles(db, ws_id, user_id, project_id)
    for row in rows:
        _log_role(db, actor, ws_id, row.project_id, user_id, row.role, None, request_id)
        db.delete(row)
    db.flush()
    if not keep_tasks:
        _unassign_tasks(db, actor, ws_id, user_id, request_id, project_id)
    return bool(rows)
