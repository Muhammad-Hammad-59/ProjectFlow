"""Loading tasks and turning them into API output. Nothing here locks or changes anything.

Check that the caller can see the project first, with `access.get_project()`.
"""
import uuid
from collections import defaultdict
from collections.abc import Sequence

from fastapi import HTTPException, status
from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session

from app.db.models import Dependency, Project, Task, User
from app.tasks.schemas import TaskOut, TaskOwnerOut


def live_tasks(project: Project) -> Select[tuple[Task]]:
    """The project's tasks and subtasks, without deleted ones. Every task query starts here."""
    return select(Task).where(Task.project_id == project.id, Task.deleted_at.is_(None))


def list_tasks(db: Session, project: Project) -> list[Task]:
    return list(db.scalars(live_tasks(project).order_by(Task.position, Task.id)))


def get_task(db: Session, project: Project, task_id: uuid.UUID) -> Task:
    """One task, for reading only."""
    task = db.scalar(live_tasks(project).where(Task.id == task_id))
    if task is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Task not found")
    return task


def to_out_list(db: Session, project: Project, tasks: Sequence[Task]) -> list[TaskOut]:
    """Uses one query each for owner names, progress and links, however many tasks there are."""
    if not tasks:
        return []
    owner_ids = {t.owner_id for t in tasks if t.owner_id}
    names = {user_id: name for user_id, name in db.execute(
        select(User.id, User.full_name).where(User.id.in_(owner_ids)))}
    progress = {parent_id: (total, done) for parent_id, total, done in db.execute(
        select(Task.parent_id, func.count(), func.count().filter(Task.status == "done"))
        .where(Task.project_id == project.id, Task.deleted_at.is_(None),
               Task.parent_id.in_([t.id for t in tasks]))
        .group_by(Task.parent_id))}
    waits_for: dict[uuid.UUID, list[uuid.UUID]] = defaultdict(list)
    for successor_id, predecessor_id in db.execute(
        select(Dependency.successor_id, Dependency.predecessor_id)
        .join(Task, Task.id == Dependency.predecessor_id)
        .where(Dependency.project_id == project.id, Task.deleted_at.is_(None),
               Dependency.successor_id.in_([t.id for t in tasks]))
        .order_by(Task.number)
    ):
        waits_for[successor_id].append(predecessor_id)
    out = []
    for t in tasks:
        total, done = progress.get(t.id, (0, 0))
        out.append(TaskOut(
            id=t.id, number=t.number, key=f"{project.key}-{t.number}", parent_id=t.parent_id,
            title=t.title, description=t.description,
            owner=TaskOwnerOut(user_id=t.owner_id, full_name=names[t.owner_id]) if t.owner_id in names else None,
            status=t.status, priority=t.priority, estimate=float(t.estimate),
            estimate_unit=t.estimate_unit, position=t.position,
            subtasks_total=total, subtasks_done=done, kind=t.kind,
            scheduled_start=t.scheduled_start, scheduled_end=t.scheduled_end, slack_days=t.slack_days,
            is_critical=t.is_critical, start_no_earlier_than=t.start_no_earlier_than,
            waits_for=waits_for[t.id], version=t.version,
        ))
    return out


def to_out(db: Session, project: Project, task: Task) -> TaskOut:
    return to_out_list(db, project, [task])[0]
