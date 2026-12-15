"""Response models for the activity feeds: log rows, plus the names and titles they mention."""
import datetime as dt
import uuid
from typing import Annotated, Any

from fastapi import Query
from pydantic import BaseModel

PAGE_SIZE = 50

Before = Annotated[int | None, Query(ge=1, description="Rows older than this id: `next_before` of the last page")]
Limit = Annotated[int, Query(ge=1, le=100)]


class ActivityOut(BaseModel):
    """One log row. Rows sharing a `request_id` are one change; the screen shows them together."""

    id: int
    request_id: uuid.UUID | None
    created_at: dt.datetime
    actor_id: uuid.UUID | None  # null: the person's account was deleted
    entity_type: str
    entity_id: uuid.UUID
    action: str
    task_id: uuid.UUID | None
    changes: dict[str, Any]


class FeedTaskOut(BaseModel):
    number: int
    title: str
    deleted: bool  # history outlives a task, so its rows still show


class FeedOut(BaseModel):
    """Names and titles are read now, so a renamed task shows its current title. An id missing
    from `people` is a deleted account."""

    items: list[ActivityOut]  # newest first
    people: dict[uuid.UUID, str]
    tasks: dict[uuid.UUID, FeedTaskOut]
    next_before: int | None  # pass as `before` for older rows; null when there are none
