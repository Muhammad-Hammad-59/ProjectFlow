"""Creating, editing, moving and deleting tasks and subtasks. Reading them is in reading.py.

Every write starts with `_lock_project()`, then locks any tasks it uses with `_lock_family()`,
and only then checks rules and makes changes. Lock order: project, memberships in one call,
then tasks in id order. A write that can move dates (creating, deleting, or changing an
estimate, unit, kind or "don't start before" date) locks every task in the project instead (`schedule=True`), then calls
`recalculate()` after its own changes.

A Done parent never has open subtasks. A task's `version` must increase only once per request,
so run every query before changing the task: a query saves any changes made before it.
Never import app/team here.
"""
import uuid
from collections.abc import Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from app.db.activity import apply_changes, json_safe, log_activity
from app.db.errors import flush_or_conflict
from app.db.models import Membership, Project, Task, User
from app.notifications.send import notify
from app.projects.access import (
    EDIT_TASKS,
    LockedProject,
    effective_role,
    lock_project,
    saved_role,
)
from app.projects.service import require_active
from app.scheduling.service import check_not_before, lock_schedule, recalculate
from app.tasks.links import has_links, remove_links
from app.tasks.positions import position_between
from app.tasks.reading import live_tasks
from app.tasks.schemas import TaskCreate, TaskMove, TaskPreviewIn, TaskUpdate
from app.workspaces.service import target_or_404

SUBTASK_DEPTH = "A subtask can't have subtasks."
# The service checks this first, so it's only a safety net.
TASK_CONFLICTS = {"tasks_subtask_depth": SUBTASK_DEPTH}
BOARD_CHANGED = "The board changed. Reload and try again."
MILESTONE_SUBTASK = "A subtask can't be a milestone."
MILESTONE_PARENT = "A milestone can't have subtasks."
HELD_PARENT = "Clear this task's start date before adding subtasks."
# Changing these moves dates, so the request locks the whole project's tasks and recalculates.
SCHEDULE_FIELDS = frozenset({"estimate", "estimate_unit", "kind", "start_no_earlier_than"})
# In an edit, null means no change, except for these, where it clears the field.
CLEARABLE = frozenset({"owner_id", "start_no_earlier_than"})


# ---------- locks and rules ----------

def _lock_project(
    db: Session, caller: Membership, project_id: uuid.UUID, owner_id: uuid.UUID | None = None,
) -> LockedProject:
    """The first step of every task write. Pass the requested owner, so their role can't change meanwhile."""
    locked = lock_project(db, caller, project_id, allowed=EDIT_TASKS, also=[owner_id] if owner_id else [])
    require_active(locked.project)
    return locked


def _lock_family(
    db: Session, project: Project, task_id: uuid.UUID, missing: str = "Task not found", *,
    schedule: bool = False,
) -> dict[uuid.UUID, Task]:
    """Lock a task, its parent and all their subtasks, without deleted ones. Lock the project first.

    With `schedule=True`, lock every task in the project instead, for a write that recalculates
    dates: `recalculate()` changes tasks outside the family.

    Losing access unassigns tasks without locking the project. Both lock tasks in id order,
    so they can't deadlock.
    """
    if schedule:
        tasks = lock_schedule(db, [project])[project.id]
        task = next((t for t in tasks if t.id == task_id), None)
        if task is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, missing)
        top_id = task.parent_id or task.id
        return {t.id: t for t in tasks if top_id in (t.id, t.parent_id)}
    top_id = db.scalar(select(func.coalesce(Task.parent_id, Task.id)).where(
        Task.project_id == project.id, Task.id == task_id, Task.deleted_at.is_(None)))
    if top_id is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, missing)
    tasks = db.scalars(
        live_tasks(project).where(or_(Task.id == top_id, Task.parent_id == top_id))
        .order_by(Task.id).with_for_update(key_share=True).execution_options(populate_existing=True)
    )
    return {t.id: t for t in tasks}


def _lock_task(
    db: Session, project: Project, task_id: uuid.UUID, version: int, *, schedule: bool = False,
) -> tuple[Task, dict[uuid.UUID, Task]]:
    """Lock the task's family (see `_lock_family()`). 409 unless `version` is current. Check this
    before any other rule."""
    family = _lock_family(db, project, task_id, schedule=schedule)
    task = family[task_id]
    # version_id_col can't catch an old form, because each request loads the latest row.
    if version != task.version:
        raise HTTPException(status.HTTP_409_CONFLICT, "Someone else changed this task. Reload and try again.")
    return task, family


def _subtasks(task: Task, family: dict[uuid.UUID, Task]) -> list[Task]:
    return sorted((t for t in family.values() if t.parent_id == task.id), key=lambda t: (t.position, t.id))


def edit_values(data: TaskUpdate | TaskPreviewIn, exclude: set[str] | None = None) -> dict[str, Any]:
    """The fields an edit or preview changes: those sent, without nulls except in CLEARABLE."""
    return {field: value for field, value in data.model_dump(exclude=exclude, exclude_unset=True).items()
            if value is not None or field in CLEARABLE}


def _day(d: date) -> str:
    return f"{d:%a} {d.day} {d:%b %Y}"  # "Mon 18 Jan 2027", as people read it


def check_schedule_change(
    db: Session, project: Project, task: Task, family: dict[uuid.UUID, Task], values: dict[str, Any],
) -> None:
    """The rules for a new estimate, unit, kind or start date, for the edit and its preview.
    `values` holds only the fields being changed. A milestone's estimate is always set to 0 in it.
    Runs queries, so call it before changing anything."""
    held = values.get("start_no_earlier_than")
    if held is not None and held != task.start_no_earlier_than:
        if _subtasks(task, family):
            raise HTTPException(status.HTTP_409_CONFLICT, "Tasks with subtasks follow their subtasks.")
        too_early = check_not_before(db, project, task.id, held)
        if too_early is not None:
            name = f"{project.key}-{task.number} {task.title}"
            when = _day(too_early.earliest)
            pred = db.get(Task, too_early.waits_for) if too_early.waits_for else None
            reason = (f"when {project.key}-{pred.number} {pred.title} ends" if pred
                      else "when the project starts")
            raise HTTPException(status.HTTP_409_CONFLICT, f"{name} can't start before {when}, {reason}.")
    if values.get("kind", task.kind) == "milestone":
        if task.kind != "milestone" and task.parent_id is not None:
            raise HTTPException(status.HTTP_409_CONFLICT, MILESTONE_SUBTASK)
        if task.kind != "milestone" and _subtasks(task, family):
            raise HTTPException(status.HTTP_409_CONFLICT, MILESTONE_PARENT)
        values["estimate"] = Decimal(0)  # milestones take no time, whatever was sent
    estimate_changes = any(f in values and values[f] != getattr(task, f) for f in ("estimate", "estimate_unit"))
    if estimate_changes and _subtasks(task, family):
        raise HTTPException(status.HTTP_409_CONFLICT, "Set estimates on the subtasks instead.")


def _require_can_own(db: Session, locked: LockedProject, owner_id: uuid.UUID) -> None:
    """Owners can be admins, or the project's managers and members. Their membership must be locked."""
    member = target_or_404(locked.members, owner_id)
    role = effective_role(member.role, saved_role(db, locked.project.id, owner_id))
    if "viewer" in (member.role, role):
        raise HTTPException(status.HTTP_409_CONFLICT, "Viewers can't own tasks.")
    if role not in EDIT_TASKS.roles:
        raise HTTPException(status.HTTP_409_CONFLICT, "This person isn't assigned to this project.")


# ---------- status and position ----------

def _end_of_column(db: Session, project_id: uuid.UUID, column: str) -> str:
    """The project lock stops two cards from getting the same position."""
    last = db.scalar(select(func.max(Task.position)).where(
        Task.project_id == project_id, Task.status == column, Task.deleted_at.is_(None)))
    return position_between(last, None)


def _status_times(new: str, started_at: datetime | None) -> dict[str, datetime | None]:
    """Started: the first time it leaves To do, then kept. Completed: only while it's Done."""
    now = datetime.now(UTC)
    return {"started_at": started_at or (None if new == "todo" else now),
            "completed_at": now if new == "done" else None}


def _neighbours(
    db: Session, project: Project, task: Task, column: str, after_id: uuid.UUID | None,
) -> tuple[str | None, str | None]:
    """The positions just before and after where the task would go, ignoring the task itself.
    `after_id` is the card it goes after, or None for the top of the column."""
    cards = live_tasks(project).where(Task.status == column, Task.id != task.id)
    low = None
    if after_id is not None:
        low = db.scalar(cards.where(Task.id == after_id).with_only_columns(Task.position))
        if low is None:  # it's this task, or it's deleted or in another column or project
            raise HTTPException(status.HTTP_409_CONFLICT, BOARD_CHANGED)
    below = cards.with_only_columns(func.min(Task.position))
    return low, db.scalar(below if low is None else below.where(Task.position > low))


def _set_status(db: Session, task: Task, new: str, position: str | None = None) -> dict[str, Any]:
    """The only code that changes a saved task's status. Without a position, it goes to the
    end of its new column. `_update_related` must make any changes to its family first.

    Returns only the status change for the log, because the rest is automatic. Returns `{}`
    if the status is the same.
    """
    if task.status == new:
        return {}
    position = position or _end_of_column(db, task.project_id, new)
    changes = apply_changes(task, {"status": new})
    apply_changes(task, {**_status_times(new, task.started_at), "position": position})
    return changes


# ---------- changes ----------

def _log(
    db: Session, actor: User, task: Task, action: str, changes: dict[str, Any], request_id: uuid.UUID | None,
) -> None:
    log_activity(db, task.workspace_id, actor, "task", task.id, action, changes,
                 project_id=task.project_id, task_id=task.id, request_id=request_id)


def _notify_owner(db: Session, actor: User, task: Task) -> None:
    """Tell a task's new owner, after the change's other writes. Unassigning tells nobody, and
    neither does assigning yourself (`notify()` drops the actor)."""
    if task.owner_id is not None:
        notify(db, workspace_id=task.workspace_id, recipients=[task.owner_id], type="task_assigned",
               actor=actor, project_id=task.project_id, task_id=task.id)


def _set_related_status(db: Session, actor: User, tasks: Sequence[Task], new: str) -> uuid.UUID:
    """Change the status of other tasks in the family, and log them. Returns the `request_id`
    to use for the main change too."""
    request_id = uuid.uuid4()
    for t in tasks:
        _log(db, actor, t, "updated", _set_status(db, t, new), request_id)
        db.flush()  # so the next card goes after this one if they're in the same column
    return request_id


def _update_related(
    db: Session, actor: User, task: Task, family: dict[uuid.UUID, Task], new: str, close_subtasks: bool,
) -> uuid.UUID | None:
    """Keep the Done rule when the task's status is about to change: finishing a parent closes its
    subtasks, if the request asked for that, and reopening a subtask reopens its Done parent.

    Call this before changing the task. Returns a `request_id` if other tasks changed.
    """
    if task.status == new:
        return None
    if new == "done":
        open_subtasks = [t for t in _subtasks(task, family) if t.status != "done"]
        if not open_subtasks:
            return None
        if not close_subtasks:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "This task still has open subtasks. Close them first, or close them all together.")
        return _set_related_status(db, actor, open_subtasks, "done")
    parent = family.get(task.parent_id) if task.parent_id else None
    if parent is not None and parent.status == "done":
        return _set_related_status(db, actor, [parent], "in_progress")
    return None


def _take_number(db: Session, project: Project) -> int:
    """Numbers are never reused. This updates the table directly, because changing the loaded
    project would increase its `version` and make open project forms out of date."""
    table = Project.__table__
    return db.scalar(update(table).where(table.c.id == project.id)
                     .values(next_task_number=table.c.next_task_number + 1)
                     .returning(table.c.next_task_number - 1))


def create_task(
    db: Session, actor: User, caller: Membership, project_id: uuid.UUID, data: TaskCreate,
) -> tuple[Project, Task]:
    """Adding an open subtask to a Done parent moves the parent back to In progress."""
    locked = _lock_project(db, caller, project_id, data.owner_id)
    project = locked.project
    if data.owner_id is not None:
        _require_can_own(db, locked, data.owner_id)
    # A new task changes the plan, so every task in the project is locked, not just the parent's family.
    tasks = {t.id: t for t in lock_schedule(db, [project])[project.id]}

    request_id = None
    if data.parent_id is not None:
        parent = tasks.get(data.parent_id)
        if parent is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Parent task not found")
        if parent.parent_id is not None:
            raise HTTPException(status.HTTP_409_CONFLICT, SUBTASK_DEPTH)
        if parent.kind == "milestone":
            raise HTTPException(status.HTTP_409_CONFLICT, MILESTONE_PARENT)
        if data.kind == "milestone":
            raise HTTPException(status.HTTP_409_CONFLICT, MILESTONE_SUBTASK)
        if has_links(db, parent.id):  # links only join tasks without subtasks
            raise HTTPException(status.HTTP_409_CONFLICT, "Remove this task's links before adding subtasks.")
        if parent.start_no_earlier_than is not None:  # so is a start date
            raise HTTPException(status.HTTP_409_CONFLICT, HELD_PARENT)
        if parent.status == "done" and data.status != "done":
            request_id = _set_related_status(db, actor, [parent], "in_progress")
    request_id = request_id or uuid.uuid4()  # also for the rescheduled rows

    task = Task(
        workspace_id=project.workspace_id, project_id=project.id, number=_take_number(db, project),
        parent_id=data.parent_id, title=data.title, description=data.description or None,
        owner_id=data.owner_id, status=data.status, priority=data.priority, kind=data.kind,
        estimate=Decimal(0) if data.kind == "milestone" else data.estimate,
        estimate_unit=data.estimate_unit, position=_end_of_column(db, project.id, data.status),
        created_by=actor.id, **_status_times(data.status, None),
    )
    db.add(task)
    flush_or_conflict(db, TASK_CONFLICTS)
    fields = ("number", "title", "description", "parent_id", "owner_id", "status", "priority",
              "kind", "estimate", "estimate_unit")
    _log(db, actor, task, "created", {f: json_safe(getattr(task, f)) for f in fields}, request_id)
    db.flush()
    recalculate(db, actor, project, request_id=request_id)
    _notify_owner(db, actor, task)
    return project, task


def update_task(
    db: Session, actor: User, caller: Membership, project_id: uuid.UUID, task_id: uuid.UUID, data: TaskUpdate,
) -> tuple[Project, Task]:
    # Null means no change, except that it unassigns the owner and clears the start date.
    values = edit_values(data, exclude={"version", "status", "close_subtasks"})
    locked = _lock_project(db, caller, project_id, data.owner_id)
    project = locked.project
    may_move_dates = not SCHEDULE_FIELDS.isdisjoint(values)
    task, family = _lock_task(db, project, task_id, data.version, schedule=may_move_dates)

    if "description" in values:
        values["description"] = values["description"] or None  # "" clears it
    # Only a new owner is checked. Otherwise, a task with an old owner couldn't be edited.
    if data.owner_id is not None and data.owner_id != task.owner_id:
        _require_can_own(db, locked, data.owner_id)
    check_schedule_change(db, project, task, family, values)

    # Change the status before the other fields. It runs queries, which would save them too early.
    request_id, changes = None, {}
    if data.status is not None:
        request_id = _update_related(db, actor, task, family, data.status, data.close_subtasks)
        changes = _set_status(db, task, data.status)
    changes |= apply_changes(task, values)
    if changes:
        db.flush()
        moves_dates = not SCHEDULE_FIELDS.isdisjoint(changes)
        if moves_dates:
            request_id = request_id or uuid.uuid4()  # also for the rescheduled rows
        _log(db, actor, task, "updated", changes, request_id)
        db.flush()
        if moves_dates:
            recalculate(db, actor, project, request_id=request_id)
        if "owner_id" in changes:
            _notify_owner(db, actor, task)
    return project, task


def move_task(
    db: Session, actor: User, caller: Membership, project_id: uuid.UUID, task_id: uuid.UUID, data: TaskMove,
) -> tuple[Project, Task]:
    """Move a card within its column or to another one. Reordering doesn't change its `version`,
    so it can't make an open form out of date."""
    project = _lock_project(db, caller, project_id).project
    task, family = _lock_task(db, project, task_id, data.version)
    to_end = "after_id" not in data.model_fields_set  # null is different: it means the top
    if not to_end:
        # Check `after_id` before anything changes, so it must be in that column already.
        low, high = _neighbours(db, project, task, data.status, data.after_id)

    if data.status == task.status:
        if to_end or ((low is None or low < task.position) and (high is None or task.position < high)):
            return project, task  # it's already there
        changes = {"position": {"old": task.position, "new": position_between(low, high)}}
        table = Task.__table__  # not through the ORM, which would increase its version
        db.execute(update(table).where(table.c.id == task.id).values(position=changes["position"]["new"]))
        db.refresh(task)
        _log(db, actor, task, "moved", changes, None)
        db.flush()
        return project, task

    request_id = _update_related(db, actor, task, family, data.status, data.close_subtasks)
    position = None
    if not to_end:
        # Again, because closing subtasks or reopening a parent can add cards to this column.
        position = position_between(*_neighbours(db, project, task, data.status, data.after_id))
    changes = _set_status(db, task, data.status, position)
    db.flush()
    _log(db, actor, task, "moved", changes, request_id)
    db.flush()
    return project, task


def delete_task(db: Session, actor: User, caller: Membership, project_id: uuid.UUID, task_id: uuid.UUID) -> None:
    """Soft-delete a task. A top-level task takes its subtasks with it, including any added after
    the user confirmed, so no `version` is needed. Their links are deleted for good, and the
    tasks that waited for them move. Deleting a second time returns 404."""
    project = _lock_project(db, caller, project_id).project
    family = _lock_family(db, project, task_id, schedule=True)
    task = family[task_id]
    doomed = [task] if task.parent_id else list(family.values())  # already in id order
    now, request_id = datetime.now(UTC), uuid.uuid4()
    for t in doomed:
        apply_changes(t, {"deleted_at": now})
    db.flush()
    for t in doomed:
        _log(db, actor, t, "deleted", {"number": t.number, "title": t.title}, request_id)
    db.flush()
    remove_links(db, actor, project, [t.id for t in doomed], request_id)
    recalculate(db, actor, project, request_id=request_id)
