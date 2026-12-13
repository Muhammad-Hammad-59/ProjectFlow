"""Waits-for links between tasks: "B can't start until A is done". Only finish-to-start, no lag.

A link joins two live tasks without subtasks (milestones are fine) in the same project. Adding
or removing one recalculates the project's dates in the same request, and every log row shares
one `request_id`. Lock order: the project and the caller (`lock_project()`), then every task in
the project (`lock_schedule()`), then changes. service.py uses this file, so never import it here.
"""
import uuid
from collections.abc import Sequence

from fastapi import HTTPException, status
from sqlalchemy import exists, or_, select
from sqlalchemy.orm import Session

from app.db.activity import log_activity
from app.db.errors import flush_or_conflict
from app.db.models import Dependency, Membership, Project, Task, User
from app.projects.access import EDIT_TASKS, lock_project
from app.projects.service import require_active
from app.scheduling.service import load_calendar, lock_schedule, plan, recalculate

SELF_LINK = "A task can't wait for itself."
DUPLICATE_LINK = "This task already waits for that one."
# The service checks these first, so they are only a safety net.
LINK_CONFLICTS = {
    "dependencies_not_self": SELF_LINK,
    "dependencies_pair_key": DUPLICATE_LINK,
    "dependencies_no_cycle": "Can't link these tasks: they would form a loop.",
}


# ---------- rules ----------

def _lock(db: Session, caller: Membership, project_id: uuid.UUID) -> tuple[Project, list[Task]]:
    """Like every task write: the project, then the caller's current role, then every task,
    because the new plan can move any of them."""
    project = lock_project(db, caller, project_id, allowed=EDIT_TASKS).project
    require_active(project)
    return project, lock_schedule(db, [project])[project.id]


def _leaf(tasks: Sequence[Task], task_id: uuid.UUID, missing: str) -> Task:
    """Parents only summarise their subtasks, so links join tasks without subtasks."""
    task = next((t for t in tasks if t.id == task_id), None)
    if task is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, missing)
    if any(t.parent_id == task.id for t in tasks):
        raise HTTPException(status.HTTP_409_CONFLICT, "Only tasks without subtasks can be linked.")
    return task


def has_links(db: Session, task_id: uuid.UUID) -> bool:
    return db.scalar(select(exists().where(
        or_(Dependency.predecessor_id == task_id, Dependency.successor_id == task_id))))


def _log(db: Session, actor: User, project: Project, link: Dependency, action: str, request_id: uuid.UUID) -> None:
    """Under the task that waits, so its history shows what it waits for."""
    log_activity(db, project.workspace_id, actor, "dependency", link.id, action,
                 {"predecessor": str(link.predecessor_id), "successor": str(link.successor_id)},
                 project_id=project.id, task_id=link.successor_id, request_id=request_id)


# ---------- changes ----------

def add_link(
    db: Session, actor: User, caller: Membership, project_id: uuid.UUID, task_id: uuid.UUID,
    predecessor_id: uuid.UUID,
) -> tuple[Project, Task]:
    """`task_id` will wait for `predecessor_id`. Returns the task that waits."""
    project, tasks = _lock(db, caller, project_id)
    successor = _leaf(tasks, task_id, "Task not found")
    predecessor = _leaf(tasks, predecessor_id, "The task to wait for wasn't found.")
    if predecessor.id == successor.id:
        raise HTTPException(status.HTTP_409_CONFLICT, SELF_LINK)
    links = [tuple(row) for row in db.execute(select(Dependency.predecessor_id, Dependency.successor_id)
                                              .where(Dependency.project_id == project.id))]
    if (predecessor.id, successor.id) in links:
        raise HTTPException(status.HTTP_409_CONFLICT, DUPLICATE_LINK)
    # Find a loop before saving, so the message can name its tasks. The trigger would only
    # give ids. 409 if there is one.
    plan(project, tasks, [*links, (predecessor.id, successor.id)], load_calendar(db, project.workspace_id),
         loop_from=predecessor.id)

    link = Dependency(project_id=project.id, predecessor_id=predecessor.id, successor_id=successor.id,
                      created_by=actor.id)
    db.add(link)
    flush_or_conflict(db, LINK_CONFLICTS)
    request_id = uuid.uuid4()
    _log(db, actor, project, link, "created", request_id)
    db.flush()
    recalculate(db, actor, project, request_id=request_id)
    return project, successor


def remove_link(
    db: Session, actor: User, caller: Membership, project_id: uuid.UUID, task_id: uuid.UUID,
    predecessor_id: uuid.UUID,
) -> None:
    project, tasks = _lock(db, caller, project_id)
    if not any(t.id == task_id for t in tasks):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Task not found")
    link = db.scalar(select(Dependency).where(
        Dependency.project_id == project.id, Dependency.successor_id == task_id,
        Dependency.predecessor_id == predecessor_id))
    if link is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "These tasks aren't linked.")
    request_id = uuid.uuid4()
    _log(db, actor, project, link, "deleted", request_id)
    db.delete(link)
    db.flush()
    recalculate(db, actor, project, request_id=request_id)


def remove_links(
    db: Session, actor: User, project: Project, task_ids: Sequence[uuid.UUID], request_id: uuid.UUID,
) -> None:
    """Delete and log every link to or from these tasks, for deleting them. The caller holds
    every task's lock and recalculates afterwards."""
    links = db.scalars(select(Dependency).where(
        Dependency.project_id == project.id,
        or_(Dependency.predecessor_id.in_(task_ids), Dependency.successor_id.in_(task_ids)))
        .order_by(Dependency.id)).all()
    for link in links:
        _log(db, actor, project, link, "deleted", request_id)
        db.delete(link)
    db.flush()
