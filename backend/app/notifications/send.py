"""The one way to send notifications: `notify()`, in the caller's transaction.

It imports only the models, so tasks, comments, team, projects and scheduling can all call
it without breaking the import rules between them. Reading them is in service.py.
"""
import uuid
from collections.abc import Iterable
from typing import Any

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.db.models import Notification, User


def notify(
    db: Session, *, workspace_id: uuid.UUID, recipients: Iterable[uuid.UUID], type: str,
    actor: User | None, project_id: uuid.UUID | None = None, task_id: uuid.UUID | None = None,
    comment_id: uuid.UUID | None = None, data: dict[str, Any] | None = None, dedupe_key: str | None = None,
) -> None:
    """Add one notification per recipient. Call it after the change's other writes, so it
    takes no locks of its own, and only once the change can no longer be refused.

    Nobody is notified about their own change: the actor is dropped from `recipients`.
    `actor=None` means the system (the daily late check). With a `dedupe_key`, a recipient who
    already has a notification with that key gets nothing, so the same event never repeats.
    `data` holds only values that can't be read later (old and new roles or dates); names and
    titles are read when the bell loads.
    """
    ids = sorted(set(recipients) - {actor.id if actor else None})
    if not ids:
        return
    rows = [{"workspace_id": workspace_id, "recipient_id": r, "actor_id": actor.id if actor else None,
             "type": type, "project_id": project_id, "task_id": task_id, "comment_id": comment_id,
             "data": data or {}, "dedupe_key": dedupe_key} for r in ids]
    db.execute(insert(Notification).values(rows).on_conflict_do_nothing(
        index_elements=["recipient_id", "dedupe_key"], index_where=Notification.dedupe_key.is_not(None)))
