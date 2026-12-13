"""Request and response models for tasks."""
import datetime as dt
import uuid
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.projects.schemas import NO_NUL, ProjectDate

TaskTitle = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200, pattern=NO_NUL),
]
TaskDescription = Annotated[str, StringConstraints(strip_whitespace=True, max_length=5000, pattern=NO_NUL)]
TaskStatus = Literal["todo", "in_progress", "in_review", "done"]
Priority = Literal["low", "medium", "high", "urgent"]
Estimate = Annotated[Decimal, Field(ge=0, le=9999, decimal_places=2)]
EstimateUnit = Literal["hours", "days"]
TaskKind = Literal["task", "milestone"]  # a milestone takes no time
Version = Annotated[int, Field(ge=1)]


class TaskCreate(BaseModel):
    """The new card goes at the end of its status column. An estimate of 0 means there isn't one.
    A milestone's estimate is always 0."""

    model_config = ConfigDict(extra="forbid")

    title: TaskTitle
    description: TaskDescription | None = None
    parent_id: uuid.UUID | None = None
    owner_id: uuid.UUID | None = None
    status: TaskStatus = "todo"
    priority: Priority = "medium"
    estimate: Estimate = Decimal(0)
    estimate_unit: EstimateUnit = "days"
    kind: TaskKind = "task"


class TaskUpdate(BaseModel):
    """Send `version` as it was loaded, plus the fields to change.

    Null means no change, except that a null `owner_id` unassigns the task and a null
    `start_no_earlier_than` clears it. An empty description clears it. A new status puts the
    card at the end of that column.
    """

    model_config = ConfigDict(extra="forbid")

    version: Version
    title: TaskTitle | None = None
    description: TaskDescription | None = None
    owner_id: uuid.UUID | None = None
    status: TaskStatus | None = None
    priority: Priority | None = None
    estimate: Estimate | None = None
    estimate_unit: EstimateUnit | None = None
    kind: TaskKind | None = None
    # "Don't start before": set by dragging a timeline bar. Only for tasks without subtasks.
    start_no_earlier_than: ProjectDate | None = None
    close_subtasks: bool = False  # only used when a parent moves to Done


class TaskMove(BaseModel):
    """`after_id` is the card this one goes after. Null means the top of the column, and
    leaving it out means the end."""

    model_config = ConfigDict(extra="forbid")

    version: Version
    status: TaskStatus
    after_id: uuid.UUID | None = None
    close_subtasks: bool = False  # only used when a parent moves to Done


class TaskPreviewIn(BaseModel):
    """The proposed estimate, unit, kind or start date, as the edit would send them. Null means
    no change, except that a null `start_no_earlier_than` previews clearing it."""

    model_config = ConfigDict(extra="forbid")

    estimate: Estimate | None = None
    estimate_unit: EstimateUnit | None = None
    kind: TaskKind | None = None
    start_no_earlier_than: ProjectDate | None = None


class LinkCreate(BaseModel):
    """The task in the URL will wait for this one: it can't start until this one is done."""

    model_config = ConfigDict(extra="forbid")

    predecessor_id: uuid.UUID


class TaskOwnerOut(BaseModel):
    user_id: uuid.UUID
    full_name: str


class TaskOut(BaseModel):
    id: uuid.UUID
    number: int
    key: str  # such as WEB-24
    parent_id: uuid.UUID | None
    title: str
    description: str | None
    owner: TaskOwnerOut | None
    status: TaskStatus
    priority: Priority
    estimate: float  # a JSON number; Decimal would be sent as text
    estimate_unit: EstimateUnit
    position: str  # sort as plain text, with < and >
    # Progress is always worked out from the subtasks, never saved.
    subtasks_total: int
    subtasks_done: int
    kind: TaskKind
    # Calculated by the engine and saved after every change that affects dates. Null only for
    # tasks saved before scheduling was built, until their project is recalculated.
    scheduled_start: dt.date | None
    scheduled_end: dt.date | None
    slack_days: int | None  # working days it can slip without moving the project's end
    is_critical: bool
    start_no_earlier_than: dt.date | None  # "don't start before", if someone set one
    waits_for: list[uuid.UUID]  # the tasks it can't start before, in task number order
    version: int
