"""Reading the activity log: a project's feed, a task's history, and the workspace's own history.

A read: no locks, nothing saved. Project and task feeds are for anyone who can see the project
(`get_project()`), and contain only rows with that project's id, so nothing from another
project shows. The workspace history (settings, holidays, roles, invites) has rows with no
project, and only admins may read it, because invite rows hold emails. Comment rows never
hold the comment's text (app/comments logs ids only).

Imports app/projects for access and models only.
"""
import uuid
from collections.abc import Iterable
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app.activity.schemas import ActivityOut, FeedOut, FeedTaskOut
from app.db.models import ActivityLog, Membership, Project, Task, User
from app.projects.access import get_project

# The `changes` keys whose values are ids, and what they point to. Nothing else is looked up,
# so a value that only looks like an id is never mistaken for one.
PERSON_FIELDS = ("owner_id", "person", "mentions")
TASK_FIELDS = ("parent_id", "predecessor", "successor")


# ---------- pages ----------

def _page(db: Session, query, before: int | None, limit: int) -> tuple[list[ActivityLog], int | None]:
    """Newest first by id (ids only grow), one extra row to know whether there are older ones."""
    if before is not None:
        query = query.where(ActivityLog.id < before)
    rows = list(db.scalars(query.order_by(ActivityLog.id.desc()).limit(limit + 1)))
    more = len(rows) > limit
    rows = rows[:limit]
    return rows, rows[-1].id if more else None


def _values(changes: dict[str, Any], field: str) -> Iterable[str]:
    """The ids under one key, whether it's a plain value (created rows), `{old, new}` (updated
    rows) or a list (mentions)."""
    value = changes.get(field)
    parts = [value.get("old"), value.get("new")] if isinstance(value, dict) else [value]
    for part in parts:
        yield from (part if isinstance(part, list) else [part])


def _ids(values: Iterable[Any]) -> set[uuid.UUID]:
    out = set()
    for v in values:
        try:
            out.add(uuid.UUID(str(v)))
        except ValueError:
            continue  # None, or not an id
    return out


def _feed(db: Session, rows: list[ActivityLog], next_before: int | None,
          project: Project | None) -> FeedOut:
    """The rows plus every name and title they mention, in two more queries. Tasks are only
    looked up in this project, so no other project's titles can show."""
    people = _ids(r.actor_id for r in rows)
    people |= _ids(r.entity_id for r in rows if r.entity_type == "membership")  # its id is the person's
    tasks = _ids(r.task_id for r in rows)
    for r in rows:
        people |= _ids(v for f in PERSON_FIELDS for v in _values(r.changes, f))
        tasks |= _ids(v for f in TASK_FIELDS for v in _values(r.changes, f))
    names = {user_id: name for user_id, name in db.execute(
        select(User.id, User.full_name).where(User.id.in_(people)))} if people else {}
    titles = {}
    if project is not None and tasks:
        titles = {t.id: FeedTaskOut(number=t.number, title=t.title, deleted=t.deleted_at is not None)
                  for t in db.scalars(select(Task).where(Task.project_id == project.id, Task.id.in_(tasks)))}
    return FeedOut(items=[ActivityOut.model_validate(r, from_attributes=True) for r in rows],
                   people=names, tasks=titles, next_before=next_before)


# ---------- feeds ----------

def project_feed(db: Session, caller: Membership, project_id: uuid.UUID, before: int | None, limit: int) -> FeedOut:
    project = get_project(db, caller, project_id)
    rows, more = _page(db, select(ActivityLog).where(ActivityLog.project_id == project.id), before, limit)
    return _feed(db, rows, more, project)


def task_history(
    db: Session, caller: Membership, project_id: uuid.UUID, task_id: uuid.UUID, before: int | None, limit: int,
) -> FeedOut:
    """The task's own rows, plus links where it's the one waited for (those rows are filed
    under the task that waits). A deleted task's history is still readable."""
    project = get_project(db, caller, project_id)
    if db.scalar(select(Task.id).where(Task.id == task_id, Task.project_id == project.id)) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Task not found")
    query = select(ActivityLog).where(ActivityLog.project_id == project.id, or_(
        ActivityLog.task_id == task_id,
        and_(ActivityLog.entity_type == "dependency", ActivityLog.changes["predecessor"].astext == str(task_id)),
    ))
    rows, more = _page(db, query, before, limit)
    return _feed(db, rows, more, project)


def workspace_history(db: Session, caller: Membership, before: int | None, limit: int) -> FeedOut:
    """Rows about the workspace itself. A plain read, so the role is checked as it is now,
    without a lock."""
    if caller.role != "admin":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only workspace admins can see the workspace history.")
    query = select(ActivityLog).where(ActivityLog.workspace_id == caller.workspace_id,
                                      ActivityLog.project_id.is_(None))
    rows, more = _page(db, query, before, limit)
    return _feed(db, rows, more, None)
