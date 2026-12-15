"""Request and response models for the Workload view: hours per person per day."""
import datetime as dt
import uuid
from typing import Self

from pydantic import BaseModel, ConfigDict, model_validator

from app.projects.schemas import ProjectDate
from app.tasks.schemas import EstimateUnit, TaskStatus

MAX_DAYS = 92  # about 13 weeks; the view shows 4


class WorkloadQuery(BaseModel):
    """The days to show, both included."""

    model_config = ConfigDict(extra="forbid")

    start: ProjectDate
    end: ProjectDate

    @model_validator(mode="after")
    def _range(self) -> Self:
        if self.end < self.start:
            raise ValueError("The end can't be before the start.")
        if (self.end - self.start).days >= MAX_DAYS:
            raise ValueError(f"Show at most {MAX_DAYS} days at a time.")
        return self


class DayOut(BaseModel):
    day: dt.date
    working: bool
    holiday: str | None  # the holiday's name


class CellOut(BaseModel):
    """One person's planned hours on one day. Only days with at least one task are sent."""

    day: dt.date
    hours: float  # a JSON number; rounded to 2 decimals
    over: bool  # more than the limit; always false for unassigned work


class RowOut(BaseModel):
    user_id: uuid.UUID | None  # null for the Unassigned row
    full_name: str | None
    cells: list[CellOut]
    total: float


class DayHoursOut(BaseModel):
    day: dt.date
    hours: float


class WorkloadTaskOut(BaseModel):
    """A task counted in the view, with its hours on each shown day it runs."""

    id: uuid.UUID
    project_id: uuid.UUID
    key: str  # such as WEB-24
    title: str
    owner_id: uuid.UUID | None
    status: TaskStatus
    estimate: float
    estimate_unit: EstimateUnit
    scheduled_start: dt.date
    scheduled_end: dt.date
    hours: list[DayHoursOut]
    this_project: bool


class WorkloadOut(BaseModel):
    """People are the project's managers and members, plus admins who own an open task in it,
    sorted by name. Their hours include open tasks in every active project the caller can see,
    and never projects the caller can't see."""

    limit: float  # the workspace's hours per day; more than this is over
    start: dt.date
    end: dt.date
    days: list[DayOut]
    people: list[RowOut]
    unassigned: RowOut  # this project's open tasks with no owner
    tasks: list[WorkloadTaskOut]
