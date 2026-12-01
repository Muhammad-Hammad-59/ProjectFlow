"""Creating, viewing, editing, archiving and restoring projects, and assigning their managers.

Every project query is limited to one workspace and leaves out templates.
Edit, archive and restore need a project that is already locked: see `ManagedProject`.
The other changes take their own locks: see `lock_memberships` in app/workspaces/service.py.
The team service uses this one, so never import it here.
"""
import uuid
from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import Select, and_, delete, select
from sqlalchemy.orm import Session

from app.db.activity import apply_changes, log_activity
from app.db.errors import flush_or_conflict
from app.db.models import Membership, Project, ProjectManager, User
from app.projects.schemas import ProjectCreate, ProjectManagerOut, ProjectOut, ProjectUpdate
from app.workspaces.deps import require_admin, require_member
from app.workspaces.service import lock_caller, lock_memberships, target_or_404

NOT_A_MANAGER = "Only people with the manager role can be assigned."
PROJECT_CONFLICTS = {
    "projects_key_per_workspace": "Another project already uses this key. It may be archived.",
    "projects_dates_order": "The target end date can't be before the start date.",
    # assign_manager checks this first, so these are only a safety net.
    "project_managers_role": NOT_A_MANAGER,
    "project_managers_member_fkey": NOT_A_MANAGER,
}


# ---------- loading ----------

def _projects(ws_id: uuid.UUID) -> Select[tuple[Project]]:
    return select(Project).where(Project.workspace_id == ws_id, Project.is_template.is_(False))


def get_project(db: Session, ws_id: uuid.UUID, project_id: uuid.UUID, *, lock: bool = False) -> Project:
    """The only way to load one project, active or archived. 404 for templates and other workspaces.

    Use `lock=True` before changing it, so other changes to the project wait for this one.
    """
    query = _projects(ws_id).where(Project.id == project_id)
    if lock:
        # key_share makes this FOR NO KEY UPDATE. FOR UPDATE would also block new rows that
        # point at the project, such as log rows, and could deadlock with a role change.
        # populate_existing: without it, a project this session already loaded keeps its old values.
        query = query.with_for_update(key_share=True).execution_options(populate_existing=True)
    project = db.scalar(query)
    if project is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Project not found")
    return project


def list_projects(db: Session, ws_id: uuid.UUID, *, archived: bool) -> list[Project]:
    """Either the active projects or the archived ones, never both."""
    matches = Project.archived_at.is_not(None) if archived else Project.archived_at.is_(None)
    return list(db.scalars(_projects(ws_id).where(matches).order_by(Project.name, Project.id)))


# ---------- managers and rules ----------

def _managers_by_project(
    db: Session, ws_id: uuid.UUID, project_ids: list[uuid.UUID],
) -> dict[uuid.UUID, list[ProjectManagerOut]]:
    """One query for all the projects, not one each.

    Only includes people whose current role is manager. An assignment can outlive a role
    change, and must not give access after it.
    """
    rows = db.execute(
        select(ProjectManager.project_id, User.id, User.full_name)
        .join(User, User.id == ProjectManager.user_id)
        .join(Membership, and_(Membership.workspace_id == ProjectManager.workspace_id,
                               Membership.user_id == ProjectManager.user_id))
        .where(ProjectManager.workspace_id == ws_id, ProjectManager.project_id.in_(project_ids),
               Membership.role == "manager")
        .order_by(User.full_name, User.id)
    )
    managers: dict[uuid.UUID, list[ProjectManagerOut]] = defaultdict(list)
    for project_id, user_id, full_name in rows:
        managers[project_id].append(ProjectManagerOut(user_id=user_id, full_name=full_name))
    return managers


def _can_manage(caller: Membership, managers: list[ProjectManagerOut]) -> bool:
    """The one rule behind both `can_manage` in responses and the check on every write."""
    return caller.role == "admin" or any(m.user_id == caller.user_id for m in managers)


def require_can_manage(db: Session, caller: Membership, project: Project) -> None:
    """403 unless the caller is an admin or manages this project. Always reads the current assignments."""
    managers = _managers_by_project(db, caller.workspace_id, [project.id])[project.id]
    if not _can_manage(caller, managers):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "You can only manage projects assigned to you")


def require_active(project: Project) -> None:
    """Archived projects are read-only. Lock the project first, or it could be archived after this check."""
    if project.archived_at is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "Restore this project before changing it.")


# ---------- output ----------

def to_out_list(db: Session, caller: Membership, projects: Sequence[Project]) -> list[ProjectOut]:
    """`caller` is the caller's membership in the projects' workspace. It decides `can_manage`."""
    if not projects:
        return []
    managers = _managers_by_project(db, caller.workspace_id, [p.id for p in projects])
    return [
        ProjectOut(
            id=p.id, key=p.key, name=p.name, description=p.description, start_date=p.start_date,
            target_end_date=p.target_end_date, projected_end_date=p.projected_end_date,
            archived_at=p.archived_at, version=p.version, managers=managers[p.id],
            can_manage=_can_manage(caller, managers[p.id]),
        )
        for p in projects
    ]


def to_out(db: Session, caller: Membership, project: Project) -> ProjectOut:
    return to_out_list(db, caller, [project])[0]


# ---------- changes ----------

def _save_and_log(db: Session, actor: User, project: Project, action: str, changes: dict[str, Any]) -> None:
    """Save the project's changes and log them in the same transaction."""
    flush_or_conflict(db, PROJECT_CONFLICTS)
    log_activity(db, project.workspace_id, actor, "project", project.id, action, changes,
                 project_id=project.id)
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
    changes = apply_changes(project, values)
    if changes:
        _save_and_log(db, actor, project, "updated", changes)
        # TODO(scheduling): recalculate this project's dates here if start_date changed.


def archive_project(db: Session, actor: User, project: Project) -> None:
    """Does nothing if it's already archived."""
    if project.archived_at is None:
        _save_and_log(db, actor, project, "archived",
                      apply_changes(project, {"archived_at": datetime.now(UTC)}))


def restore_project(db: Session, actor: User, project: Project) -> None:
    """Does nothing if it's already active."""
    if project.archived_at is not None:
        _save_and_log(db, actor, project, "unarchived", apply_changes(project, {"archived_at": None}))
        # TODO(scheduling): recalculate this project's dates here. The calendar may have
        # changed while it was archived.


# ---------- assigning managers ----------

# Each log row names the one person added or removed. A full list could be out of date,
# because role changes clear assignments without locking the projects.

def assign_manager(
    db: Session, actor: User, ws_id: uuid.UUID, project_id: uuid.UUID, user_id: uuid.UUID,
) -> Project:
    """Does nothing if they're already assigned. The project's version doesn't change."""
    project = get_project(db, ws_id, project_id, lock=True)
    members = lock_memberships(db, ws_id, [actor.id, user_id])
    require_admin(require_member(members.get(actor.id)))
    require_active(project)
    if target_or_404(members, user_id).role != "manager":
        raise HTTPException(status.HTTP_409_CONFLICT, NOT_A_MANAGER)
    if db.get(ProjectManager, (project_id, user_id)) is None:
        db.add(ProjectManager(workspace_id=ws_id, project_id=project_id, user_id=user_id))
        _save_and_log(db, actor, project, "updated", {"manager": {"old": None, "new": str(user_id)}})
    return project


def unassign_manager(
    db: Session, actor: User, ws_id: uuid.UUID, project_id: uuid.UUID, user_id: uuid.UUID,
) -> None:
    project = get_project(db, ws_id, project_id, lock=True)
    require_admin(lock_caller(db, ws_id, actor.id))
    require_active(project)
    if not clear_assignments(db, actor, ws_id, user_id, project_id=project_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This person is not assigned to the project")


def clear_assignments(
    db: Session, actor: User, ws_id: uuid.UUID, user_id: uuid.UUID, *, project_id: uuid.UUID | None = None,
) -> int:
    """Remove and log someone's assignments: all of them, or only the one for `project_id`.
    Returns how many were removed.

    The team service calls this when someone stops being a manager or leaves. That includes
    archived projects, because it removes access instead of changing the project.
    """
    query = delete(ProjectManager).where(ProjectManager.workspace_id == ws_id, ProjectManager.user_id == user_id)
    if project_id is not None:
        query = query.where(ProjectManager.project_id == project_id)
    # Log only the rows this DELETE removed. If someone else removes one at the same moment,
    # only one of us gets it back, so it's logged once.
    removed = sorted(db.scalars(query.returning(ProjectManager.project_id)))
    for removed_id in removed:
        log_activity(db, ws_id, actor, "project", removed_id, "updated",
                     {"manager": {"old": str(user_id), "new": None}}, project_id=removed_id)
    db.flush()
    return len(removed)
