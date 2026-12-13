"""Membership locks, workspace creation, calendar settings and holidays.

Every change writes an activity_log row in the same transaction; the router commits.
Changing working days or holidays recalculates every active project in the workspace.
"""
import uuid
from collections.abc import Iterable

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.activity import apply_changes, log_activity
from app.db.errors import flush_or_conflict
from app.db.models import Holiday, Membership, Project, User, Workspace
from app.scheduling.service import (
    load_calendar,
    lock_schedule,
    lock_workspace_projects,
    recalculate,
)
from app.workspaces.deps import require_admin, require_member
from app.workspaces.schemas import HolidayIn, WorkspaceCreate, WorkspaceOut, WorkspaceUpdate

SLUG_TAKEN = {"workspaces_slug_key": "That workspace address is already taken"}


# ---------- membership locks ----------

def lock_memberships(
    db: Session, ws_id: uuid.UUID, user_ids: Iterable[uuid.UUID], *, for_change: bool = False,
) -> dict[uuid.UUID, Membership]:
    """Lock these people's memberships until the request ends, and return their current roles.
    Anyone who has left is missing from the result.

    Lock order, to avoid deadlocks: the invite or project first (if there is one), then every
    membership the request needs in one call, then project roles in project id order, then tasks
    in id order, then make other changes. Use `for_change=True` to change
    or remove any of them. Never lock them normally first and then again with `for_change`:
    two requests doing that would wait for each other.
    """
    # for_change is FOR NO KEY UPDATE, and the default is FOR SHARE. Neither blocks
    # foreign-key checks, such as setting a task's owner.
    lock = {"key_share": True} if for_change else {"read": True}
    rows = db.scalars(
        select(Membership)
        .where(Membership.workspace_id == ws_id, Membership.user_id.in_(set(user_ids)))
        # Always the same order. Otherwise, two admins changing each other could each lock
        # one row, then wait for the other's.
        .order_by(Membership.user_id)
        .with_for_update(**lock)
        # The permission check already loaded the caller. Without this, we'd get their old role.
        .execution_options(populate_existing=True)
    )
    return {m.user_id: m for m in rows}


def lock_caller(db: Session, ws_id: uuid.UUID, user_id: uuid.UUID) -> Membership:
    """The caller's current membership, locked so their role can't change until the request ends.
    404 if they've left.

    Call this after locking the invite or project, and before making any changes. Then check
    the role again, for example with `require_admin()`.
    """
    return require_member(lock_memberships(db, ws_id, [user_id]).get(user_id))


def target_or_404(members: dict[uuid.UUID, Membership], user_id: uuid.UUID) -> Membership:
    """The person the caller wants to change, from `lock_memberships()`."""
    target = members.get(user_id)
    if target is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Member not found")
    return target


# ---------- workspaces ----------

def to_out(ws: Workspace, role: str) -> WorkspaceOut:
    return WorkspaceOut(id=ws.id, name=ws.name, slug=ws.slug, working_days=list(ws.working_days),
                        hours_per_day=float(ws.hours_per_day), role=role)


def list_for_user(db: Session, user: User) -> list[WorkspaceOut]:
    rows = db.execute(
        select(Workspace, Membership.role)
        .join(Membership, Membership.workspace_id == Workspace.id)
        .where(Membership.user_id == user.id)
        .order_by(Membership.joined_at)
    ).all()
    return [to_out(ws, role) for ws, role in rows]


def create(db: Session, user: User, data: WorkspaceCreate) -> WorkspaceOut:
    """Create a workspace; the creator becomes its admin."""
    ws = Workspace(name=data.name, slug=data.slug, working_days=data.working_days, created_by=user.id)
    db.add(ws)
    flush_or_conflict(db, SLUG_TAKEN)
    db.add(Membership(workspace_id=ws.id, user_id=user.id, role="admin"))
    log_activity(db, ws.id, user, "workspace", ws.id, "created",
         {"name": ws.name, "slug": ws.slug, "working_days": ws.working_days})
    db.flush()
    return to_out(ws, "admin")


# ---------- calendar changes ----------

def _lock_for_calendar(db: Session, user: User, ws_id: uuid.UUID) -> list[Project]:
    """Every lock a calendar change needs, in the lock order: all the workspace's projects, the
    caller (who must still be an admin), then every task in the active ones.

    Change the workspace only after this. Someone losing a role locks their tasks and then the
    workspace (the last-admin trigger), so locking the workspace before the tasks could deadlock.
    Returns the active projects.
    """
    projects = lock_workspace_projects(db, ws_id)
    require_admin(lock_caller(db, ws_id, user.id))
    active = [p for p in projects if p.archived_at is None]  # archived ones are recalculated on restore
    lock_schedule(db, active)
    return active


def _recalculate_all(
    db: Session, user: User, ws_id: uuid.UUID, projects: list[Project], request_id: uuid.UUID,
) -> None:
    cal = load_calendar(db, ws_id)  # once, for every project
    for project in projects:
        recalculate(db, user, project, request_id=request_id, cal=cal)


def update(db: Session, user: User, ws_id: uuid.UUID, data: WorkspaceUpdate) -> WorkspaceOut:
    values = data.model_dump(exclude_unset=True, exclude_none=True)
    if "working_days" in values:
        projects = _lock_for_calendar(db, user, ws_id)
    else:
        projects = None
        require_admin(lock_caller(db, ws_id, user.id))
    ws = db.get(Workspace, ws_id)  # after any wait, so the log has the current values
    changes = apply_changes(ws, values)
    if changes:
        flush_or_conflict(db, SLUG_TAKEN)
        request_id = uuid.uuid4() if "working_days" in changes else None
        log_activity(db, ws.id, user, "workspace", ws.id, "updated", changes, request_id=request_id)
        if request_id:
            _recalculate_all(db, user, ws_id, projects, request_id)
    return to_out(ws, "admin")


# ---------- holidays ----------

def list_holidays(db: Session, ws_id: uuid.UUID) -> list[Holiday]:
    return list(db.scalars(select(Holiday).where(Holiday.workspace_id == ws_id).order_by(Holiday.holiday_date)))


def add_holiday(db: Session, user: User, ws_id: uuid.UUID, data: HolidayIn) -> Holiday:
    projects = _lock_for_calendar(db, user, ws_id)
    holiday = Holiday(workspace_id=ws_id, holiday_date=data.date, name=data.name)
    db.add(holiday)
    flush_or_conflict(db, {"holidays_one_per_day": f"There is already a holiday on {data.date.isoformat()}"})
    request_id = uuid.uuid4()
    log_activity(db, ws_id, user, "holiday", holiday.id, "created",
         {"date": data.date.isoformat(), "name": data.name}, request_id=request_id)
    _recalculate_all(db, user, ws_id, projects, request_id)
    return holiday


def delete_holiday(db: Session, user: User, ws_id: uuid.UUID, holiday_id: uuid.UUID) -> None:
    projects = _lock_for_calendar(db, user, ws_id)
    holiday = db.get(Holiday, holiday_id)
    if holiday is None or holiday.workspace_id != ws_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Holiday not found")
    request_id = uuid.uuid4()
    log_activity(db, ws_id, user, "holiday", holiday.id, "deleted",
         {"date": holiday.holiday_date.isoformat(), "name": holiday.name}, request_id=request_id)
    db.delete(holiday)
    db.flush()
    _recalculate_all(db, user, ws_id, projects, request_id)
