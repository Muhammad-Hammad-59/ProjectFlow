"""Reading notifications and marking them as read. Sending is `notify()` in send.py.

Who sees what is checked on every read, not only when a notification was sent: the caller sees
only their own, in this workspace, and never one about a project they can't see now, a deleted
task or a deleted comment. Hidden ones aren't deleted, so they come back if access does.

Marking as read is the one write viewers can make: it's their own inbox and changes nothing
anyone else sees, so it needs no role check or lock.
"""
import uuid
from datetime import UTC, datetime

from fastapi import HTTPException, status
from sqlalchemy import ColumnElement, and_, exists, func, or_, select, update
from sqlalchemy.orm import Session, aliased

from app.db.models import Comment, Membership, Notification, Project, Task, User
from app.notifications.schemas import (
    ActorOut,
    InboxOut,
    NotificationOut,
    ProjectRefOut,
    TaskRefOut,
    UnreadOut,
)
from app.projects.access import visible_projects

INBOX_SIZE = 20


def _visible(caller: Membership) -> ColumnElement[bool]:
    """The caller's notifications in this workspace that they may see now."""
    # The inbox query also joins tasks and projects for their names. Its own subqueries must
    # not correlate with those joins, so they read through aliases.
    projects = visible_projects(caller).with_only_columns(Project.id).scalar_subquery()
    task = aliased(Task)
    return and_(
        Notification.recipient_id == caller.user_id,
        Notification.workspace_id == caller.workspace_id,
        or_(Notification.project_id.is_(None), Notification.project_id.in_(projects)),
        or_(Notification.task_id.is_(None),
            exists().where(task.id == Notification.task_id, task.deleted_at.is_(None))),
        or_(Notification.comment_id.is_(None),
            exists().where(Comment.id == Notification.comment_id, Comment.deleted_at.is_(None))),
    )


def unread(db: Session, caller: Membership) -> UnreadOut:
    count = db.scalar(select(func.count()).select_from(Notification)
                      .where(_visible(caller), Notification.read_at.is_(None)))
    return UnreadOut(unread=count or 0)


def inbox(db: Session, caller: Membership) -> InboxOut:
    """The latest visible notifications with their names and titles, in one query."""
    rows = db.execute(
        select(Notification, User.full_name, Project.key, Project.name, Task.number, Task.title)
        .outerjoin(User, User.id == Notification.actor_id)
        .outerjoin(Project, Project.id == Notification.project_id)
        .outerjoin(Task, Task.id == Notification.task_id)
        .where(_visible(caller))
        .order_by(Notification.created_at.desc(), Notification.id.desc())
        .limit(INBOX_SIZE)
    ).all()
    late = _late_tasks(db, [n for n, *_ in rows])
    items = [NotificationOut(
        id=n.id, type=n.type, created_at=n.created_at, read_at=n.read_at, comment_id=n.comment_id, data=n.data,
        actor=ActorOut(id=n.actor_id, full_name=actor) if actor is not None else None,
        project=ProjectRefOut(id=n.project_id, key=key, name=name) if key is not None else None,
        task=TaskRefOut(id=n.task_id, number=number, title=title) if number is not None else None,
        waits_for=late.get((n.project_id, n.data.get("predecessor_id"))),
    ) for n, actor, key, name, number, title in rows]
    return InboxOut(unread=unread(db, caller).unread, items=items)


def _late_tasks(db: Session, notes: list[Notification]) -> dict[tuple[uuid.UUID, str], TaskRefOut]:
    """{(project id, task id): task} for the late tasks that `predecessor_late` ones name, in one
    query. Only live tasks in the notification's own project, which the caller can see."""
    wanted = {(n.project_id, n.data["predecessor_id"]) for n in notes
              if n.type == "predecessor_late" and n.data.get("predecessor_id")}
    if not wanted:
        return {}
    ids = {uuid.UUID(task_id) for _, task_id in wanted}
    tasks = db.execute(select(Task.id, Task.project_id, Task.number, Task.title)
                       .where(Task.id.in_(ids), Task.deleted_at.is_(None))).all()
    return {(project_id, str(task_id)): TaskRefOut(id=task_id, number=number, title=title)
            for task_id, project_id, number, title in tasks if (project_id, str(task_id)) in wanted}


def mark_read(db: Session, caller: Membership, notification_id: uuid.UUID) -> None:
    """404 for someone else's notification or a hidden one, so ids don't leak. Marking one
    that's already read changes nothing."""
    found = db.scalar(select(Notification.id).where(Notification.id == notification_id, _visible(caller)))
    if found is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Notification not found")
    db.execute(update(Notification).where(Notification.id == found, Notification.read_at.is_(None))
               .values(read_at=datetime.now(UTC)))


def mark_all_read(db: Session, caller: Membership) -> None:
    """Only the visible ones: a hidden one stays unread, so it still shows if access comes back."""
    db.execute(update(Notification).where(_visible(caller), Notification.read_at.is_(None))
               .values(read_at=datetime.now(UTC)))
