"""Creating, viewing, editing, archiving and restoring projects, and managing their people.

app/projects/access.py decides who can see or change a project, and does the locking.
Edit, archive and restore need a project that is already locked: see `ManagedProject`.
Tasks will use this file, so never import app/tasks or app/team here. A new start date and
restoring a project recalculate its dates with app/scheduling.
"""
import uuid
from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from app.db.activity import apply_changes, log_activity
from app.db.errors import flush_or_conflict
from app.db.models import Membership, Project, ProjectMember, User
from app.projects import access
from app.projects.access import MANAGE_PROJECT, effective_role
from app.projects.schemas import (
    ProjectCreate,
    ProjectOut,
    ProjectPersonOut,
    ProjectRole,
    ProjectUpdate,
)
from app.scheduling.schemas import PreviewOut, StartPreviewIn
from app.scheduling.service import (
    late_by_days,
    load_calendar,
    lock_schedule,
    preview,
    recalculate,
    workspace_today,
)
from app.workspaces.deps import require_admin
from app.workspaces.service import lock_caller, target_or_404

PROJECT_CONFLICTS = {
    "projects_key_per_workspace": "Another project already uses this key. It may be archived.",
    "projects_dates_order": "The target end date can't be before the start date.",
}


# ---------- loading and rules ----------

def list_projects(db: Session, caller: Membership, *, archived: bool) -> list[Project]:
    """The caller's active projects or archived ones, never both."""
    matches = Project.archived_at.is_not(None) if archived else Project.archived_at.is_(None)
    return list(db.scalars(access.visible_projects(caller).where(matches).order_by(Project.name, Project.id)))


def require_active(project: Project) -> None:
    """Archived projects are read-only. Lock the project first, or it could be archived after this check."""
    if project.archived_at is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "Restore this project before changing it.")


# ---------- output ----------

def to_out_list(db: Session, caller: Membership, projects: Sequence[Project]) -> list[ProjectOut]:
    """`caller` is the caller's membership in the projects' workspace. It decides `my_role`.

    Leaves out any project they lost access to after it was loaded.
    """
    if not projects:
        return []
    # One query for all the projects, not one each.
    rows = db.execute(
        select(ProjectMember.project_id, ProjectMember.role, Membership.role, User.id, User.full_name)
        .join(User, User.id == ProjectMember.user_id)
        .join(Membership, and_(Membership.workspace_id == ProjectMember.workspace_id,
                               Membership.user_id == ProjectMember.user_id))
        .where(ProjectMember.workspace_id == caller.workspace_id,
               ProjectMember.project_id.in_([p.id for p in projects]))
        .order_by(User.full_name, User.id)
    )
    # Only late projects need the calendar, and every project here is in the caller's workspace.
    cal = None
    if any(p.projected_end_date and p.projected_end_date > p.target_end_date for p in projects):
        cal = load_calendar(db, caller.workspace_id)
    today = workspace_today(db, caller.workspace_id, datetime.now(UTC))
    people: dict[uuid.UUID, list[ProjectPersonOut]] = defaultdict(list)
    saved: dict[uuid.UUID, str] = {}  # the caller's saved role in each project
    for project_id, project_role, workspace_role, user_id, full_name in rows:
        if user_id == caller.user_id:
            saved[project_id] = project_role
        role = effective_role(workspace_role, project_role)
        if role != "admin":  # an admin can still have an old saved role, which doesn't count
            people[project_id].append(ProjectPersonOut(user_id=user_id, full_name=full_name, role=role))

    out = []
    for p in projects:
        my_role = effective_role(caller.role, saved.get(p.id))
        if my_role is None:
            continue
        out.append(ProjectOut(
            id=p.id, key=p.key, name=p.name, description=p.description, start_date=p.start_date,
            target_end_date=p.target_end_date, projected_end_date=p.projected_end_date,
            late_by_days=late_by_days(p.projected_end_date, p.target_end_date, cal) if cal else None,
            today=today, archived_at=p.archived_at, version=p.version, people=people[p.id],
            my_role=my_role, can_manage=my_role in MANAGE_PROJECT.roles,
        ))
    return out


def to_out(db: Session, caller: Membership, project: Project) -> ProjectOut:
    """404 if the caller lost access after the project was loaded."""
    out = to_out_list(db, caller, [project])
    if not out:
        raise access.not_found()
    return out[0]


# ---------- changes ----------

def _save_and_log(
    db: Session, actor: User, project: Project, action: str, changes: dict[str, Any],
    request_id: uuid.UUID | None = None,
) -> None:
    """Save the project's changes and log them in the same transaction."""
    flush_or_conflict(db, PROJECT_CONFLICTS)
    log_activity(db, project.workspace_id, actor, "project", project.id, action, changes,
                 project_id=project.id, request_id=request_id)
    db.flush()


def create_project(db: Session, actor: User, ws_id: uuid.UUID, data: ProjectCreate) -> Project:
    require_admin(lock_caller(db, ws_id, actor.id))
    project = Project(
        workspace_id=ws_id, key=data.key, name=data.name, description=data.description or None,
        start_date=data.start_date, target_end_date=data.target_end_date, created_by=actor.id,
    )
    db.add(project)
    _save_and_log(db, actor, project, "created", {
        "key": project.key, "name": project.name, "description": project.description,
        "start_date": project.start_date.isoformat(),
        "target_end_date": project.target_end_date.isoformat(),
    })
    db.refresh(project)
    return project


def update_project(db: Session, actor: User, project: Project, data: ProjectUpdate) -> None:
    require_active(project)
    # version_id_col can't catch an old form, because each request loads the latest row.
    # Compare the version the user saw, even if no values would change.
    if data.version != project.version:
        raise HTTPException(status.HTTP_409_CONFLICT,
                            "Someone else changed this project. Reload and try again.")
    values = data.model_dump(exclude={"version"}, exclude_unset=True, exclude_none=True)
    if "description" in values:
        values["description"] = values["description"] or None  # "" clears it
    moves_dates = values.get("start_date", project.start_date) != project.start_date
    if moves_dates:
        lock_schedule(db, [project])  # before changing anything: queries would save it too early
    changes = apply_changes(project, values)
    if changes:
        # A new target date only changes the late warning, which is worked out when read.
        request_id = uuid.uuid4() if moves_dates else None
        _save_and_log(db, actor, project, "updated", changes, request_id)
        if moves_dates:
            recalculate(db, actor, project, request_id=request_id)


def preview_start(db: Session, caller: Membership, project_id: uuid.UUID, data: StartPreviewIn) -> PreviewOut:
    """What a new start date would move, without saving. The same role check and rules as the
    edit, but no locks: the save checks and calculates again."""
    project = access.get_project(db, caller, project_id)
    access.check_role(db, caller, project, MANAGE_PROJECT)
    require_active(project)
    target = data.target_end_date or project.target_end_date
    if target < data.start_date:
        raise HTTPException(status.HTTP_409_CONFLICT, PROJECT_CONFLICTS["projects_dates_order"])
    return preview(db, project, start=data.start_date, target=target)


def archive_project(db: Session, actor: User, project: Project) -> None:
    """Does nothing if it's already archived."""
    if project.archived_at is None:
        _save_and_log(db, actor, project, "archived",
                      apply_changes(project, {"archived_at": datetime.now(UTC)}))


def restore_project(db: Session, actor: User, project: Project) -> None:
    """Does nothing if it's already active."""
    if project.archived_at is not None:
        # Calendar changes skip archived projects, so its dates may be out of date.
        lock_schedule(db, [project])
        request_id = uuid.uuid4()
        _save_and_log(db, actor, project, "unarchived", apply_changes(project, {"archived_at": None}),
                      request_id)
        recalculate(db, actor, project, request_id=request_id)


# ---------- people ----------

def _require_can_change(caller_role: str, *roles: str | None) -> None:
    """Project managers can't touch the manager role. Pass the person's current role and any
    new one: checking only one would let a manager demote another manager, or promote a member."""
    if caller_role != "admin" and "manager" in roles:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only admins can add, change or remove project managers")


def set_person_role(
    db: Session, actor: User, caller: Membership, project_id: uuid.UUID, user_id: uuid.UUID, role: ProjectRole,
) -> Project:
    """Add someone to the project, or change their role. The project's version doesn't change."""
    locked = access.lock_project(db, caller, project_id, allowed=MANAGE_PROJECT, also=[user_id])
    require_active(locked.project)
    target = target_or_404(locked.members, user_id)
    current = effective_role(target.role, access.saved_role(db, project_id, user_id))
    _require_can_change(locked.role, current, role)
    if target.role == "admin":
        raise HTTPException(status.HTTP_409_CONFLICT, "Admins already have access to every project.")
    if target.role == "viewer" and role != "viewer":
        raise HTTPException(status.HTTP_409_CONFLICT, "Workspace viewers can only be viewers in projects.")
    access.set_project_role(db, actor, locked.project, user_id, role)
    return locked.project


def remove_person(
    db: Session, actor: User, caller: Membership, project_id: uuid.UUID, user_id: uuid.UUID,
) -> None:
    """Their tasks in this project become unassigned."""
    locked = access.lock_project(db, caller, project_id, allowed=MANAGE_PROJECT, also=[user_id])
    require_active(locked.project)
    target = locked.members.get(user_id)
    saved = access.saved_role(db, project_id, user_id)
    # Removing an admin's old saved role must not unassign their tasks, because they still have access.
    if target is None or target.role == "admin" or saved is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This person is not assigned to the project")
    _require_can_change(locked.role, effective_role(target.role, saved))
    access.remove_access(db, actor, locked.project.workspace_id, user_id, project_id=project_id,
                         request_id=uuid.uuid4())
