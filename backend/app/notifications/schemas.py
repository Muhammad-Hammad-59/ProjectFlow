"""Notification responses for the bell. Names, titles and keys are read when the bell loads,
so a renamed task shows its current title."""
import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel

NotificationType = Literal[
    "task_assigned", "mentioned", "predecessor_late", "task_overdue",
    "project_late", "invited", "role_changed", "task_moved", "invite_accepted",
]


class ActorOut(BaseModel):
    id: uuid.UUID
    full_name: str


class ProjectRefOut(BaseModel):
    id: uuid.UUID
    key: str
    name: str


class TaskRefOut(BaseModel):
    id: uuid.UUID
    number: int
    title: str


class NotificationOut(BaseModel):
    id: uuid.UUID
    type: NotificationType
    created_at: datetime
    read_at: datetime | None
    actor: ActorOut | None  # None: the system, or someone who has since been deleted
    project: ProjectRefOut | None
    task: TaskRefOut | None
    comment_id: uuid.UUID | None
    waits_for: TaskRefOut | None = None  # predecessor_late: the late task, unless it was deleted
    data: dict[str, Any]


class UnreadOut(BaseModel):
    unread: int


class InboxOut(UnreadOut):
    items: list[NotificationOut]  # the latest ones, newest first
